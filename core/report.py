"""Build report.json (schema_version 1): the contract the dashboard consumes. Pure logic, no network.

Doc keys (TREND_OPTIONS.md "Report format") are kept as-is; extra keys are additive:
- period    = the report window (posts first-seen within WINDOW_DAYS)
- last_saved_at = the newest reading stored for a listed account, i.e. the last collection that saved posts. generated_at
  moves on every rebuild, even after a failed poll, so it says nothing about how fresh the data is.
- coverage  = doc shape; gaps = errored collect/poll runs in the window
- categories = breakdown by niche; languages / formats are the same shape by language / media_type
- change_pct, rising, summary need period-over-period comparison / an LLM narrative, not built yet:
  emitted as null / [] / null rather than invented.
- top_posts = scored posts only, ranked by velocity. Unscored posts are counted in meta, never ranked.
- posts = every post in the window, for the dashboard's drill-downs: niche and language named as in categories and
  languages, hashtags lowercased and unique as in history.hashtags, velocity_per_hr null
  until a post has two readings, sorted by velocity then likes + comments (unknown last). Captions are cut to CAPTION_MAX
  characters to keep the file small; top_posts keeps them whole.
- niche_period = the niche breakdown over posts made in the last NICHE_DAYS days, with those posts listed as in posts: the
  report window is too short for most niches to have enough posts for an average. Days before history.from hold only each
  account's last few posts, so its averages can be read but its counts over time can't.
- engagement_avg = mean likes+comments per post over the engagement_posts whose counts are both known (no follower rate:
  followers aren't collected). null when none are known.
- history = posts by IST day posted, up to HISTORY_DAYS, never before every listed account was being collected: earlier
  days hold only each account's last few posts, so counting them would fake a rise.
- only posts whose account is listed for the location in config/accounts.yaml; dropped accounts stay in the DB.
"""
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import yaml

from core import db, scoring
from sources.accounts_apify import load_accounts

SCHEMA_VERSION = 1
WINDOW_DAYS = 3  # what the dashboard lists and breaks down; velocity still uses every stored reading
HISTORY_DAYS = 56
NICHE_DAYS = 30
NICHE_TOP = 5
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_TOP = 20
CAPTION_MAX = 280
DEFAULT_OUT = os.path.join(os.path.dirname(db.DB_PATH), "report.json")
LOCATIONS_YAML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "locations.yaml")


def engagement(likes, comments):
    return None if likes is None or comments is None else likes + comments


def breakdown(posts, key):
    """[{name, posts, engagement, engagement_avg, engagement_posts, change_pct}] sorted by posts desc.
    engagement = sum of known latest engagement."""
    counts, eng, known = Counter(), defaultdict(int), Counter()
    for p in posts:
        name = p[key] or ("untagged" if key in ("niche", "language") else "unknown")
        counts[name] += 1
        eng[name] += p["engagement"] or 0
        known[name] += p["engagement"] is not None
    return [{"name": n, "posts": c, "engagement": eng[n], "change_pct": None,
             "engagement_avg": round(eng[n] / known[n], 1) if known[n] else None, "engagement_posts": known[n]}
            for n, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def short(caption):
    return caption if caption is None or len(caption) <= CAPTION_MAX else caption[:CAPTION_MAX - 1].rstrip() + "…"


def window_posts(posts, scores):
    """Every post in the window, with the fields its row needs. Fastest first, then most likes + comments."""
    rows = []
    for code, p in posts.items():
        v = (scores.get(code) or {}).get("velocity")
        rows.append({
            "url": f"https://www.instagram.com/p/{code}/", "account": p["account"], "caption": short(p["caption"]),
            "media_type": p["media_type"], "niche": p["niche"] or "untagged", "language": p["language"] or "untagged",
            "hashtags": sorted({t.lower() for t in json.loads(p["hashtags"] or "[]")}), "posted_at": p["posted_at"],
            "likes": p["likes"], "comments": p["comments"], "engagement": p["engagement"],
            "velocity_per_hr": None if v is None else round(v, 2)})
    rows.sort(key=lambda r: (r["velocity_per_hr"] is None, -(r["velocity_per_hr"] or 0),
                             r["engagement"] is None, -(r["engagement"] or 0), r["url"]))
    return rows


def ist_day(stamp):
    return datetime.fromisoformat(stamp).astimezone(IST).date().isoformat()


def history(conn, accounts, scores, now):
    """Hashtag and niche counts per IST day posted, and each niche's top posts by likes + comments."""
    marks = ",".join("?" * len(accounts))
    started = [r[0] for r in conn.execute(
        f"SELECT MIN(first_seen) FROM posts WHERE account IN ({marks}) GROUP BY account", accounts)]
    today = ist_day(now.isoformat())
    since = max(ist_day(max(started)) if started else today, ist_day((now - timedelta(days=HISTORY_DAYS)).isoformat()))
    tags, tag_accounts, days, by_niche = defaultdict(Counter), defaultdict(set), {}, defaultdict(list)
    for r in conn.execute(
            "SELECT p.shortcode, p.account, p.caption, p.hashtags, p.media_type, p.posted_at, t.niche FROM posts p "
            f"LEFT JOIN tags t USING (shortcode) WHERE p.posted_at IS NOT NULL AND p.account IN ({marks})", accounts):
        day = ist_day(r["posted_at"])
        if not since <= day <= today:
            continue
        s = scores.get(r["shortcode"])
        likes, comments = (s["likes"], s["comments"]) if s else (None, None)
        eng, niche = engagement(likes, comments), r["niche"] or "untagged"
        for tag in {t.lower() for t in json.loads(r["hashtags"] or "[]")}:  # once per post
            tags[tag][day] += 1
            tag_accounts[tag].add(r["account"])
        cell = days.setdefault((day, niche), {"date": day, "niche": niche, "posts": 0, "engagement": None})
        cell["posts"] += 1
        if eng is not None:
            cell["engagement"] = (cell["engagement"] or 0) + eng
            by_niche[niche].append({
                "url": f"https://www.instagram.com/p/{r['shortcode']}/", "account": r["account"], "caption": r["caption"],
                "media_type": r["media_type"], "posted_at": r["posted_at"], "likes": likes, "comments": comments,
                "engagement": eng})
    return {
        "from": since, "to": today,
        "hashtags": [{"tag": t, "posts": sum(c.values()), "accounts": len(tag_accounts[t]),
                      "by_day": dict(sorted(c.items()))}
                     for t, c in sorted(tags.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))],
        "niche_days": [days[k] for k in sorted(days)],
        "niche_top_posts": [{"niche": n, "posts": sorted(ps, key=lambda p: -p["engagement"])[:NICHE_TOP]}
                            for n, ps in sorted(by_niche.items())],
    }


def run_summary(conn, since):
    rows = conn.execute("SELECT * FROM runs WHERE command IN ('collect','poll') AND started_at >= ? "
                        "ORDER BY started_at", (since,)).fetchall()
    summary = {c: {"runs": 0, "ok": 0, "error": 0, "requests": 0, "last_finished_at": None} for c in ("collect", "poll")}
    gaps = []
    for r in rows:
        s = summary[r["command"]]
        s["runs"] += 1
        s["ok" if r["status"] == "ok" else "error"] += 1
        s["requests"] += r["requests"]
        s["last_finished_at"] = r["finished_at"] or s["last_finished_at"]
        if r["status"] == "error":
            gaps.append({"command": r["command"], "started_at": r["started_at"], "error": r["error"]})
    return summary, gaps


def location_name(key):
    with open(LOCATIONS_YAML) as f:
        return ((yaml.safe_load(f) or {}).get(key) or {}).get("name", key)


def load_posts(conn, accounts, column, since, scores):
    """{shortcode: post} for the listed accounts' posts whose first_seen or posted_at is at or after since, with latest counts."""
    posts = {r["shortcode"]: dict(r) for r in conn.execute(
        "SELECT p.shortcode, p.source, p.account, p.caption, p.hashtags, p.media_type, p.posted_at, t.niche, t.language "
        f"FROM posts p LEFT JOIN tags t USING (shortcode) WHERE p.{column} >= ? "
        f"AND p.account IN ({','.join('?' * len(accounts))})", (since, *accounts))}
    for code, p in posts.items():
        s = scores.get(code) or {}
        p["likes"], p["comments"] = s.get("likes"), s.get("comments")
        p["engagement"] = engagement(p["likes"], p["comments"])
    return posts


def niche_period(conn, accounts, scores, now):
    since = (now - timedelta(days=NICHE_DAYS)).isoformat()
    posts = load_posts(conn, accounts, "posted_at", since, scores)
    return {"from": since, "to": now.isoformat(), "days": NICHE_DAYS,
            "categories": breakdown(posts.values(), "niche"), "posts": window_posts(posts, scores)}


def build(conn=None, top=DEFAULT_TOP, location="vadodara", now=None, accounts=None):
    """accounts: handles to report on; default = the location's list in config/accounts.yaml."""
    conn = conn or db.connect()
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=WINDOW_DAYS)).isoformat()
    accounts = list(accounts if accounts is not None else load_accounts(location))
    all_scores = {r["shortcode"]: r for r in scoring.ranked(conn)}
    posts = load_posts(conn, accounts, "first_seen", since, all_scores)
    scores = {c: r for c, r in all_scores.items() if c in posts}

    scored = [r for r in scores.values() if r["velocity"] is not None]
    scored.sort(key=lambda r: -r["velocity"])
    reasons = Counter((scores[c]["reason"] if c in scores else "no snapshots") for c in posts
                      if c not in scores or scores[c]["velocity"] is None)
    top_posts = []
    for rank, s in enumerate(scored[:top], 1):
        p = posts[s["shortcode"]]
        top_posts.append({
            "rank": rank, "shortcode": p["shortcode"], "url": f"https://www.instagram.com/p/{p['shortcode']}/",
            "account": p["account"], "caption": p["caption"], "media_type": p["media_type"],
            "niche": p["niche"], "language": p["language"], "velocity_per_hr": round(s["velocity"], 2),
            "engagement": p["engagement"], "likes": p["likes"], "comments": p["comments"],
            "snapshot_count": s["snapshots"], "posted_at": p["posted_at"],
        })
    last_saved_at = conn.execute(
        "SELECT MAX(s.checked_at) FROM snapshots s JOIN posts p USING (shortcode) "
        f"WHERE p.account IN ({','.join('?' * len(accounts))})", accounts).fetchone()[0]
    runs, gaps = run_summary(conn, since)
    return {
        "schema_version": SCHEMA_VERSION,
        "source": ", ".join(sorted({p["source"] for p in posts.values()})) or None,  # every source in the window
        "location": location_name(location),
        "generated_at": now.isoformat(),
        "last_saved_at": last_saved_at,
        "period": {"from": since, "to": now.isoformat(), "days": WINDOW_DAYS},
        "coverage": {"posts": len(posts), "requests": runs["collect"]["requests"] + runs["poll"]["requests"],
                     "gaps": gaps},
        "categories": breakdown(posts.values(), "niche"),
        "languages": breakdown(posts.values(), "language"),
        "formats": breakdown(posts.values(), "media_type"),
        "niche_period": niche_period(conn, accounts, all_scores, now),
        "history": history(conn, accounts, all_scores, now),
        "rising": [],
        "top_posts": top_posts,
        "posts": window_posts(posts, scores),
        "meta": {
            "posts_total": len(posts),
            "posts_scored": len(scored),
            "posts_unscored": sum(reasons.values()),
            "unscored_reasons": dict(sorted(reasons.items())),
            "posts_untagged": sum(1 for p in posts.values() if p["niche"] is None),
            "runs": runs,
        },
        "summary": None,
    }


def write(report, path=DEFAULT_OUT):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)  # keep Gujarati/Devanagari captions readable
        f.write("\n")
    os.replace(tmp, path)  # never leave a half-written contract file
    return path
