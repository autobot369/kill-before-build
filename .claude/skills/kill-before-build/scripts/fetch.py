"""Fetch recent evidence for one candidate and save it to disk (stdlib only).

  python fetch.py search <source> <slug> --query "..."      hn, reddit, upwork, etsy, fiverr
  python fetch.py search <g2|capterra> <slug> --query URL   product / reviews page URL
  python fetch.py show <slug> <record-id>                   full text of one record
  python fetch.py renormalize <slug>                        rebuild records from saved raw data (free)
  python fetch.py unlabeled <slug>                          records still needing a topic label
  python fetch.py label <slug> --on id,id --off id,id       save topic labels
  reddit only: --kind symptom|feature (required); --community NAME (repeatable) for subreddits.
  An idea logged as REJECT, SHORTLIST or ARCHIVED needs --rerun "reason" before it can be searched again.
  A discover-... slug takes --budget USD (total for that slug) in place of the per-source query limit.

All sources except hn cost money and need APIFY_TOKEN, taken from the environment
or from a .env file in the folder you run this from.
Raw results go to research/raw/<slug>/ so quotes can be checked by evaluate.py.
G2 and Capterra support is untested.
"""
import argparse
import html
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from settings import CONFIG

WINDOW_DAYS = CONFIG["pain"]["window_days"]
LIMIT = 25
MAX_QUERIES_PER_SOURCE = CONFIG["fetch"]["max_queries_per_source"]  # per candidate per 7 days
# Hard charge cap per run, sized to 25 results at each actor's listed price.
RUN_CAP_USD = CONFIG["fetch"]["run_cap_usd"]
WEEKLY_USD = CONFIG["fetch"]["weekly_usd"]

# Input fields and prices were read from each actor's public listing on 2026-12-05; they can change.
ACTORS = {
    "reddit": ("apify~reddit-scraper", lambda q, since: {
        "scrapeMode": "posts", "searchQueries": [q], "searchSort": "relevance",
        "searchTimeFilter": "year", "maxSearchResultsPerQuery": LIMIT}),
    "g2": ("automation-lab~g2-scraper", lambda q, since: {
        "mode": "product_reviews", "productUrls": [q], "maxReviews": LIMIT,
        "sortReviews": "newest", "publishedAfter": since}),
    "capterra": ("memo23~capterra-scraper", lambda q, since: {
        "startUrls": [{"url": q}], "maxItems": LIMIT, "maxReviewsPerProduct": LIMIT,
        "reviewsSort": "MOST_RECENT", "reviewsPostedAfter": since}),
    "upwork": ("blackfalcondata~upwork-scraper", lambda q, since: {
        "query": q, "sort": "recency", "fromDate": since, "maxResults": LIMIT}),
    "etsy": ("epicscrapers~etsy-scraper", lambda q, since: {
        "queries": [q], "maxResultsPerQuery": LIMIT, "includeDetails": True,
        "digitalOnly": True}),
    "fiverr": ("memo23~fiverr-scraper", lambda q, since: {
        "searchQueries": [q], "maxItems": LIMIT, "maxItemsPerSearch": LIMIT,
        "sortBy": "best_selling", "compact": True}),
}
ENV_FILE = Path(".env")
UNDATED = {"etsy", "fiverr"}  # listings are offers, not dated complaints
EXTRA_KEYS = ("price", "salePrice", "currency", "boughtLast24h", "inCartCount",
              "favorites", "listingReviewCount", "isBestseller", "jobType",
              "hourlyBudgetMin", "hourlyBudgetMax", "budget", "starRating", "overallRating",
              "priceFrom", "reviewsCount", "rating", "sellerLevel")


def first(item, *keys):
    for k in keys:
        if item.get(k) not in (None, ""):
            return item[k]
    return None


def clean(text):
    return html.unescape(re.sub(r"<[^>]+>", " ", str(text or ""))).strip()


def has_phrases(hit, phrases):
    text = " ".join(clean(hit.get(k)) for k in ("title", "comment_text", "story_text"))
    text = " ".join(text.lower().split())
    return all(" ".join(p.lower().split()) in text for p in phrases)


def load_token(env_file=ENV_FILE):
    """A real environment variable wins over the .env file."""
    if os.environ.get("APIFY_TOKEN"):
        return os.environ["APIFY_TOKEN"]
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return None
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == "APIFY_TOKEN":
            return value.strip().strip("\"'") or None
    return None


def to_date(value):
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def normalize(source, item):
    """Map one raw item to a common record, or None if it is unusable."""
    if source == "hn":
        oid = item.get("objectID")
        item = {"id": oid, "authorName": item.get("author"), "createdAt": item.get("created_at"),
                "url": f"https://news.ycombinator.com/item?id={oid}",
                "title": item.get("title"),  # never the parent story's headline: not their words
                "body": item.get("comment_text") or item.get("story_text")}
    reviewer = item.get("reviewer") if isinstance(item.get("reviewer"), dict) else {}
    author = first(item, "authorName", "author", "reviewerName", "sellerName") or reviewer.get("name")
    url = first(item, "url", "reviewUrl", "jobUrl", "gigUrl", "link")
    parts = [first(item, "body", "text", "reviewText", "description"), item.get("pros"), item.get("cons")]
    body = "\n".join(dict.fromkeys(clean(p) for p in parts if p))
    title = clean(item.get("title"))
    rid = first(item, "id", "reviewId", "jobId", "listingId", "gigId", "objectID")
    published = to_date(first(item, "createdAt", "publishedAt", "publishTime", "submittedAt"))
    if not (rid and str(url or "").startswith("http") and (title or body)):
        return None
    if source not in UNDATED and not published:
        return None
    return {
        "id": f"{source}:{rid}", "source": source, "author": author, "published_at": published,
        "url": url, "title": title, "text": body,
        "extra": {k: item[k] for k in EXTRA_KEYS if item.get(k) is not None},
    }


def to_records(source, raw, since):
    records, old = [], 0
    for item in raw[:LIMIT]:
        record = normalize(source, item)
        if not record:
            continue
        # A listing still on sale is current evidence however long ago it was created.
        if source not in UNDATED and record["published_at"] < since.isoformat():
            old += 1
            continue
        records.append(record)
    return records, old


def status_of(records, old, raw):
    if records or old:
        return "ok"          # the source works, even if everything it had was too old
    return "unparsed" if raw else "empty"  # empty may also be a silent block


def renormalize(args):
    for f in sorted((args.root / "raw" / args.slug).glob("*.json")):
        run = json.loads(f.read_text(encoding="utf-8"))
        if run["status"] == "error":
            continue
        since = datetime.fromisoformat(run["fetched_at"]).date() - timedelta(days=WINDOW_DAYS)
        run["records"], old = to_records(run["source"], run["raw"], since)
        run["status"] = status_of(run["records"], old, run["raw"])
        f.write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{run['source']}: {len(run['records'])} records, {old} too old")


def logged_status(root):
    """Latest verdict per slug from research/idea-log.md."""
    try:
        lines = (root / "idea-log.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    rows = ([c.strip() for c in line.split("|")[1:-1]] for line in lines)
    return {c[1]: c[3] for c in rows if len(c) == 6 and c[1] != "Slug" and not c[1].startswith("-")}


def load_runs(root, slug):
    runs = []
    for f in sorted((root / "raw" / slug).glob("*.json")):
        runs.append(json.loads(f.read_text(encoding="utf-8")))
    return runs


def weekly_spend(root, now):
    total = 0.0
    for f in (root / "raw").glob("*/*.json"):
        run = json.loads(f.read_text(encoding="utf-8"))
        if now - datetime.fromisoformat(run["fetched_at"]) < timedelta(days=7):
            total += run.get("max_cost_usd", 0)
    return total


def http_json(url, payload=None, token=None):
    headers = {"User-Agent": "kill-before-build", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode() if payload is not None else None
    with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=300) as r:
        return json.load(r)


def load_labels(root, slug):
    try:
        return json.loads((root / "labels" / f"{slug}.json").read_text(encoding="utf-8"))
    except OSError:
        return {}


def pain_records(root, slug):
    return {
        r["id"]: r for run in load_runs(root, slug) if run["source"] not in ("upwork", "etsy", "fiverr")
        for r in run["records"]
    }


def unlabeled(args):
    labels = load_labels(args.root, args.slug)
    todo = [r for i, r in pain_records(args.root, args.slug).items() if i not in labels]
    print(f"{len(todo)} unlabeled")
    for r in todo[:LIMIT]:
        print(f"- {r['id']} | {' '.join(f'{r['title']} || {r['text']}'.split())[:400]}")


def label(args):
    known = pain_records(args.root, args.slug)
    labels = load_labels(args.root, args.slug)
    for value, ids in ((True, args.on), (False, args.off)):
        for i in filter(None, (x.strip() for x in ids.split(","))):
            if i not in known:
                sys.exit(f"No such record: {i}")
            labels[i] = value
    folder = args.root / "labels"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{args.slug}.json").write_text(json.dumps(labels, indent=1), encoding="utf-8")
    print(f"{sum(labels.values())} on topic, {len(labels) - sum(labels.values())} off topic")


def search(args):
    now = datetime.now(timezone.utc)
    since = now.date() - timedelta(days=WINDOW_DAYS)
    query = args.query.strip()
    seen = logged_status(args.root)
    if seen.get(args.slug) in ("REJECT", "SHORTLIST", "ARCHIVED") and not args.rerun:
        sys.exit(f"{args.slug} was already evaluated: {seen[args.slug]} (see idea-log.md). "
                 'Report that result, or pass --rerun "reason" if the user wants it redone.')
    if args.source == "reddit" and not args.kind:
        sys.exit("reddit needs --kind symptom (the friction in a sufferer's words) or --kind feature")
    if args.slug not in seen and seen and not load_runs(args.root, args.slug):
        print("New slug. Check it is not one of these under another name:", ", ".join(sorted(seen)))
    recent = {
        r["query"].lower() for r in load_runs(args.root, args.slug)
        if r["source"] == args.source and r["status"] != "error"
        and now - datetime.fromisoformat(r["fetched_at"]) < timedelta(days=7)
    }
    discovery = args.slug.startswith("discover-")
    if args.budget is not None and not discovery:
        sys.exit("--budget only applies to discover- slugs")
    if discovery and args.source != "hn":
        if args.budget is None:
            sys.exit("a discover- slug needs --budget USD for paid sources")
        spent = sum(r.get("max_cost_usd", 0) for r in load_runs(args.root, args.slug))
        if spent + RUN_CAP_USD[args.source] > args.budget + 1e-9:
            sys.exit(f"Discovery budget: ${spent:.2f} of ${args.budget:.2f} used; "
                     f"{args.source} needs ${RUN_CAP_USD[args.source]:.2f}")
    if not discovery and query.lower() not in recent and len(recent) >= MAX_QUERIES_PER_SOURCE:
        sys.exit(f"Cap reached: {MAX_QUERIES_PER_SOURCE} queries for {args.source} on {args.slug} this week")

    if args.community and args.source != "reddit":
        sys.exit("--community only applies to reddit")
    cost, raw, error = 0.0, [], None
    try:
        if args.source == "hn":
            # Algolia's own quoted-phrase mode returned nothing here, so match phrases locally.
            phrases = re.findall(r'"([^"]+)"', query)
            params = {
                "query": query.replace('"', ""), "tags": "(story,comment)",
                "hitsPerPage": 200 if phrases else LIMIT,
                "numericFilters": f"created_at_i>{int((now - timedelta(days=WINDOW_DAYS)).timestamp())}",
            }
            raw = http_json("https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(params))["hits"]
            raw = [h for h in raw if has_phrases(h, phrases)]
        else:
            token = load_token()
            if not token:
                sys.exit(f"APIFY_TOKEN is not set in the environment or {ENV_FILE}; only hn works without it")
            left = WEEKLY_USD - weekly_spend(args.root, now)
            cost = RUN_CAP_USD[args.source]
            if left + 1e-9 < cost:
                sys.exit(f"Only ${left:.2f} of the weekly data budget is left; {args.source} needs ${cost:.2f}")
            actor, build = ACTORS[args.source]
            params = urllib.parse.urlencode({"maxTotalChargeUsd": cost, "maxItems": LIMIT, "timeout": 280})
            payload = build(query, since.isoformat())
            if args.community:
                payload = {
                    "scrapeMode": "posts", "communityNames": args.community, "communityQueries": [query],
                    # Reddit search has no "controversial" order, so the scraper sorts these by relevance.
                    "communitySort": "controversial", "communityTimeFilter": "year",
                    "maxPostsPerCommunity": LIMIT // len(args.community)}
            raw = http_json(
                f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items?{params}", payload, token)
    except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
        error = str(e)

    records, old = to_records(args.source, raw, since)
    status = "error" if error else status_of(records, old, raw)

    folder = args.root / "raw" / args.slug
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{args.source}-{now.strftime('%Y%m%dT%H%M%S%f')}.json"
    out.write_text(json.dumps({
        "source": args.source, "query": query, "communities": args.community or [],
        "kind": args.kind, "rerun_reason": args.rerun,
        "fetched_at": now.isoformat(), "status": status,
        "error": error, "max_cost_usd": cost, "records": records, "raw": raw,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"{status}: {len(records)} records in window, {old} too old. Saved {out}")
    if error:
        print(f"error: {error}")
    for r in records:
        snippet = " ".join(f"{r['title']} {r['text']}".split())[:280]
        extra = f" {r['extra']}" if r["extra"] else ""
        print(f"- {r['id']} | {r['published_at']} | {r['author']} | {snippet}{extra}")
    sys.exit(1 if status in ("error", "unparsed") else 0)


def show(args):
    for run in load_runs(args.root, args.slug):
        for r in run["records"]:
            if r["id"] == args.record_id:
                print(json.dumps(r, ensure_ascii=False, indent=1))
                return
    sys.exit("No such record")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("research"))
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("search")
    s.add_argument("source", choices=["hn", *ACTORS])
    s.add_argument("slug")
    s.add_argument("--query", required=True)
    s.add_argument("--community", action="append")
    s.add_argument("--kind", choices=["symptom", "feature"])
    s.add_argument("--budget", type=float, help="total USD for a discover- slug")
    s.add_argument("--rerun", help="why an already decided idea is being searched again")
    n = sub.add_parser("renormalize")
    n.add_argument("slug")
    u = sub.add_parser("unlabeled")
    u.add_argument("slug")
    lb = sub.add_parser("label")
    lb.add_argument("slug")
    lb.add_argument("--on", default="")
    lb.add_argument("--off", default="")
    v = sub.add_parser("show")
    v.add_argument("slug")
    v.add_argument("record_id")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]+", args.slug):
        sys.exit("slug must be lowercase letters, digits and hyphens")
    sys.stdout.reconfigure(encoding="utf-8")
    commands = {"search": search, "show": show, "renormalize": renormalize,
                "unlabeled": unlabeled, "label": label}
    commands[args.command](args)


if __name__ == "__main__":
    main()
