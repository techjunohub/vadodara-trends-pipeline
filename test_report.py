"""Offline self-check: python -m unittest test_report"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from core import db, report

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
ACCOUNTS = {"acct_" + c for c in ("FAST", "SLOW", "ONE", "HIDDEN", "OLD")} | {"ourvadodara"}
GU = "  અલકાપુરીમાં નવું કાફે ☕ #vadodara\n"
TOP_KEYS = {"schema_version", "source", "location", "generated_at", "last_saved_at", "period", "coverage", "categories",
            "languages", "formats", "rising", "top_posts", "posts", "meta", "summary", "history", "niche_period"}
POST_KEYS = {"rank", "shortcode", "url", "account", "caption", "media_type", "niche", "language",
             "velocity_per_hr", "engagement", "likes", "comments", "snapshot_count", "posted_at"}


def at(**d):
    return (NOW - timedelta(**d)).isoformat()


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.conn = db.connect(os.path.join(self.dir, "t.db"))
        # code, caption, media_type, first_seen, snapshots [(checked_at, likes, comments)], tag (niche, lang)
        posts = [
            ("FAST", GU, "reel", at(hours=5), [(at(hours=5), 0, 0), (at(hours=3), 100, 20)], ("food", "gujarati")),
            ("SLOW", "gym", "reel", at(hours=5), [(at(hours=5), 0, 0), (at(hours=1), 8, 0)], ("fitness_health", "english")),
            ("ONE", "new", "photo", at(hours=1), [(at(hours=1), 5, 1)], ("food", "gujarati")),
            ("HIDDEN", "x", "carousel", at(hours=5), [(at(hours=5), None, 1), (at(hours=1), None, 4)], None),
            ("OLD", "old", "reel", at(days=10), [(at(days=10), 0, 0), (at(days=9), 999, 0)], ("food", "hindi")),
        ]
        for code, cap, mt, seen, snaps, tag in posts:
            self.conn.execute("INSERT INTO posts (shortcode, source, account, caption, media_type, posted_at, "
                              "first_seen) VALUES (?,?,?,?,?,?,?)",
                              (code, "location_feed", "acct_" + code, cap, mt, seen, seen))
            self.conn.executemany("INSERT INTO snapshots VALUES (?,?,?,?,NULL)", [(code, *s) for s in snaps])
            if tag:
                self.conn.execute("INSERT INTO tags VALUES (?,?,?,0.9,'m','t')", (code, *tag))
        self.conn.execute("INSERT INTO runs (command, source, started_at, finished_at, requests, status) "
                          "VALUES ('collect','location_feed',?,?,3,'ok')", (at(hours=5), at(hours=5)))
        self.conn.execute("INSERT INTO runs (command, source, started_at, finished_at, requests, status, error) "
                          "VALUES ('poll','location_feed',?,?,2,'error','HTTP 302 redirect')", (at(hours=1), at(hours=1)))
        self.conn.commit()
        self.r = report.build(self.conn, top=10, now=NOW, accounts=ACCOUNTS)

    def test_schema_keys_and_top_post_shape(self):
        self.assertEqual(set(self.r), TOP_KEYS)
        self.assertEqual((self.r["schema_version"], self.r["source"], self.r["location"]), (1, "location_feed", "Vadodara"))
        self.assertEqual(set(self.r["top_posts"][0]), POST_KEYS)
        first = self.r["top_posts"][0]
        self.assertEqual((first["rank"], first["shortcode"], first["velocity_per_hr"], first["engagement"]),
                         (1, "FAST", 60.0, 120))
        self.assertEqual(first["caption"], GU)  # verbatim
        self.assertEqual(first["url"], "https://www.instagram.com/p/FAST/")
        self.assertEqual((self.r["rising"], self.r["summary"]), ([], None))  # not built: not invented

    def test_posts_from_every_source_included(self):
        self.conn.execute("INSERT INTO posts (shortcode, source, account, media_type, first_seen) "
                          "VALUES ('APIFY', 'accounts_apify', 'ourvadodara', 'reel', ?)", (at(hours=2),))
        r = report.build(self.conn, top=10, now=NOW, accounts=ACCOUNTS)
        self.assertEqual(r["source"], "accounts_apify, location_feed")
        self.assertEqual(r["meta"]["posts_total"], self.r["meta"]["posts_total"] + 1)

    def test_posts_from_unlisted_accounts_excluded(self):
        self.conn.execute("INSERT INTO posts (shortcode, source, account, media_type, first_seen) "
                          "VALUES ('DROPPED', 'accounts_apify', 'dropped_handle', 'reel', ?)", (at(hours=2),))
        r = report.build(self.conn, top=10, now=NOW, accounts=ACCOUNTS)
        self.assertEqual(r["meta"]["posts_total"], self.r["meta"]["posts_total"])
        only_fast = report.build(self.conn, top=10, now=NOW, accounts=["acct_FAST"])
        self.assertEqual([p["shortcode"] for p in only_fast["top_posts"]], ["FAST"])

    def test_last_saved_at_ignores_failed_polls_and_rebuilds(self):
        # setUp's newest reading is an hour old; its newest run is a failed poll
        self.assertEqual(self.r["last_saved_at"], at(hours=1))
        later = report.build(self.conn, now=NOW + timedelta(days=2), accounts=ACCOUNTS)
        self.assertEqual(later["last_saved_at"], at(hours=1))

    def test_unscored_excluded_from_top_but_counted_in_meta(self):
        self.assertEqual([p["shortcode"] for p in self.r["top_posts"]], ["FAST", "SLOW"])  # OLD is outside window
        m = self.r["meta"]
        self.assertEqual((m["posts_total"], m["posts_scored"], m["posts_unscored"], m["posts_untagged"]), (4, 2, 2, 1))
        self.assertEqual(m["unscored_reasons"], {"insufficient history": 1, "missing metrics": 1})

    def test_breakdowns_and_run_summary(self):
        self.assertEqual(self.r["categories"], [
            {"name": "food", "posts": 2, "engagement": 126, "change_pct": None,
             "engagement_avg": 63.0, "engagement_posts": 2},
            {"name": "fitness_health", "posts": 1, "engagement": 8, "change_pct": None,
             "engagement_avg": 8.0, "engagement_posts": 1},
            {"name": "untagged", "posts": 1, "engagement": 0, "change_pct": None,
             "engagement_avg": None, "engagement_posts": 0}])
        self.assertEqual([(b["name"], b["posts"]) for b in self.r["languages"]],
                         [("gujarati", 2), ("english", 1), ("untagged", 1)])
        self.assertEqual([(b["name"], b["posts"]) for b in self.r["formats"]],
                         [("reel", 2), ("carousel", 1), ("photo", 1)])
        runs = self.r["meta"]["runs"]
        self.assertEqual((runs["collect"]["ok"], runs["poll"]["error"]), (1, 1))
        self.assertEqual(self.r["coverage"]["requests"], 5)
        self.assertEqual(self.r["coverage"]["gaps"][0]["error"], "HTTP 302 redirect")

    def test_history_counts_by_ist_day_from_when_every_account_was_collected(self):
        def add(code, posted, tags, likes, acct="acct_FAST"):
            self.conn.execute("INSERT INTO posts (shortcode, source, account, hashtags, posted_at, first_seen) "
                              "VALUES (?,'accounts_apify',?,?,?,?)", (code, acct, json.dumps(tags), posted, at(hours=1)))
            self.conn.execute("INSERT INTO snapshots VALUES (?,?,?,1,NULL)", (code, at(hours=1), likes))
            self.conn.execute("INSERT INTO tags VALUES (?,'travel','english',0.9,'m','t')", (code,))
        add("A", "2026-12-13T20:00:00+00:00", ["#Baroda", "#baroda"], 10)   # 01:30 IST on the 14th; one post, one count
        add("B", "2026-12-14T06:00:00+00:00", ["#baroda"], None, "acct_SLOW")  # hidden likes: counted, not zeroed
        add("EARLY", "2026-12-13T10:00:00+00:00", ["#baroda"], 99)          # before every account was collected
        h = report.build(self.conn, now=NOW, accounts=ACCOUNTS)["history"]
        self.assertEqual((h["from"], h["to"]), ("2026-12-14", "2026-12-14"))
        self.assertEqual(h["hashtags"], [{"tag": "#baroda", "posts": 2, "accounts": 2, "by_day": {"2026-12-14": 2}}])
        self.assertIn({"date": "2026-12-14", "niche": "travel", "posts": 2, "engagement": 11}, h["niche_days"])
        top = next(n for n in h["niche_top_posts"] if n["niche"] == "travel")["posts"]
        self.assertEqual([(p["url"], p["engagement"]) for p in top], [("https://www.instagram.com/p/A/", 11)])

    def test_posts_lists_every_window_post_by_velocity_then_engagement(self):
        rows = self.r["posts"]
        self.assertEqual([r["url"].split("/")[-2] for r in rows], ["FAST", "SLOW", "ONE", "HIDDEN"])  # OLD is out of window
        self.assertEqual([r["velocity_per_hr"] for r in rows][2:], [None, None])  # never zero
        self.assertEqual([r["niche"] for r in rows], ["food", "fitness_health", "food", "untagged"])  # as in categories
        self.assertEqual([r["language"] for r in rows], ["gujarati", "english", "gujarati", "untagged"])  # as in languages
        self.assertEqual(rows[1]["hashtags"], [])  # none stored
        self.conn.execute("UPDATE posts SET hashtags=? WHERE shortcode='FAST'", ('["#Vadodara", "#vadodara", "#food"]',))
        fast = report.build(self.conn, top=10, now=NOW, accounts=ACCOUNTS)["posts"][0]
        self.assertEqual(fast["hashtags"], ["#food", "#vadodara"])  # lowercased and unique, as in history.hashtags
        self.assertEqual({c["name"]: c["posts"] for c in self.r["categories"]},
                         dict(__import__("collections").Counter(r["niche"] for r in rows)))
        self.assertEqual((rows[0]["likes"], rows[0]["comments"], rows[0]["engagement"], rows[0]["caption"]), (100, 20, 120, GU))
        self.assertEqual(rows[3]["engagement"], None)
        long = "a" * 1000
        self.assertEqual(len(report.short(long)), report.CAPTION_MAX)
        self.assertTrue(report.short(long).endswith("…"))

    def test_window_is_three_days_and_older_posts_stay_in_the_database(self):
        self.conn.execute("INSERT INTO posts (shortcode, source, account, first_seen) VALUES ('FOUR', 'location_feed', 'acct_FAST', ?)",
                          (at(days=4),))
        self.conn.executemany("INSERT INTO snapshots VALUES ('FOUR',?,?,?,NULL)", [(at(days=4), 0, 0), (at(days=3, hours=12), 50, 5)])
        self.conn.commit()
        r = report.build(self.conn, top=10, now=NOW, accounts=ACCOUNTS)
        self.assertEqual((r["period"]["days"], r["period"]["from"]), (3, at(days=3)))
        self.assertNotIn("FOUR", [p["url"].split("/")[-2] for p in r["posts"]])  # outside the window: not listed or counted
        self.assertEqual(r["meta"]["posts_total"], 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM snapshots WHERE shortcode IN ('FOUR', 'OLD')").fetchone()[0], 4)  # nothing deleted

    def test_niche_period_covers_thirty_days_by_date_posted(self):
        def add(code, posted, seen, acct="acct_FAST"):
            self.conn.execute("INSERT INTO posts (shortcode, source, account, posted_at, first_seen) VALUES (?,'x',?,?,?)", (code, acct, posted, seen))
            self.conn.execute("INSERT INTO tags VALUES (?,'food','english',0.9,'m','t')", (code,))
        add("BACKFILL", at(days=29), at(hours=1))
        add("ANCIENT", at(days=31), at(hours=1))   # first seen today, but posted before the period
        add("UNLISTED", at(days=2), at(days=2), "dropped_handle")
        n = report.build(self.conn, top=10, now=NOW, accounts=ACCOUNTS)["niche_period"]
        self.assertEqual((n["days"], n["from"], n["to"]), (30, at(days=30), NOW.isoformat()))
        codes = {p["url"].split("/")[-2] for p in n["posts"]}
        self.assertEqual(codes, {"FAST", "SLOW", "ONE", "HIDDEN", "OLD", "BACKFILL"})
        food = next(c for c in n["categories"] if c["name"] == "food")
        self.assertEqual((food["posts"], food["engagement_posts"], food["engagement_avg"]), (4, 3, 375.0))  # BACKFILL has no counts
        self.assertEqual(food["posts"], sum(p["niche"] == "food" for p in n["posts"]))

    def test_top_limit_and_written_file_round_trips(self):
        self.assertEqual(len(report.build(self.conn, top=1, now=NOW, accounts=ACCOUNTS)["top_posts"]), 1)
        path = report.write(self.r, os.path.join(self.dir, "out", "report.json"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), self.r)


if __name__ == "__main__":
    unittest.main()
