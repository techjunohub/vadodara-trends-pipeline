"""Helpers every source shares: the hashtag rule, the stop-this-run error and the post insert."""
import re

HASHTAG_RE = re.compile(r"#[^\s#.,!?;:()\[\]{}\"'“”‘’]+")


class StopRun(Exception):
    """Unrecoverable for this run: do not retry."""


def insert_post(conn, post, snap):
    """Insert a post and its first snapshot unless the shortcode is already stored. Returns 1 if new, else 0."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO posts (shortcode, source, account, caption, hashtags, media_type, posted_at, "
        "location, first_seen, author) VALUES (:shortcode,:source,:account,:caption,:hashtags,:media_type,"
        ":posted_at,:location,:first_seen,:author)", post)
    if not cur.rowcount:
        return 0
    conn.execute("INSERT OR IGNORE INTO snapshots VALUES (:shortcode,:checked_at,:likes,:comments,:plays)", snap)
    return 1
