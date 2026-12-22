"""Accounts source: recent posts from a curated list of Instagram handles, via the Apify actor
apify/instagram-scraper (one actor run per collect, all handles batched in directUrls).

Flow: start run -> long-poll until finished -> fetch the run's dataset. Caps keep test runs cheap:
accounts per run, posts per account, maxItems on the run, and a run timeout. A run is paid for once it starts, so a
dropped connection retries that same run and its dataset; it never starts a second one.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests
import yaml
from dotenv import load_dotenv

from core import db
from sources.common import HASHTAG_RE, StopRun, insert_post

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = "accounts_apify"
ACTOR = "apify~instagram-scraper"
API = "https://api.apify.com/v2"
DEFAULT_MAX_ACCOUNTS, HARD_MAX_ACCOUNTS = 3, 30
DEFAULT_POSTS_PER_ACCOUNT, HARD_MAX_POSTS_PER_ACCOUNT = 5, 30
RUN_TIMEOUT_SECONDS = 300        # Apify kills the run after this; we stop waiting shortly after
WAIT_PER_POLL_SECONDS = 60       # Apify long-poll ceiling per status request
FINISHED = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
RETRY_WAITS = (5, 15, 30, 60, 120, 300)  # seconds between tries after a dropped connection
CLOCK_SKEW = timedelta(minutes=2)
PLACEHOLDER_PREFIX = "your_handle"


class ConnectionDropped(StopRun):
    """The network or Apify's server failed, not the request: worth trying again."""


def load_accounts(key):
    with open(os.path.join(ROOT, "config", "accounts.yaml")) as f:
        groups = yaml.safe_load(f) or {}
    handles = [str(h).strip().lstrip("@") for h in groups.get(key) or [] if str(h).strip()]
    if not handles:
        raise StopRun(f"no accounts for {key!r} in config/accounts.yaml; known: {', '.join(groups) or 'none'}")
    if any(h.startswith(PLACEHOLDER_PREFIX) for h in handles):
        raise StopRun("config/accounts.yaml still has placeholder handles; replace them with real ones")
    return handles


def load_token():
    load_dotenv(os.path.join(ROOT, ".env"))
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token or token.startswith("YOUR_"):
        raise StopRun("APIFY_TOKEN missing or placeholder in .env (Apify console -> Settings -> API & Integrations)")
    return token


def make_session(token):
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"  # header, never the URL, so the token can't leak into logs
    return s


def api(http, method, path, **kwargs):
    """One Apify API call. Returns the JSON body; StopRun on any failure (token never in message)."""
    try:
        r = http.request(method, API + path, timeout=WAIT_PER_POLL_SECONDS + 30, **kwargs)
    except requests.RequestException as e:
        raise ConnectionDropped(f"Apify network error: {type(e).__name__}") from None
    if r.status_code == 401:
        raise StopRun("Apify 401: APIFY_TOKEN is invalid")
    if r.status_code == 402:
        raise StopRun("Apify 402: not enough credit / plan limit reached")
    if r.status_code == 429:
        raise StopRun("Apify 429: rate limited; try again later")
    if r.status_code >= 500:
        raise ConnectionDropped(f"Apify HTTP {r.status_code}: {r.text[:200]}")
    if r.status_code >= 400:
        raise StopRun(f"Apify HTTP {r.status_code}: {r.text[:200]}")
    try:
        return r.json()
    except ValueError:
        raise StopRun(f"Apify HTTP {r.status_code} non-JSON response") from None


def retrying(call):
    for wait in RETRY_WAITS:
        try:
            return call()
        except ConnectionDropped as e:
            print(f"{e}; retrying in {wait}s", flush=True)
            time.sleep(wait)
    return call()


def start_run(http, params, actor_input):
    """Start the actor run. If the reply was lost the run may have started anyway, so look for it before starting again."""
    asked_at = datetime.now(timezone.utc) - CLOCK_SKEW
    asked = False

    def attempt():
        nonlocal asked
        if asked:
            # shortcut: takes any run of this actor started since we asked as ours; tag runs if something else uses it
            runs = api(http, "GET", f"/acts/{ACTOR}/runs", params={"desc": "true", "limit": 1})["data"]["items"]
            if runs and datetime.fromisoformat(runs[0]["startedAt"].replace("Z", "+00:00")) >= asked_at:
                return runs[0]
        asked = True
        return api(http, "POST", f"/acts/{ACTOR}/runs", params=params, json=actor_input)["data"]

    return retrying(attempt)


def fetch_items(http, handles, posts_per_account, clock=time.monotonic):
    """Run the actor over all handles and return (dataset items, requests made)."""
    actor_input = {"directUrls": [f"https://www.instagram.com/{h}/" for h in handles],
                   "resultsType": "posts", "resultsLimit": posts_per_account, "addParentData": False}
    params = {"timeout": RUN_TIMEOUT_SECONDS, "maxItems": len(handles) * posts_per_account}
    run = start_run(http, params, actor_input)
    requests_made = 1
    deadline = clock() + RUN_TIMEOUT_SECONDS + WAIT_PER_POLL_SECONDS
    while run["status"] not in FINISHED:
        if clock() > deadline:
            api(http, "POST", f"/actor-runs/{run['id']}/abort")  # stop paying for a stuck run
            raise StopRun(f"Apify run {run['id']} did not finish in time; aborted")
        run = retrying(lambda: api(http, "GET", f"/actor-runs/{run['id']}",
                                   params={"waitForFinish": WAIT_PER_POLL_SECONDS}))["data"]
        requests_made += 1
    if run["status"] != "SUCCEEDED":
        raise StopRun(f"Apify run {run['id']} ended {run['status']}")
    items = retrying(lambda: api(http, "GET", f"/datasets/{run['defaultDatasetId']}/items",
                                 params={"clean": "true", "format": "json"}))
    return items, requests_made + 1


def media_type(item):
    if item.get("productType") == "clips":
        return "reel"
    return {"Video": "video", "Image": "photo", "Sidecar": "carousel"}.get(item.get("type"), item.get("type"))


def iso_utc(stamp):
    if not stamp:
        return None
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()


def scraped_handle(item, handles):
    """Which requested handle's scrape returned this post: inputUrl's profile, else an owner/coauthor we asked for."""
    by_lower = {h.lower(): h for h in handles}
    path = urlparse(item.get("inputUrl") or "").path.strip("/").split("/")
    candidates = [path[0] if path else "", item.get("ownerUsername") or ""]
    candidates += [c.get("username") or "" for c in item.get("coauthorProducers") or []]
    return next((by_lower[c.lower()] for c in candidates if c.lower() in by_lower), None)


def to_rows(item, now, handles):
    caption = item.get("caption") or ""  # verbatim: no strip, no translation
    post = {
        "shortcode": item["shortCode"],
        "source": SOURCE,
        "account": scraped_handle(item, handles),
        "author": item.get("ownerUsername"),
        "caption": caption,
        # from the caption, '#' kept, so downstream sees one format
        "hashtags": json.dumps(HASHTAG_RE.findall(caption), ensure_ascii=False),
        "media_type": media_type(item),
        "posted_at": iso_utc(item.get("timestamp")),
        "location": str(item["locationId"]) if item.get("locationId") else None,
        "first_seen": now,
    }
    snap = {"shortcode": item["shortCode"], "checked_at": now, "likes": count(item.get("likesCount")),
            "comments": count(item.get("commentsCount")),
            "plays": count(item.get("videoPlayCount") or item.get("igPlayCount"))}
    return post, snap


def count(value):
    """Apify reports a hidden count (e.g. likes hidden by the owner) as -1: store unknown, not negative."""
    return value if value is None or value >= 0 else None


def scrape(location_key, max_accounts, posts_per_account, fetch=fetch_items):
    """One capped actor run over the first max_accounts handles. Returns (handles, unique post items, requests).
    Shared by collect and poll so both scrape exactly the same way."""
    handles = load_accounts(location_key)[:min(max_accounts, HARD_MAX_ACCOUNTS)]
    http = make_session(load_token()) if fetch is fetch_items else None
    items, requests_made = fetch(http, handles, min(posts_per_account, HARD_MAX_POSTS_PER_ACCOUNT))
    posts, seen = [], set()
    for item in items:
        code = item.get("shortCode")
        if item.get("error") or not code or code in seen:  # error items: private / missing profiles
            continue
        seen.add(code)
        posts.append(item)
    return handles, posts, requests_made


def collect(location_key, max_accounts=DEFAULT_MAX_ACCOUNTS, posts_per_account=DEFAULT_POSTS_PER_ACCOUNT,
            conn=None, fetch=fetch_items):
    """Pull recent posts for the accounts listed under location_key into posts/snapshots, recording the run.
    Returns the run row."""
    conn = conn or db.connect()
    run_id = conn.execute(
        "INSERT INTO runs (command, source, location, started_at) VALUES ('collect', ?, ?, ?)",
        (SOURCE, location_key, datetime.now(timezone.utc).isoformat())).lastrowid
    conn.commit()
    requests_made, new_total, seen, error = 0, 0, set(), None
    try:
        handles, items, requests_made = scrape(location_key, max_accounts, posts_per_account, fetch)
        now = datetime.now(timezone.utc).isoformat()
        for item in items:
            seen.add(item["shortCode"])
            new_total += insert_post(conn, *to_rows(item, now, handles))
        conn.commit()
    except StopRun as e:
        error = str(e)
    except Exception as e:  # record, then surface the traceback
        error = f"unexpected {type(e).__name__}: {e}"
        raise
    finally:
        conn.execute(
            "UPDATE runs SET finished_at=?, requests=?, posts_seen=?, posts_new=?, status=?, error=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), requests_made, len(seen), new_total,
             "error" if error else "ok", error, run_id))
        conn.commit()
    return dict(conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
