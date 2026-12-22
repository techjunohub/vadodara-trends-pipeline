#!/bin/bash
# Daily job, run by .github/workflows/daily.yml (or launchd on the Mac): one Apify poll per local day (13 accounts x 4 posts), cost appended to logs/poll.log,
# then rule-based tagging of untagged posts and a report.json rebuild.
# Guard: RunAtLoad fires on every login/reboot, so skip unless it's past 09:00 and no poll has succeeded today.
# --force skips the guard (manual test runs only).
# Stays inside this repo: launchd jobs can't access ~/Desktop. The workflow commits the data; scripts/publish.sh deploys the dashboard.
cd "$(dirname "$0")/.." || exit 1
PY=${PY:-.venv/bin/python}   # .env (APIFY_TOKEN) is loaded by the code itself via python-dotenv
echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z') daily_poll start $*"

if [ "$1" != "--force" ]; then
  if [ "$(date +%H)" -lt 9 ]; then echo "skip: before 09:00 local; the 09:00 trigger will run it"; exit 0; fi
  done_today=$(/usr/bin/sqlite3 data/trend.db "SELECT count(*) FROM runs WHERE command='poll' AND status='ok'
    AND date(started_at,'localtime')=date('now','localtime')") || { echo "guard: db check failed"; exit 1; }
  if [ "$done_today" -gt 0 ]; then echo "skip: a poll already succeeded today"; exit 0; fi
fi

# Wait for network (the Mac may have just woken). Any HTTP response counts as online.
NET_TRIES=5 NET_WAIT=60 online=0
for ((i = 1; i <= NET_TRIES; i++)); do
  if curl -s -o /dev/null --max-time 10 https://api.apify.com/; then
    echo "network check $i/$NET_TRIES: online"; online=1; break
  fi
  echo "network check $i/$NET_TRIES: offline ($(date '+%H:%M:%S'))"
  [ "$i" -lt "$NET_TRIES" ] && sleep "$NET_WAIT"
done
if [ "$online" -eq 0 ]; then echo "skip: still offline after $NET_TRIES checks"; exit 1; fi

since=$(date -u +%Y-%m-%dT%H:%M:%S+00:00)
$PY trend.py poll --source accounts_apify --location vadodara --max-accounts 13 --posts-per-account 4
status=$?
PYTHONPATH=. $PY scripts/apify_cost.py "$since"   # log cost even when the poll failed: a started run may still have billed
$PY trend.py tag || status=1   # free local rules: tags new posts (and any left over from a failed day)
$PY trend.py report || status=1   # always leave data/report.json current
echo "=== $(date '+%H:%M:%S') daily_poll end exit=$status"
exit $status
