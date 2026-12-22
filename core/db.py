"""SQLite schema for the trend pipeline (TREND_OPTIONS.md, "Shared pieces")."""
import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "trend.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    shortcode   TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    account     TEXT,
    caption     TEXT,            -- verbatim, original script; never translated
    hashtags    TEXT,            -- JSON list, extracted from caption
    media_type  TEXT,            -- reel | video | photo | carousel
    posted_at   TEXT,            -- ISO-8601 UTC
    location    TEXT,            -- location id the post is tagged at
    first_seen  TEXT NOT NULL,   -- ISO-8601 UTC
    author      TEXT             -- post owner per Instagram; differs from account on collabs/reposts
);
CREATE TABLE IF NOT EXISTS snapshots (
    shortcode   TEXT NOT NULL REFERENCES posts(shortcode),
    checked_at  TEXT NOT NULL,
    likes       INTEGER,
    comments    INTEGER,
    plays       INTEGER,
    PRIMARY KEY (shortcode, checked_at)
);
CREATE TABLE IF NOT EXISTS tags (
    shortcode   TEXT PRIMARY KEY REFERENCES posts(shortcode),
    niche       TEXT NOT NULL,   -- closed list in core/tagger.py
    language    TEXT NOT NULL,   -- gujarati | hindi | english | mixed | other
    confidence  REAL NOT NULL,   -- 0-1; 0 = unparseable model output / empty caption
    model       TEXT NOT NULL,
    tagged_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    command     TEXT NOT NULL,   -- collect | poll | ...
    source      TEXT NOT NULL,
    location    TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    requests    INTEGER NOT NULL DEFAULT 0,
    posts_seen  INTEGER NOT NULL DEFAULT 0,
    posts_new   INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'running',  -- running | ok | error
    error       TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_posted_at ON posts(posted_at);
"""


def connect(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    if "author" not in {r["name"] for r in conn.execute("PRAGMA table_info(posts)")}:  # dbs made before author existed
        conn.execute("ALTER TABLE posts ADD COLUMN author TEXT")
        conn.commit()
    return conn
