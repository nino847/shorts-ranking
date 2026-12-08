# ショート ジャンル別デイリーランキング

## ファイル
- `collect.py` … 集める本体（`full`=朝 / `refresh`=昼夜 / `demo`=架空データ）
- `config.json` … ジャンル（ボタン）・検索ワード・見張るチャンネル・自分のチャンネル
- `secrets.json` … APIキーとDiscordのURL（自分で作る。チャットに貼らない）
- `index.html` … 画面（スマホのホーム画面に置ける）
- `register_tasks.ps1` … 毎日の自動更新を登録

## 1. APIキーを作る（5分）
1. https://console.cloud.google.com/ を開く（コメントボットと同じGoogleアカウント）
2. 上のプロジェクト選択で、コメントボットのプロジェクトを選ぶ（新しく作ってもよい）
3. 左メニュー「APIとサービス」→「ライブラリ」→「YouTube Data API v3」→ 有効になっていなければ「有効にする」
4. 「APIとサービス」→「認証情報」→「＋認証情報を作成」→「APIキー」
5. できたキーの「キーを編集」→「APIの制限」で「YouTube Data API v3」だけにチェック → 保存
6. `secrets.example.json` をコピーして `secrets.json` にし、キーを貼る

## 2. 試しに動かす
    py -3 -X utf8 collect.py full
初回はチャンネル名をIDに変えるので約3,400ユニット、2回目以降は朝約2,000／昼夜は数十ユニット（無料枠は1日10,000）。

## 3. 毎日自動にする
    powershell -ExecutionPolicy Bypass -File register_tasks.ps1

## 4. 通知（Discord）
Discordのサーバー →チャンネルの設定→連携サービス→ウェブフック→新しいウェブフック→URLをコピー→ `secrets.json` の discord_webhook に貼る。

## 5. スマホで見る
PCだけなら `py -3 -m http.server 8765` → http://localhost:8765 。
スマホのホーム画面に置くには、GitHub Pages などに上げる（別途案内）。
