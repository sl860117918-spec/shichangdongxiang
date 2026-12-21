#!/bin/bash
# 云服务器定时采集入口：拉最新代码 -> 采集当天数据 -> 有变化则提交推送
# 由 crontab 调用，北京时间 18:30 / 20:30
cd "$(dirname "$0")" || exit 1

# 先拉远端(本地电脑也会推送数据，避免 push 被拒)
/usr/bin/git pull --rebase -q

# 采集当天复盘(概念+原因) 与 kptt
/usr/bin/python3 collect.py

/usr/bin/git add cache/
if /usr/bin/git diff --cached --quiet; then
    echo "[collect] $(date '+%F %T') 数据无变化，跳过提交"
    exit 0
fi

/usr/bin/git commit -m "data: $(date +%F) 云端采集"
/usr/bin/git push
echo "[collect] $(date '+%F %T') 已提交并推送"
