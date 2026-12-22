"""Offline self-check: python -m unittest test_accounts_apify"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import requests

from core import db
from sources import accounts_apify as aa

GU_CAPTION = "  વડોદરા માં નવું કાફે ☕ #vadodara #વડોદરા #foodie, \n"


def item(code, owner="acct", scraped="a1", **extra):
    return {"shortCode": code, "ownerUsername": owner, "inputUrl": f"https://www.instagram.com/{scraped}/",
            "caption": GU_CAPTION, "type": "Video",
            "productType": "clips", "timestamp": "2026-12-15T10:00:00.000Z", "likesCount": 7,
            "commentsCount": 2, "videoPlayCount": 90, "locationId": 213601591, **extra}


class FakeResp:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, str(body)

    def json(self):
        return self.body


class FakeHttp:
    """Replays Apify responses in order and records each call."""
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class AccountsApifyTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        patcher = mock.patch.object(aa, "load_accounts", return_value=["a1", "a2", "a3", "a4"])
        patcher.start()
        self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(aa.time, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_stores_rows_verbatim_dedupes_and_skips_error_items(self):
        items = [item("A"), item("B", type="Sidecar", productType="feed"), item("A"),
                 {"error": "not_found", "errorDescription": "private"}, item(None)]
        run = aa.collect("vadodara", conn=self.conn, fetch=lambda http, h, n: (items, 3))
        self.assertEqual((run["status"], run["requests"], run["posts_seen"], run["posts_new"]), ("ok", 3, 2, 2))
        a = self.conn.execute("SELECT * FROM posts WHERE shortcode='A'").fetchone()
        self.assertEqual(a["caption"], GU_CAPTION)
        self.assertEqual((a["source"], a["account"], a["author"], a["media_type"], a["location"]),
                         ("accounts_apify", "a1", "acct", "reel", "213601591"))
        self.assertEqual(a["posted_at"], "2026-12-15T10:00:00+00:00")
        self.assertEqual(a["hashtags"], '["#vadodara", "#વડોદરા", "#foodie"]')
        self.assertEqual(self.conn.execute("SELECT media_type FROM posts WHERE shortcode='B'").fetchone()[0], "carousel")
        snap = self.conn.execute("SELECT likes, comments, plays FROM snapshots WHERE shortcode='A'").fetchone()
        self.assertEqual(tuple(snap), (7, 2, 90))

    def test_scraped_handle_from_input_url_then_owner_then_coauthor(self):
        handles = ["OurVadodara", "a2"]
        self.assertEqual(aa.scraped_handle(item("X", owner="collab", scraped="ourvadodara"), handles), "OurVadodara")
        self.assertEqual(aa.scraped_handle(item("X", owner="a2", inputUrl=None), handles), "a2")
        self.assertEqual(aa.scraped_handle(item("X", owner="collab", inputUrl=None,
                                                coauthorProducers=[{"username": "a2"}]), handles), "a2")
        self.assertIsNone(aa.scraped_handle(item("X", owner="stranger", scraped="other"), handles))

    def test_hidden_like_count_stored_as_null(self):
        aa.collect("vadodara", conn=self.conn, fetch=lambda http, h, n: ([item("H", likesCount=-1)], 3))
        snap = self.conn.execute("SELECT likes, comments FROM snapshots WHERE shortcode='H'").fetchone()
        self.assertEqual(tuple(snap), (None, 2))

    def test_second_run_adds_no_duplicates(self):
        fetch = lambda http, h, n: ([item("A")], 3)
        aa.collect("vadodara", conn=self.conn, fetch=fetch)
        run = aa.collect("vadodara", conn=self.conn, fetch=fetch)
        self.assertEqual(run["posts_new"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)

    def test_caps_accounts_and_posts(self):
        got = {}
        def fetch(http, handles, n):
            got.update(handles=handles, n=n)
            return [], 3
        aa.collect("vadodara", max_accounts=2, posts_per_account=999, conn=self.conn, fetch=fetch)
        self.assertEqual((got["handles"], got["n"]), (["a1", "a2"], aa.HARD_MAX_POSTS_PER_ACCOUNT))

    def test_stoprun_recorded_as_error(self):
        def fetch(http, h, n):
            raise aa.StopRun("Apify 401: APIFY_TOKEN is invalid")
        run = aa.collect("vadodara", conn=self.conn, fetch=fetch)
        self.assertEqual(run["status"], "error")
        self.assertIn("401", run["error"])

    def test_fetch_items_start_poll_dataset(self):
        http = FakeHttp(FakeResp(201, {"data": {"id": "r1", "status": "RUNNING", "defaultDatasetId": "d1"}}),
                        FakeResp(200, {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1"}}),
                        FakeResp(200, [item("A")]))
        items, n = aa.fetch_items(http, ["a1", "a2"], 5)
        self.assertEqual((len(items), n), (1, 3))
        method, url, kw = http.calls[0]
        self.assertEqual((method, url), ("POST", aa.API + "/acts/apify~instagram-scraper/runs"))
        self.assertEqual(kw["json"]["directUrls"], ["https://www.instagram.com/a1/", "https://www.instagram.com/a2/"])
        self.assertEqual((kw["json"]["resultsType"], kw["json"]["resultsLimit"], kw["params"]["maxItems"]), ("posts", 5, 10))
        self.assertTrue(http.calls[2][1].endswith("/datasets/d1/items"))

    def test_fetch_items_failed_run_and_401(self):
        http = FakeHttp(FakeResp(201, {"data": {"id": "r1", "status": "FAILED", "defaultDatasetId": "d1"}}))
        with self.assertRaisesRegex(aa.StopRun, "ended FAILED"):
            aa.fetch_items(http, ["a1"], 5)
        with self.assertRaisesRegex(aa.StopRun, "401"):
            aa.fetch_items(FakeHttp(FakeResp(401, {})), ["a1"], 5)

    def starts(self, http):
        return sum(method == "POST" and url.endswith("/runs") for method, url, _ in http.calls)

    def test_dropped_connection_mid_run_saves_that_runs_posts_without_a_second_run(self):
        drop = requests.exceptions.ChunkedEncodingError()
        run = {"id": "r1", "defaultDatasetId": "d1"}
        http = FakeHttp(FakeResp(201, {"data": {**run, "status": "RUNNING"}}),
                        drop, drop, FakeResp(200, {"data": {**run, "status": "SUCCEEDED"}}),
                        requests.ConnectionError(), FakeResp(502, "bad gateway"), FakeResp(200, [item("A")]))
        saved = aa.collect("vadodara", conn=self.conn, fetch=lambda _, h, n: aa.fetch_items(http, h, n))
        self.assertEqual((saved["status"], saved["posts_new"]), ("ok", 1))
        self.assertEqual(self.starts(http), 1)
        self.assertTrue(all("/actor-runs/r1" in u or "/datasets/d1/" in u for _, u, _ in http.calls[1:]))

    def test_retries_back_off_then_give_up(self):
        http = FakeHttp(FakeResp(201, {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1"}}),
                        *[requests.ConnectionError()] * (len(aa.RETRY_WAITS) + 1))
        with self.assertRaisesRegex(aa.StopRun, "network error"):
            aa.fetch_items(http, ["a1"], 5)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], list(aa.RETRY_WAITS))
        self.assertEqual(self.starts(http), 1)

    def test_dropped_start_adopts_the_run_if_apify_started_it(self):
        started = {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1",
                   "startedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        http = FakeHttp(requests.ConnectionError(), FakeResp(200, {"data": {"items": [started]}}), FakeResp(200, [item("A")]))
        self.assertEqual(len(aa.fetch_items(http, ["a1"], 5)[0]), 1)
        self.assertEqual(self.starts(http), 1)

    def test_dropped_start_starts_again_only_if_no_run_began(self):
        yesterday = {"id": "r0", "startedAt": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()}
        http = FakeHttp(requests.ConnectionError(), requests.ConnectionError(), FakeResp(200, {"data": {"items": [yesterday]}}),
                        FakeResp(201, {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1"}}),
                        FakeResp(200, [item("A")]))
        self.assertEqual(len(aa.fetch_items(http, ["a1"], 5)[0]), 1)
        self.assertEqual(self.starts(http), 2)

    def test_stuck_run_is_aborted(self):
        running = {"data": {"id": "r1", "status": "RUNNING", "defaultDatasetId": "d1"}}
        http = FakeHttp(FakeResp(201, running), FakeResp(200, {}))
        ticks = iter([0, 10 ** 6])
        with self.assertRaisesRegex(aa.StopRun, "aborted"):
            aa.fetch_items(http, ["a1"], 5, clock=lambda: next(ticks))
        self.assertTrue(http.calls[1][1].endswith("/actor-runs/r1/abort"))


class LoadAccountsTest(unittest.TestCase):
    def load_from(self, text, key="vadodara"):
        root = tempfile.mkdtemp()
        os.mkdir(os.path.join(root, "config"))
        with open(os.path.join(root, "config", "accounts.yaml"), "w") as f:
            f.write(text)
        with mock.patch.object(aa, "ROOT", root):
            return aa.load_accounts(key)

    def test_placeholders_refused(self):
        with self.assertRaisesRegex(aa.StopRun, "placeholder"):
            self.load_from("vadodara:\n  - real_one\n  - your_handle_2\n")

    def test_strips_at_and_unknown_key_refused(self):
        self.assertEqual(self.load_from("vadodara:\n  - '@ourvadodara'\n"), ["ourvadodara"])
        with self.assertRaisesRegex(aa.StopRun, "no accounts"):
            self.load_from("vadodara:\n  - a\n", key="surat")


if __name__ == "__main__":
    unittest.main()
