"""Offline self-check of the database schema: python -m unittest test_collect"""
import os
import sqlite3
import tempfile
import unittest

from core import db

class CollectTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "t.db")
        self.conn = db.connect(self.path)

    def test_schema_idempotent(self):
        db.connect(self.path)  # second create must not fail

    def test_old_db_gains_author_column(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE posts (shortcode TEXT PRIMARY KEY, source TEXT NOT NULL, account TEXT, caption TEXT, "
                    "hashtags TEXT, media_type TEXT, posted_at TEXT, location TEXT, first_seen TEXT NOT NULL)")
        old.execute("INSERT INTO posts (shortcode, source, first_seen) VALUES ('K', 'location_feed', 't')")
        old.commit(); old.close()
        conn = db.connect(path)
        self.assertIn("author", [r["name"] for r in conn.execute("PRAGMA table_info(posts)")])
        self.assertEqual(conn.execute("SELECT shortcode FROM posts").fetchone()[0], "K")  # data kept


if __name__ == "__main__":
    unittest.main()
