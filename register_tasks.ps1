# 毎日の自動更新をWindowsタスクスケジューラに登録する（8:00=朝の全部更新、14:00/20:00=数字の取り直し）
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command py).Source
$full = New-ScheduledTaskAction -Execute $py -Argument "-3 -X utf8 `"$dir\collect.py`" full" -WorkingDirectory $dir
$ref  = New-ScheduledTaskAction -Execute $py -Argument "-3 -X utf8 `"$dir\collect.py`" refresh" -WorkingDirectory $dir
$set  = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "ShortsRanking_Morning" -Action $full -Trigger (New-ScheduledTaskTrigger -Daily -At 8:00) -Settings $set -Force | Out-Null
Register-ScheduledTask -TaskName "ShortsRanking_Day" -Action $ref -Trigger @((New-ScheduledTaskTrigger -Daily -At 14:00),(New-ScheduledTaskTrigger -Daily -At 20:00)) -Settings $set -Force | Out-Null
Write-Host "登録しました: ShortsRanking_Morning (8:00) / ShortsRanking_Day (14:00, 20:00)"
