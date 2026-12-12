# -*- coding: utf-8 -*-
"""ショート ジャンル別デイリーランキングの収集スクリプト。

使い方:
  py -3 -X utf8 collect.py full      # 1日1回（朝）: 検索＋数字＋人気コメント＋通知
  py -3 -X utf8 collect.py refresh   # 1日数回: 追っている動画の数字だけ取り直し＋通知（安い）
  py -3 -X utf8 collect.py demo      # APIキー無しで画面確認用の架空データを作る

APIキーは secrets.json に {"youtube_api_key": "...", "discord_webhook": "..."} で置く（チャットに貼らない）。
出力: data/data.js（画面が読む）, data/pool.json（追跡中の動画）, history/YYYY-MM-DD.json（日ごとの順位）
"""
import json, os, re, sys, time, random, math
import urllib.request, urllib.parse, urllib.error
from datetime import datetime, timedelta, timezone
from collections import Counter

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
HIST = os.path.join(BASE, "history")
JST = timezone(timedelta(hours=9))
API = "https://www.googleapis.com/youtube/v3/"
os.makedirs(DATA, exist_ok=True)
os.makedirs(HIST, exist_ok=True)

units_used = 0


JA = re.compile(r"[ぁ-んァ-ヴ]")  # ひらがな・カタカナを含む＝日本語の動画


class QuotaError(Exception):
    pass


def now():
    return datetime.now(timezone.utc)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


CFG = load(os.path.join(BASE, "config.json"), {})
SECRETS = load(os.path.join(BASE, "secrets.json"), {})
# クラウド（GitHub Actions）ではシークレットを環境変数で受け取る
if os.environ.get("YOUTUBE_API_KEY"):
    SECRETS["youtube_api_key"] = os.environ["YOUTUBE_API_KEY"].strip()
if os.environ.get("MY_CHANNELS"):
    SECRETS["my_channels"] = [x.strip() for x in os.environ["MY_CHANNELS"].split(",") if x.strip()]
if os.environ.get("DISCORD_WEBHOOK"):
    SECRETS["discord_webhook"] = os.environ["DISCORD_WEBHOOK"].strip()


def api(endpoint, cost, **params):
    global units_used
    params["key"] = SECRETS["youtube_api_key"]
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                units_used += cost
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if "quotaExceeded" in body or "dailyLimitExceeded" in body:
                raise QuotaError(body[:200])
            if e.code in (403, 404) and endpoint == "commentThreads":
                return {"items": []}
            if e.code >= 500 and attempt < 2:
                time.sleep(2 + attempt * 3)
                continue
            raise RuntimeError(f"{endpoint} {e.code}: {body[:300]}")
        except urllib.error.URLError:
            if attempt < 2:
                time.sleep(3)
                continue
            raise


def iso_dur(s):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return 0
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def parse_t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------- チャンネル名 → ID ----------
def resolve_channels(genres):
    cache_path = os.path.join(DATA, "channel_cache.json")
    cache = load(cache_path, {})
    for g in genres:
        for name in g.get("channels", []):
            if name in cache:
                continue
            if name.startswith("UC") and len(name) == 24:
                cache[name] = {"id": name, "title": name, "exact": True}
                continue
            if name.startswith("@"):
                r = api("channels", 1, part="snippet", forHandle=name)
                it = (r.get("items") or [None])[0]
                if it:
                    cache[name] = {"id": it["id"], "title": it["snippet"]["title"], "exact": True}
                continue
            r = api("search", 100, part="snippet", type="channel", q=name, maxResults=5, regionCode="JP")
            items = r.get("items", [])
            pick = next((i for i in items if i["snippet"]["title"].strip() == name), None)
            exact = pick is not None
            pick = pick or (items[0] if items else None)
            if pick:
                cache[name] = {"id": pick["snippet"]["channelId"], "title": pick["snippet"]["title"], "exact": exact}
            save(cache_path, cache)
    save(cache_path, cache)
    return cache


# ---------- 動画の候補を集める ----------
def gather_candidates(pool):
    """検索・登録チャンネル・急上昇から動画IDを集め、pool に genre を付けて足す。"""
    since = (now() - timedelta(hours=CFG["search_hours"])).strftime("%Y-%m-%dT%H:%M:%SZ")
    genres = CFG["genres"]
    cache = resolve_channels(genres)
    found = {}  # vid -> {genres:set, src}

    def add(vid, gid, src):
        e = found.setdefault(vid, {"genres": set(), "src": set()})
        e["genres"].add(gid)
        e["src"].add(src)

    for g in genres:
        for kw in g["keywords"]:
            r = api("search", 100, part="id", q=kw, type="video", videoDuration="short",
                    order="viewCount", publishedAfter=since, regionCode="JP",
                    relevanceLanguage="ja", maxResults=50)
            for it in r.get("items", []):
                add(it["id"]["videoId"], g["id"], "search")
        for name in g.get("channels", []):
            c = cache.get(name)
            if not c or not c.get("exact"):
                continue
            uploads = "UU" + c["id"][2:]
            try:
                r = api("playlistItems", 1, part="contentDetails", playlistId=uploads, maxResults=25)
            except RuntimeError:
                continue
            for it in r.get("items", []):
                add(it["contentDetails"]["videoId"], g["id"], "channel")

    # 全体の急上昇（日本）
    token = None
    for _ in range(4):
        kw = dict(part="id", chart="mostPopular", regionCode="JP", maxResults=50)
        if token:
            kw["pageToken"] = token
        r = api("videos", 1, **kw)
        for it in r.get("items", []):
            add(it["id"], "_trending", "trending")
        token = r.get("nextPageToken")
        if not token:
            break

    for vid, e in found.items():
        p = pool.setdefault(vid, {"genres": [], "src": [], "snaps": []})
        p["genres"] = sorted(set(p["genres"]) | e["genres"])
        p["src"] = sorted(set(p.get("src", [])) | e["src"])
    return pool


# ---------- 数字の取り直し ----------
def refresh_stats(pool):
    ids = list(pool.keys())
    t = now().isoformat()
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        r = api("videos", 1, part="snippet,statistics,contentDetails", id=",".join(chunk), maxResults=50)
        seen = set()
        for it in r.get("items", []):
            vid = it["id"]
            seen.add(vid)
            p = pool[vid]
            sn, st = it["snippet"], it.get("statistics", {})
            p.update({
                "title": sn["title"],
                "channel": sn["channelTitle"],
                "channelId": sn["channelId"],
                "published": sn["publishedAt"],
                "thumb": (sn.get("thumbnails", {}).get("medium") or sn.get("thumbnails", {}).get("default") or {}).get("url", ""),
                "duration": iso_dur(it.get("contentDetails", {}).get("duration")),
            })
            p["snaps"].append([t, int(st.get("viewCount", 0)), int(st.get("likeCount", 0)), int(st.get("commentCount", 0))])
            p["snaps"] = p["snaps"][-30:]
        for vid in chunk:
            if vid not in seen:
                pool[vid]["gone"] = True
    # 登録者数
    chs = sorted({p["channelId"] for p in pool.values() if p.get("channelId")})
    subs = load(os.path.join(DATA, "subs.json"), {})
    for i in range(0, len(chs), 50):
        r = api("channels", 1, part="statistics", id=",".join(chs[i:i + 50]), maxResults=50)
        for it in r.get("items", []):
            st = it.get("statistics", {})
            subs[it["id"]] = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))
    save(os.path.join(DATA, "subs.json"), subs)
    return pool


def prune(pool):
    limit = now() - timedelta(days=CFG["pool_days"])
    for vid in list(pool):
        p = pool[vid]
        if p.get("gone") or ("published" in p and parse_t(p["published"]) < limit):
            del pool[vid]
        elif p.get("duration") and p["duration"] > CFG["max_duration_sec"]:
            del pool[vid]
    return pool


# ---------- 計算 ----------
def metrics(p):
    t_now = now()
    snaps = p.get("snaps", [])
    if not snaps:
        return None
    ts, v, l, c = snaps[-1]
    ts = parse_t(ts)
    age_h = max((ts - parse_t(p["published"])).total_seconds() / 3600, 0.5)

    def snap_before(hours):
        target = ts - timedelta(hours=hours)
        best = None
        for s in snaps[:-1]:
            st = parse_t(s[0])
            if st <= target + timedelta(hours=2):
                best = s
        return best

    # 勢い（回/時）: 直近のスナップとの差。無ければ投稿からの平均
    prev = snaps[-2] if len(snaps) >= 2 else None
    if prev and (ts - parse_t(prev[0])).total_seconds() > 1800:
        dh = (ts - parse_t(prev[0])).total_seconds() / 3600
        vel = (v - prev[1]) / dh
        vel_prev = None
        if len(snaps) >= 3:
            pp = snaps[-3]
            dh2 = max((parse_t(prev[0]) - parse_t(pp[0])).total_seconds() / 3600, 0.5)
            vel_prev = (prev[1] - pp[1]) / dh2
        else:
            vel_prev = prev[1] / max((parse_t(prev[0]) - parse_t(p["published"])).total_seconds() / 3600, 0.5)
        gain = v - prev[1]
    else:
        vel, vel_prev, gain = v / age_h, None, None

    # 1日の再生増
    s24 = snap_before(24)
    if s24:
        d24, d24_est = v - s24[1], False
    elif age_h <= 24:
        d24, d24_est = v, False
    else:
        d24, d24_est = round(v / age_h * 24), True
    c24 = (c - s24[3]) if s24 else (c if age_h <= 24 else round(c / age_h * 24))
    return {
        "v": v, "l": l, "c": c, "age_h": round(age_h, 1),
        "vel": round(vel), "vel_prev": round(vel_prev) if vel_prev is not None else None,
        "gain": gain, "d24": d24, "d24_est": d24_est, "c24": c24,
        "lr": round(l / v * 10000, 1) if v else 0,
        "cr": round(c / v * 10000, 1) if v else 0,
    }


def kind_of(title, kinds):
    for k, words in kinds.items():
        if any(w in title for w in words):
            return k
    return "その他" if kinds else ""


def is_mine(channel):
    mine = SECRETS.get("my_channels") or CFG.get("my_channels", [])
    return any(m in channel for m in mine)


def build_rankings(pool, subs, registered_ids):
    out = {}
    genres = CFG["genres"] + [{"id": "_trending", "name": "全体の急上昇", "kinds": {}, "must_include": []}]
    for g in genres:
        rows = []
        for vid, p in pool.items():
            if g["id"] not in p.get("genres", []) or "title" not in p:
                continue
            if not p.get("duration") or p["duration"] > CFG["max_duration_sec"]:
                continue  # 0秒＝ライブ配信・長すぎるものは外す
            src = p.get("src", [])
            if g["id"] != "_trending" and not JA.search(p["title"]):
                continue
            mi = g.get("must_include") or []
            if mi and "channel" not in src and not any(w in p["title"] for w in mi):
                continue
            m = metrics(p)
            if not m:
                continue
            rows.append({
                "id": vid, "t": p["title"], "ch": p["channel"], "chId": p["channelId"],
                "sub": subs.get(p["channelId"]), "thumb": p.get("thumb", ""),
                "pub": p["published"], "dur": p.get("duration", 0),
                "kind": kind_of(p["title"], g.get("kinds", {})),
                "mine": is_mine(p["channel"]),
                "reg": p["channelId"] in registered_ids,
                **m,
            })
        rows.sort(key=lambda r: r["d24"], reverse=True)
        cap, per = CFG.get("per_channel_max", 3), Counter()
        capped = []
        for r in rows:  # 1チャンネルが上位を埋めないように
            if per[r["chId"]] < cap or r["mine"]:
                capped.append(r)
                per[r["chId"]] += 1
        rows = capped[:max(CFG["top_n"] * 3, 60)]
        if rows:
            lr_avg = sum(r["lr"] for r in rows) / len(rows)
            cr_avg = sum(r["cr"] for r in rows) / len(rows)
        else:
            lr_avg = cr_avg = 0
        for r in rows:
            r["hot_like"] = r["lr"] >= lr_avg * 1.5 and r["v"] >= 3000
            r["hot_cmt"] = r["cr"] >= cr_avg * 1.5 and r["v"] >= 3000
        out[g["id"]] = {"name": g["name"], "kinds": list(g.get("kinds", {}).keys()),
                        "lr_avg": round(lr_avg, 1), "cr_avg": round(cr_avg, 1), "rows": rows}
    return out


# ---------- 人気コメント ----------
def fetch_top_comments(rankings, store):
    top = CFG["top_n"]
    today = datetime.now(JST).strftime("%Y-%m-%d")
    for gid, g in rankings.items():
        for r in g["rows"][:top]:
            ent = store.get(r["id"])
            if ent and ent.get("day") == today:
                continue
            if r["c"] == 0:
                continue
            try:
                res = api("commentThreads", 1, part="snippet", videoId=r["id"], order="relevance",
                          maxResults=5, textFormat="plainText")
            except (RuntimeError, urllib.error.URLError) as e:
                # コメントは飾りなので、1本取れないだけで更新全体を止めない（2026-12-12の朝に400で停止した）
                print(f"[コメント] {r['id']} は取れないので飛ばします: {' '.join(str(e).split())[:200]}")
                continue
            cs = []
            for it in res.get("items", []):
                s = it["snippet"]["topLevelComment"]["snippet"]
                cs.append({"text": s.get("textDisplay", "")[:200], "likes": s.get("likeCount", 0),
                           "replies": it["snippet"].get("totalReplyCount", 0)})
            cs.sort(key=lambda x: x["likes"], reverse=True)
            store[r["id"]] = {"day": today, "top": cs[:3]}
    return store


# ---------- 言葉のまとめ ----------
STOP = set("""shorts short ショート 動画 公式 切り抜き 反応集 反応 アニメ 漫画 マンガ 雑学 解説 まとめ
ニュース チャンネル 日本 まじ 本当 最新 これ それ あれ""".split())
TOKEN = re.compile(r"\d+選|[ァ-ヴー]{2,}|[一-龥々]{2,}|[A-Za-z]{3,}|[ぁ-ん]{3,}")
HIRA_STOP = set("ください ですか ている ていた ました ません だった という として から です".split())


def tokens(text):
    out = []
    for w in TOKEN.findall(text):
        wl = w.lower()
        if wl in STOP or w in HIRA_STOP or w.startswith("#"):
            continue
        out.append(re.sub(r"^\d+選$", "〇選", w))
    return out


def word_summary(today_key):
    days = sorted(f[:-5] for f in os.listdir(HIST) if f.endswith(".json"))
    t = datetime.strptime(today_key, "%Y-%m-%d")
    this_w = [d for d in days if 0 <= (t - datetime.strptime(d, "%Y-%m-%d")).days < 7]
    last_w = [d for d in days if 7 <= (t - datetime.strptime(d, "%Y-%m-%d")).days < 14]
    comments = load(os.path.join(DATA, "comments.json"), {})

    def count(dlist):
        per, per_c = {}, {}
        for d in dlist:
            h = load(os.path.join(HIST, d + ".json"), {})
            for gid, rows in h.get("rank", {}).items():
                cnt = per.setdefault(gid, Counter())
                ccnt = per_c.setdefault(gid, Counter())
                seen = set()
                for r in rows[:CFG["top_n"]]:
                    if r["id"] in seen:
                        continue
                    seen.add(r["id"])
                    cnt.update(set(tokens(r["t"])))
                    for cm in comments.get(r["id"], {}).get("top", []):
                        ccnt.update(set(tokens(cm["text"])))
        return per, per_c

    now_c, now_cc = count(this_w)
    prev_c, _ = count(last_w)
    names = {g["id"]: g["name"] for g in CFG["genres"]}
    out = {}
    for gid, cnt in now_c.items():
        own = set(tokens(names.get(gid, "")))
        words = []
        for w, n in cnt.most_common(40):
            if w in own or n < 2:
                continue
            p = prev_c.get(gid, Counter()).get(w, 0)
            words.append({"w": w, "n": n, "prev": p, "up": bool(last_w) and n >= p * 1.5 + 1})
            if len(words) >= 15:
                break
        cw = [{"w": w, "n": n} for w, n in now_cc.get(gid, Counter()).most_common(15) if w not in own]
        out[gid] = {"titles": words, "comments": cw}
    return {"days": len(this_w), "has_prev": bool(last_w), "genres": out}


# ---------- 登録候補 ----------
def candidates(today_key, registered_ids):
    days = sorted(f[:-5] for f in os.listdir(HIST) if f.endswith(".json"))[-7:]
    hit = {}
    for d in days:
        h = load(os.path.join(HIST, d + ".json"), {})
        for gid, rows in h.get("rank", {}).items():
            if gid == "_trending":
                continue
            for r in rows[:CFG["top_n"]]:
                if r.get("chId") in registered_ids or is_mine(r.get("ch", "")):
                    continue
                e = hit.setdefault((gid, r["chId"]), {"ch": r["ch"], "chId": r["chId"], "genre": gid, "days": set(), "best": 99})
                e["days"].add(d)
                e["best"] = min(e["best"], r["rank"])
    out = [{**e, "days": len(e["days"])} for e in hit.values() if len(e["days"]) >= 2]
    out.sort(key=lambda e: (-e["days"], e["best"]))
    return out[:30]


# ---------- 通知 ----------
def notify(rankings, prev_ranks):
    hook = SECRETS.get("discord_webhook")
    sent_path = os.path.join(DATA, "notified.json")
    sent = load(sent_path, {})
    nc = CFG["notify"]
    alerts = []
    for gid, g in rankings.items():
        for i, r in enumerate(g["rows"][:CFG["top_n"]]):
            reason = None
            if r["vel_prev"] and r["gain"] and r["vel"] >= r["vel_prev"] * nc["jump_ratio"] and r["gain"] >= nc["min_gain"]:
                reason = f"勢いが{r['vel'] / max(r['vel_prev'], 1):.1f}倍に跳ねた"
            elif i < 10 and prev_ranks.get(gid) is not None and r["id"] not in prev_ranks[gid] and r["d24"] >= nc["min_gain"]:
                reason = f"{i + 1}位に初登場"
            if not reason:
                continue
            key = f"{gid}:{r['id']}:{reason[:4]}"
            if key in sent:
                continue
            alerts.append((key, g["name"], i + 1, r, reason))
    alerts = alerts[:nc["max_per_run"]]
    if not alerts:
        return 0
    if not hook:
        print(f"[通知] {len(alerts)}件あり（secrets.json に discord_webhook が無いので送らず）")
        for _, gname, rk, r, reason in alerts:
            print(f"  - [{gname}] {rk}位 {reason}: {r['t'][:40]}")
        return len(alerts)
    for key, gname, rk, r, reason in alerts:
        embed = {
            "title": r["t"][:250],
            "url": f"https://www.youtube.com/shorts/{r['id']}",
            "description": f"【{gname}】{rk}位・{reason}\n{r['ch']}\n再生 {r['v']:,}／1日 +{r['d24']:,}／勢い {r['vel']:,}回/時\nいいね {r['l']:,}／コメント {r['c']:,}",
            "thumbnail": {"url": r["thumb"]},
        }
        body = json.dumps({"username": "ショート急上昇", "embeds": [embed]}).encode("utf-8")
        req = urllib.request.Request(hook, data=body, headers={"Content-Type": "application/json", "User-Agent": "shorts-ranking/1.0"})
        try:
            urllib.request.urlopen(req, timeout=20).read()
            sent[key] = now().isoformat()
        except Exception as e:
            print("[通知失敗]", e)
        time.sleep(1)
    cutoff = (now() - timedelta(days=10)).isoformat()
    sent = {k: v for k, v in sent.items() if v >= cutoff}
    save(sent_path, sent)
    return len(alerts)


def notify_test():
    """Discord に届くか確かめる用。各ボタンの1位を1通にまとめて送る。"""
    hook = SECRETS.get("discord_webhook")
    if not hook:
        sys.exit("[テスト] discord_webhook が設定されていません")
    s = open(os.path.join(DATA, "data.js"), encoding="utf-8").read()
    d = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))
    lines = []
    for gid in d["order"]:
        g = d["genres"][gid]
        if g["rows"]:
            r = g["rows"][0]
            lines.append(f"**{g['name']}** 1位: [{r['t'][:40]}](https://www.youtube.com/shorts/{r['id']}) 1日 +{r['d24']:,}")
    embed = {"title": "テスト通知：届いていればOKです", "description": "\n".join(lines)[:4000]}
    body = json.dumps({"username": "ショート急上昇", "embeds": [embed]}).encode("utf-8")
    req = urllib.request.Request(hook, data=body, headers={"Content-Type": "application/json", "User-Agent": "shorts-ranking/1.0"})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except urllib.error.HTTPError as e:
        hint = "ウェブフックが見つかりません。Discordで作り直した場合は、GitHubの DISCORD_WEBHOOK を新しいURLに貼り替えてください" if e.code in (401, 404) else ""
        sys.exit(f"[テスト] 送信失敗 HTTP {e.code} {hint}")
    print("[テスト] Discord に送りました")


# ---------- 出力 ----------
def write_outputs(rankings, mode, demo=False):
    today_key = datetime.now(JST).strftime("%Y-%m-%d")
    yest_key = (datetime.now(JST) - timedelta(days=1)).strftime("%Y-%m-%d")
    yest = load(os.path.join(HIST, yest_key + ".json"), {})
    prev_ranks = {gid: {r["id"]: r["rank"] for r in rows} for gid, rows in yest.get("rank", {}).items()}
    today_prev = load(os.path.join(HIST, today_key + ".json"), {})
    same_day_ranks = {gid: {r["id"]: r["rank"] for r in rows} for gid, rows in today_prev.get("rank", {}).items()}

    for gid, g in rankings.items():
        pr = prev_ranks.get(gid)
        for i, r in enumerate(g["rows"]):
            r["rank"] = i + 1
            if pr is None:
                r["move"] = None
            elif r["id"] in pr:
                r["move"] = pr[r["id"]] - (i + 1)
            else:
                r["move"] = "new"

    hist = {"rank": {gid: [{"id": r["id"], "t": r["t"], "ch": r["ch"], "chId": r["chId"], "rank": r["rank"]}
                           for r in g["rows"][:CFG["top_n"]]] for gid, g in rankings.items()}}
    save(os.path.join(HIST, today_key + ".json"), hist)

    cache = load(os.path.join(DATA, "channel_cache.json"), {})
    registered_ids = {c["id"] for c in cache.values()}
    comments = load(os.path.join(DATA, "comments.json"), {})
    for g in rankings.values():
        for r in g["rows"][:CFG["top_n"]]:
            r["top_comments"] = comments.get(r["id"], {}).get("top", [])

    n_alert = 0 if demo else notify(rankings, prev_ranks or same_day_ranks or {})
    payload = {
        "updated": datetime.now(JST).strftime("%Y-%m-%d %H:%M"),
        "mode": mode, "demo": demo, "units": units_used, "alerts": n_alert,
        "order": [g["id"] for g in CFG["genres"]] + ["_trending"],
        "top_n": CFG["top_n"],
        "genres": rankings,
        "words": word_summary(today_key),
        "candidates": candidates(today_key, registered_ids),
        "channels": [{"name": k, **v} for k, v in cache.items()],
    }
    for g in payload["genres"].values():
        for r in g["rows"]:
            r.pop("mine", None)
    js = "window.RANKING_DATA = " + json.dumps(payload, ensure_ascii=False) + ";\n"
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write(js)
    print(f"[完了] {payload['updated']} mode={mode} 使ったユニット={units_used} 通知={n_alert}")
    for gid in payload["order"]:
        g = payload["genres"].get(gid, {"rows": []})
        print(f"  {g.get('name', gid)}: {len(g['rows'])}本")


def run(mode):
    if not SECRETS.get("youtube_api_key"):
        sys.exit("secrets.json に youtube_api_key がありません。README の手順でキーを入れてください。")
    pool_path = os.path.join(DATA, "pool.json")
    pool = load(pool_path, {})
    try:
        if mode == "full" or not pool:
            pool = gather_candidates(pool)
        pool = refresh_stats(pool)
        pool = prune(pool)
        save(pool_path, pool)
        cache = load(os.path.join(DATA, "channel_cache.json"), {})
        rankings = build_rankings(pool, load(os.path.join(DATA, "subs.json"), {}), {c["id"] for c in cache.values()})
        if mode == "full":
            cpath = os.path.join(DATA, "comments.json")
            store = load(cpath, {})
            try:
                store = fetch_top_comments(rankings, store)
            finally:
                keep = {r["id"] for g in rankings.values() for r in g["rows"]}
                save(cpath, {k: v for k, v in store.items() if k in keep})
        write_outputs(rankings, mode)
    except QuotaError as e:
        save(pool_path, pool)
        print("[停止] 今日の無料枠を使い切りました。明日の17時（日本時間）に戻ります。", e)
        sys.exit(2)


# ---------- デモ ----------
def demo():
    rnd = random.Random(7)
    topics = {
        "yani": ["最新話の反応まとめ", "このシーンで全員固まった", "知らないと損する裏設定3選", "海外ニキの反応"],
        "seiana": ["最新話の反応", "会長のギャップがすごい", "意外と知らない小ネタ3選", "このコマで全員察した"],
        "kusuriya": ["猫猫の推理に全員震えた", "壬氏の本音が出た回の反応", "後宮の裏設定5選", "原作勢の反応"],
        "sansen": ["意外な特技を持つ芸能人3選", "実は元同級生だった芸能人3選", "ひと目で分かるギャップ3選"],
        "geino": ["意外と高身長な芸能人", "実は〇〇だった芸能人", "共演NGと噂の2人"],
        "trend": ["今日の話題を1分で", "急に流行り始めたもの", "知らないと置いてかれる話題"],
        "_trending": ["今日バズったショート", "話題の瞬間", "1分で分かる"],
    }
    rankings = {}
    genres = CFG["genres"] + [{"id": "_trending", "name": "全体の急上昇", "kinds": {}}]
    for g in genres:
        rows = []
        for i in range(30):
            title = f"【デモ】{rnd.choice(topics[g['id']])}"
            kind = kind_of(title, g.get("kinds", {}))
            v = int(5000 + rnd.random() ** 2 * 1500000)
            age = round(2 + rnd.random() * 46, 1)
            l = int(v * (0.01 + rnd.random() * 0.05))
            c = int(v * (0.0005 + rnd.random() * 0.004))
            vel = int(v / age * (0.5 + rnd.random()))
            vp = int(vel / (1 + rnd.random() * 4)) if rnd.random() < 0.2 else int(vel * (0.7 + rnd.random() * 0.5))
            mine = rnd.random() < 0.05
            ch = "（デモ）自分のチャンネル" if mine else f"（デモ）サンプルch {chr(65 + rnd.randint(0, 11))}"
            rows.append({
                "id": f"demo{g['id']}{i}", "t": title,
                "ch": ch, "chId": "UCdemo" + ch[-1], "sub": int(2000 + rnd.random() * 300000), "thumb": "",
                "pub": (now() - timedelta(hours=age)).isoformat(), "dur": rnd.randint(25, 60), "kind": kind,
                "mine": mine, "reg": rnd.random() < 0.5, "v": v, "l": l, "c": c, "age_h": age, "vel": vel, "vel_prev": vp,
                "gain": vel * 6, "d24": int(min(v, vel * 24)), "d24_est": False, "c24": int(c * 0.6),
                "lr": round(l / v * 10000, 1), "cr": round(c / v * 10000, 1),
                "top_comments": [{"text": "（デモ）ここのシーン何回見ても笑う", "likes": rnd.randint(100, 5000), "replies": rnd.randint(0, 40)},
                                 {"text": "（デモ）わかる、自分もA派", "likes": rnd.randint(50, 2000), "replies": rnd.randint(0, 20)},
                                 {"text": "（デモ）最後の一言が好き", "likes": rnd.randint(10, 800), "replies": 0}],
            })
        rows.sort(key=lambda r: r["d24"], reverse=True)
        lr_avg = sum(r["lr"] for r in rows) / len(rows)
        cr_avg = sum(r["cr"] for r in rows) / len(rows)
        for i, r in enumerate(rows):
            r["rank"] = i + 1
            r["move"] = rnd.choice([None, "new", -3, -1, 0, 1, 2, 5])
            r["hot_like"] = r["lr"] >= lr_avg * 1.5
            r["hot_cmt"] = r["cr"] >= cr_avg * 1.5
        rankings[g["id"]] = {"name": g["name"], "kinds": list(g.get("kinds", {}).keys()),
                             "lr_avg": round(lr_avg, 1), "cr_avg": round(cr_avg, 1), "rows": rows[:CFG["top_n"]]}
    words = {"days": 7, "has_prev": True, "genres": {g["id"]: {
        "titles": [{"w": w, "n": rnd.randint(2, 12), "prev": rnd.randint(0, 6), "up": rnd.random() < 0.3}
                   for w in ["ギャップ", "意外", "〇選", "最新話", "全員", "反応", "裏設定", "本音"]],
        "comments": [{"w": w, "n": rnd.randint(2, 20)} for w in ["わかる", "最高", "何回", "好き"]]} for g in CFG["genres"]}}
    payload = {"updated": datetime.now(JST).strftime("%Y-%m-%d %H:%M"), "mode": "demo", "demo": True, "units": 0, "alerts": 0,
               "order": [g["id"] for g in CFG["genres"]] + ["_trending"], "top_n": CFG["top_n"], "genres": rankings,
               "words": words,
               "candidates": [{"ch": "（デモ）未登録ch X", "chId": "UCx", "genre": "sansen", "days": 3, "best": 4},
                              {"ch": "（デモ）未登録ch Y", "chId": "UCy", "genre": "trend", "days": 2, "best": 11}],
               "channels": []}
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.RANKING_DATA = " + json.dumps(payload, ensure_ascii=False) + ";\n")
    print("[デモ] data/data.js を架空データで作りました")


if __name__ == "__main__":
    import unicodedata, traceback
    m = unicodedata.normalize("NFKC", sys.argv[1] if len(sys.argv) > 1 else "full").strip().lower()
    gh = os.environ.get("GITHUB_ACTIONS") == "true"
    try:
        if m == "demo":
            demo()
        elif m.startswith("test") or m.startswith("テスト") or m.startswith("てすと"):
            notify_test()
        elif m in ("full", "refresh"):
            run(m)
        else:
            raise SystemExit(f"mode が分かりません: {m!r}（full / refresh / test のどれか）")
    except SystemExit as e:
        if e.code not in (None, 0):
            print(f"::error::{e.code}" if gh else e.code)
            sys.exit(1)
    except Exception as e:
        traceback.print_exc()
        if gh:
            print(f"::error::{type(e).__name__}: {str(e)[:300]}")
        sys.exit(1)
