"""Print usageTotalUsd of the newest apify/instagram-scraper run started at/after argv[1] (ISO UTC).
Used by daily_poll.sh to put each poll's dollar cost in logs/poll.log."""
import sys
from datetime import datetime

from sources import accounts_apify as aa


def main(since_iso):
    since = datetime.fromisoformat(since_iso)
    http = aa.make_session(aa.load_token())
    # shortcut: assumes no other run of this actor starts in the same window; tag runs if that changes
    runs = aa.api(http, "GET", f"/acts/{aa.ACTOR}/runs", params={"desc": "true", "limit": 1})["data"]["items"]
    if not runs or datetime.fromisoformat(runs[0]["startedAt"].replace("Z", "+00:00")) < since:
        print("apify cost: no Apify run started by this poll")
        return 0
    run = aa.api(http, "GET", f"/actor-runs/{runs[0]['id']}")["data"]
    print(f"apify cost: run {run['id']} {run['status']} usageTotalUsd=${run.get('usageTotalUsd')}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except aa.StopRun as e:
        print(f"apify cost: lookup failed: {e}", file=sys.stderr)
        sys.exit(1)
