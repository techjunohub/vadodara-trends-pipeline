"""Velocity = engagement (likes + comments) growth per hour, computed from snapshots on read (no table)."""
from datetime import datetime

from core import db

MIN_GAP_HOURS = 0.25  # snapshots closer than 15 min give no usable velocity (and never divide by ~0)


def velocity(snapshots):
    """snapshots: [(checked_at_iso, likes, comments), ...]. Returns (velocity_per_hour or None, reason or None)."""
    if len(snapshots) < 2:
        return None, "insufficient history"
    timed = sorted((datetime.fromisoformat(s[0]), s[1], s[2]) for s in snapshots)
    first, last = timed[0], timed[-1]
    if None in (first[1], first[2], last[1], last[2]):
        return None, "missing metrics"  # e.g. hidden like counts; don't treat as 0
    hours = (last[0] - first[0]).total_seconds() / 3600
    if hours < MIN_GAP_HOURS:
        return None, "insufficient history"
    return ((last[1] + last[2]) - (first[1] + first[2])) / hours, None


def ranked(conn=None):
    """All posts with snapshots: scored ones by velocity desc, then unscored ones (velocity None + reason)."""
    conn = conn or db.connect()
    rows = conn.execute(
        "SELECT p.shortcode, p.account, t.niche, s.checked_at, s.likes, s.comments FROM posts p "
        "JOIN snapshots s USING (shortcode) LEFT JOIN tags t USING (shortcode) ORDER BY p.shortcode")
    posts = {}
    for code, account, niche, checked_at, likes, comments in rows:
        post = posts.setdefault(code, {"shortcode": code, "account": account, "niche": niche, "snaps": []})
        post["snaps"].append((checked_at, likes, comments))
    out = []
    for p in posts.values():
        v, reason = velocity(p["snaps"])
        _, likes, comments = max(p["snaps"], key=lambda s: datetime.fromisoformat(s[0]))
        out.append({"shortcode": p["shortcode"], "account": p["account"], "niche": p["niche"],
                    "snapshots": len(p["snaps"]), "velocity": v, "reason": reason,
                    "likes": likes, "comments": comments})  # likes/comments: latest snapshot
    return sorted(out, key=lambda r: (r["velocity"] is None, -(r["velocity"] or 0)))
