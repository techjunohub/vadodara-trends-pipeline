"""Re-scrape the curated accounts and APPEND a metrics snapshot for every tracked post seen (never overwrite).

Uses the same Apify actor run as collect (accounts_apify.scrape), so the same caps, item limit and
run timeout/cancel apply. Tracked = first-seen within POLL_WINDOW_HOURS; older posts have flattened.
Posts the scrape finds that we don't have yet are stored too, with their first snapshot.
"""
from datetime import datetime, timedelta, timezone

from core import db
from sources import accounts_apify as aa

POLL_WINDOW_HOURS = 72
SOURCE = aa.SOURCE


def poll(location_key="vadodara", max_accounts=aa.DEFAULT_MAX_ACCOUNTS,
         posts_per_account=aa.DEFAULT_POSTS_PER_ACCOUNT, conn=None, fetch=aa.fetch_items, now=None):
    """Returns the runs row plus posts_added. posts_seen = posts scraped, posts_new = snapshots appended."""
    conn = conn or db.connect()
    now = now or datetime.now(timezone.utc)
    run_id = conn.execute(
        "INSERT INTO runs (command, source, location, started_at) VALUES ('poll', ?, ?, ?)",
        (SOURCE, location_key, now.isoformat())).lastrowid
    conn.commit()
    requests_made, seen, appended, added, error = 0, 0, 0, 0, None
    try:
        handles, items, requests_made = aa.scrape(location_key, max_accounts, posts_per_account, fetch)
        since = (now - timedelta(hours=POLL_WINDOW_HOURS)).isoformat()
        known = {r[0]: r[1] >= since for r in conn.execute("SELECT shortcode, first_seen FROM posts")}
        checked_at = datetime.now(timezone.utc).isoformat()
        for item in items:
            seen += 1
            post, snap = aa.to_rows(item, checked_at, handles)
            code = post["shortcode"]
            if code not in known:
                added += aa.insert_post(conn, post, snap)
            elif known[code]:
                # plain INSERT: a clash on (shortcode, checked_at) errors instead of replacing history
                conn.execute("INSERT INTO snapshots VALUES (:shortcode,:checked_at,:likes,:comments,:plays)", snap)
                appended += 1
        conn.commit()
    except aa.StopRun as e:
        error = str(e)
    except Exception as e:  # record, then surface the traceback
        error = f"unexpected {type(e).__name__}: {e}"
        raise
    finally:
        conn.execute(
            "UPDATE runs SET finished_at=?, requests=?, posts_seen=?, posts_new=?, status=?, error=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), requests_made, seen, appended,
             "error" if error else "ok", error, run_id))
        conn.commit()
    return {**dict(conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()), "posts_added": added}
