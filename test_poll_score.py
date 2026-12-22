"""Offline self-check: python -m unittest test_poll_score"""
import os
import tempfile
import unittest
from unittest import mock
from unittest import mock
from datetime import datetime, timedelta, timezone

from core import db, poll, scoring
from sources import accounts_apify as aa

T0 = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)


def at(**delta):
    return (T0 + timedelta(**delta)).isoformat()


class VelocityTest(unittest.TestCase):
    def test_growth_per_hour_uses_earliest_and_latest_regardless_of_order(self):
        snaps = [(at(hours=2), 30, 6), (at(), 10, 2), (at(hours=1), 25, 4)]
        self.assertEqual(scoring.velocity(snaps), ((36 - 12) / 2, None))

    def test_single_snapshot_is_insufficient(self):
        self.assertEqual(scoring.velocity([(at(), 10, 2)]), (None, "insufficient history"))

    def test_tiny_or_zero_time_gap_never_divides(self):
        self.assertEqual(scoring.velocity([(at(), 10, 2), (at(seconds=30), 99, 9)]), (None, "insufficient history"))
        self.assertEqual(scoring.velocity([(at(), 10, 2), (at(), 99, 9)]), (None, "insufficient history"))

    def test_missing_metrics_not_faked_as_zero(self):
        self.assertEqual(scoring.velocity([(at(), None, 2), (at(hours=1), 50, 3)]), (None, "missing metrics"))


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(os.path.join(tempfile.mkdtemp(), "t.db"))

    def add_post(self, code, first_seen, snaps=(), account=None):
        self.conn.execute("INSERT INTO posts (shortcode, source, account, first_seen) VALUES (?,?,?,?)",
                          (code, "location_feed", account or "acct_" + code, first_seen))
        self.conn.executemany("INSERT INTO snapshots VALUES (?,?,?,?,?)", [(code, *s, None) for s in snaps])
        self.conn.commit()

    def snaps(self, code):
        return self.conn.execute("SELECT checked_at, likes, comments FROM snapshots WHERE shortcode=? "
                                 "ORDER BY checked_at", (code,)).fetchall()


class RankedTest(Base):
    def test_ranked_orders_by_velocity_and_puts_unscored_last(self):
        self.add_post("SLOW", at(), [(at(), 0, 0), (at(hours=2), 10, 0)])
        self.add_post("FAST", at(), [(at(), 0, 0), (at(hours=1), 50, 10)])
        self.add_post("NEW", at(), [(at(), 5, 1)])
        self.conn.execute("INSERT INTO tags VALUES ('FAST','food','gujarati',0.9,'m','t')")
        rows = scoring.ranked(self.conn)
        self.assertEqual([r["shortcode"] for r in rows], ["FAST", "SLOW", "NEW"])
        self.assertEqual((rows[0]["velocity"], rows[0]["niche"], rows[0]["snapshots"]), (60.0, "food", 2))
        self.assertEqual((rows[2]["velocity"], rows[2]["reason"]), (None, "insufficient history"))


class PollTest(Base):
    """Apify-backed poll: append a snapshot per tracked post, store new posts, never overwrite."""
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(aa, "load_accounts", return_value=["h1", "h2", "h3", "h4"])
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def item(code, likes=10, comments=1):
        return {"shortCode": code, "ownerUsername": "h1", "inputUrl": "https://www.instagram.com/h1/",
                "caption": "c", "type": "Video", "productType": "clips", "timestamp": "2026-12-15T10:00:00.000Z",
                "likesCount": likes, "commentsCount": comments, "videoPlayCount": 50}

    def run_poll(self, items, **kw):
        return poll.poll(conn=self.conn, fetch=lambda http, handles, n: (items, 3), **kw)

    def test_appends_never_overwrites_and_skips_old_posts(self):
        now = datetime.now(timezone.utc)
        first = (now - timedelta(hours=1)).isoformat()
        self.add_post("A", first, [(first, 1, 0)])
        self.add_post("OLD", (now - timedelta(hours=poll.POLL_WINDOW_HOURS + 1)).isoformat(), [(first, 1, 0)])
        for likes in (10, 20):
            run = self.run_poll([self.item("A", likes), self.item("OLD", likes), self.item("A", 999)])
            self.assertEqual((run["command"], run["source"], run["status"], run["requests"],
                              run["posts_seen"], run["posts_new"], run["posts_added"]),
                             ("poll", "accounts_apify", "ok", 3, 2, 1, 0))
        a = self.snaps("A")
        self.assertEqual([r["likes"] for r in a], [1, 10, 20])  # original kept, two appended; in-run dupe ignored
        self.assertEqual(a[0]["checked_at"], first)
        self.assertEqual(len(self.snaps("OLD")), 1)  # outside the window: no new snapshot

    def test_new_posts_stored_with_first_snapshot(self):
        run = self.run_poll([self.item("NEW", 7)])
        self.assertEqual((run["posts_new"], run["posts_added"]), (0, 1))
        row = self.conn.execute("SELECT source, account, author FROM posts WHERE shortcode='NEW'").fetchone()
        self.assertEqual(tuple(row), ("accounts_apify", "h1", "h1"))
        self.assertEqual([r["likes"] for r in self.snaps("NEW")], [7])

    def test_hidden_likes_appended_as_null(self):
        first = datetime.now(timezone.utc).isoformat()
        self.add_post("A", first, [(first, 1, 0)])
        self.run_poll([self.item("A", likes=-1)])
        self.assertEqual([r["likes"] for r in self.snaps("A")], [1, None])

    def test_caps_passed_to_scrape(self):
        got = {}
        def fetch(http, handles, n):
            got.update(handles=handles, n=n)
            return [], 3
        poll.poll(max_accounts=2, posts_per_account=999, conn=self.conn, fetch=fetch)
        self.assertEqual((got["handles"], got["n"]), (["h1", "h2"], aa.HARD_MAX_POSTS_PER_ACCOUNT))

    def test_stoprun_recorded_and_snapshots_untouched(self):
        first = datetime.now(timezone.utc).isoformat()
        self.add_post("A", first, [(first, 1, 0)])
        def fetch(http, handles, n):
            raise aa.StopRun("Apify run r1 did not finish in time; aborted")
        run = poll.poll(conn=self.conn, fetch=fetch)
        self.assertEqual((run["command"], run["status"]), ("poll", "error"))
        self.assertIn("aborted", run["error"])
        self.assertEqual(len(self.snaps("A")), 1)


class PollCliTest(unittest.TestCase):
    def test_posts_per_account_flag_reaches_poll(self):
        import trend
        run = {"id": 1, "status": "ok", "requests": 3, "posts_seen": 0, "posts_new": 0, "error": None, "posts_added": 0}
        with mock.patch.object(trend.poll, "poll", return_value=run) as fake:
            self.assertEqual(trend.main(["poll", "--source", "accounts_apify", "--location", "vadodara",
                                         "--max-accounts", "13", "--posts-per-account", "4"]), 0)
        fake.assert_called_once_with("vadodara", max_accounts=13, posts_per_account=4)


if __name__ == "__main__":
    unittest.main()
