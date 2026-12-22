"""Trend pipeline CLI: collect, tag, poll, score, report."""
import argparse
import sys

from core import poll, report, scoring, tagger
from sources import accounts_apify


def main(argv=None):
    p = argparse.ArgumentParser(prog="trend.py")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="pull new posts from a location's curated accounts")
    c.add_argument("--source", required=True, choices=[accounts_apify.SOURCE])
    c.add_argument("--location", required=True, help="key in config/accounts.yaml")
    c.add_argument("--max-accounts", type=int, default=accounts_apify.DEFAULT_MAX_ACCOUNTS,
                   help=f"accounts_apify: accounts this run; hard cap {accounts_apify.HARD_MAX_ACCOUNTS}")
    c.add_argument("--posts-per-account", type=int, default=accounts_apify.DEFAULT_POSTS_PER_ACCOUNT,
                   help=f"accounts_apify: recent posts per account; hard cap {accounts_apify.HARD_MAX_POSTS_PER_ACCOUNT}")
    t = sub.add_parser("tag", help="tag every untagged post with niche + language (local rules, no API)")
    t.add_argument("--limit", type=int, help="tag at most N posts (test batch)")
    pl = sub.add_parser("poll", help="re-scrape the curated accounts; append a snapshot per tracked post")
    pl.add_argument("--source", required=True, choices=[poll.SOURCE])
    pl.add_argument("--location", default="vadodara", help="key in config/accounts.yaml")
    pl.add_argument("--max-accounts", type=int, default=accounts_apify.DEFAULT_MAX_ACCOUNTS,
                    help=f"accounts this run; hard cap {accounts_apify.HARD_MAX_ACCOUNTS}")
    pl.add_argument("--posts-per-account", type=int, default=accounts_apify.DEFAULT_POSTS_PER_ACCOUNT,
                    help=f"recent posts per account; hard cap {accounts_apify.HARD_MAX_POSTS_PER_ACCOUNT}")
    sc = sub.add_parser("score", help="rank posts by engagement velocity (likes+comments per hour)")
    sc.add_argument("--top", type=int, default=20)
    rp = sub.add_parser("report", help=f"write report.json (last {report.WINDOW_DAYS} days)")
    rp.add_argument("--top", type=int, default=report.DEFAULT_TOP)
    rp.add_argument("--out", default=report.DEFAULT_OUT)
    args = p.parse_args(argv)

    if args.command == "report":
        if args.top < 1:
            p.error("--top must be >= 1")
        data = report.build(top=args.top)
        path = report.write(data, args.out)
        m = data["meta"]
        print(f"wrote {path}: {m['posts_total']} posts, {m['posts_scored']} scored, "
              f"{m['posts_unscored']} unscored {m['unscored_reasons']}, top {len(data['top_posts'])}")
        return 0

    if args.command == "poll":
        if min(args.max_accounts, args.posts_per_account) < 1:
            p.error("--max-accounts and --posts-per-account must be >= 1")
        run = poll.poll(args.location, max_accounts=args.max_accounts, posts_per_account=args.posts_per_account)
        print(f"new posts stored: {run['posts_added']}")
        return print_run(run, "snapshots appended")

    if args.command == "score":
        if args.top < 1:
            p.error("--top must be >= 1")
        return print_scores(scoring.ranked(), args.top)

    if args.command == "tag":
        if args.limit is not None and args.limit < 1:
            p.error("--limit must be >= 1")
        print(f"tagged {tagger.tag(limit=args.limit)} post(s)")
        return 0

    if min(args.max_accounts, args.posts_per_account) < 1:
        p.error("--max-accounts and --posts-per-account must be >= 1")
    run = accounts_apify.collect(args.location, max_accounts=args.max_accounts, posts_per_account=args.posts_per_account)
    return print_run(run, "new")


def print_run(run, new_label):
    print(f"run {run['id']}: status={run['status']} requests={run['requests']} "
          f"seen={run['posts_seen']} {new_label}={run['posts_new']}")
    if run["error"]:
        print(f"STOPPED: {run['error']}", file=sys.stderr)
        return 1
    return 0


def print_scores(rows, top):
    scored = [r for r in rows if r["velocity"] is not None]
    print(f"{len(scored)} post(s) scored, {len(rows) - len(scored)} without velocity yet")
    print(f"{'shortcode':<14} {'account':<24} {'vel/hr':>9} {'snaps':>5}  niche")
    for r in scored[:top]:
        print(f"{r['shortcode']:<14} {(r['account'] or '-')[:24]:<24} {r['velocity']:>9.1f} "
              f"{r['snapshots']:>5}  {r['niche'] or '(untagged)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
