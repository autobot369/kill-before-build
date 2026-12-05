"""Deterministic pass/fail gate for product-idea evidence (stdlib only)."""
import argparse
import hashlib
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from settings import CONFIG

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"

PAIN = CONFIG["pain"]
MIN_PAIN_AUTHORS = PAIN["min_authors"]
PAIN_WINDOW_DAYS = PAIN["window_days"]
MIN_PAIN_QUERIES, MIN_PAIN_SOURCES = PAIN["min_queries"], PAIN["min_sources"]
MIN_REDDIT_QUERIES = PAIN["min_reddit_queries"]
MIN_ON_TOPIC = PAIN["min_on_topic_authors"]  # distinct authors
MIN_REVIEWS, MIN_JOB_POSTS = CONFIG["spend"]["min_reviews"], CONFIG["spend"]["min_job_posts"]
MIN_STEP_COVERAGE = CONFIG["build"]["min_step_coverage"]
MIN_INCUMBENTS_CHECKED = CONFIG["incumbents"]["min_checked"]
MIN_COMMUNITIES = CONFIG["communities"]["min_allowed"]
AD_BUDGET_USD = CONFIG["ad_test"]["budget_usd"]  # null turns the ad-cost warnings off
CLICKS_NEEDED = CONFIG["ad_test"]["clicks_needed"]
SPEND_TYPES = {"paid_tool", "job_post", "consultant", "template_sale", "freelance_gig"}
COUNTED = {"page", "operator", "scraped"}
MIN_QUOTE_WORDS = 4
RULES_VERSION = 1  # raise whenever a pass/fail rule changes in this file
# Logged next to each verdict, so loosening a threshold is visible in the idea log.
RULES_ID = f"{RULES_VERSION}-" + hashlib.sha1(json.dumps(
    {k: CONFIG[k] for k in ("pain", "spend", "build", "incumbents", "communities")},
    sort_keys=True).encode()).hexdigest()[:6]
PAIN_SOURCES = {"hn", "reddit", "g2", "capterra"}  # job and gig boards show spend, not pain
SPEND_ONLY_SITES = ("upwork.com", "fiverr.com", "etsy.com")


def squash(text):
    text = str(text or "").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.lower().split())


def resolve(candidate, runs):
    """Check each 'scraped' item against the saved records.

    Author, date and URL are copied from the record, so whatever was typed into
    the candidate file for them is ignored. A quote that is not in the record
    stops the item from counting.
    """
    records = {r["id"]: r for run in runs for r in run.get("records", [])}
    c = json.loads(json.dumps(candidate))
    bad = []
    for key in ("pain", "spend", "communities"):
        for item in c.get(key, {}).get("items", []):
            if item.get("verified") != "scraped":
                continue
            rid = item.get("record_id")
            record = records.get(rid)
            quote = squash(item.get("quote"))
            if not record:
                problem = "no saved record"
            elif len(quote.split()) < MIN_QUOTE_WORDS:
                problem = f"quote shorter than {MIN_QUOTE_WORDS} words"
            elif quote not in squash(record["title"]) and quote not in squash(record["text"]):
                problem = "quote not found in record"
            else:
                item.update(author=record["author"], date=record["published_at"], url=record["url"])
                extra = record.get("extra") or {}
                item["reviews"] = extra.get("listingReviewCount", extra.get("reviewsCount"))
                continue
            item["verified"] = "rejected"
            bad.append(f"Scraped evidence ignored ({key}, {rid}): {problem}")
    return c, bad


def on_topic(run, labels):
    """Distinct authors of records judged to be about this idea's problem.

    The judgment is made by reading each record (fetch.py label). Matching words
    let "military contractors" count for a search about contractor quotes.
    Unlabeled records do not count.
    """
    return len({r.get("author") or r.get("id") for r in run.get("records", []) if labels.get(r.get("id")) is True})


def pain_search_complete(runs, today, labels):
    """Computed from the fetch log: only searches that returned on-topic data count."""
    good = [
        r for r in runs
        if r.get("status") == "ok" and r.get("source") in PAIN_SOURCES and on_topic(r, labels) >= MIN_ON_TOPIC
        and 0 <= (today - date.fromisoformat(r["fetched_at"][:10])).days <= 30
    ]
    done = {(r["source"], r["query"].lower()) for r in good}
    reddit = {q for s, q in done if s == "reddit"}
    symptom = any(r.get("kind") == "symptom" and (r["source"] == "reddit" or not MIN_REDDIT_QUERIES)
                  for r in good)
    return (len(done) >= MIN_PAIN_QUERIES and len({s for s, _ in done}) >= MIN_PAIN_SOURCES
            and len(reddit) >= MIN_REDDIT_QUERIES and symptom)


def counted(item):
    """Evidence counts only if it was really seen and is traceable."""
    return (
        item.get("verified") in COUNTED
        and str(item.get("url") or "").startswith("http")
        and bool(str(item.get("quote") or "").strip())
    )


def short(section):
    return FAIL if section.get("search_complete") is True else UNKNOWN


def check_pain(c, today):
    section = c.get("pain", {})
    authors, quotes, scraped = set(), set(), set()
    for item in section.get("items", []):
        if not counted(item) or any(site in item["url"] for site in SPEND_ONLY_SITES):
            continue
        try:
            posted = date.fromisoformat(item.get("date") or "")
        except ValueError:
            continue
        author = str(item.get("author") or "").strip().lower()
        words = squash(item["quote"])
        if author and words not in quotes and today - timedelta(days=PAIN_WINDOW_DAYS) <= posted <= today:
            quotes.add(words)  # the same text under two names is one complaint
            authors.add(author)
            if item["verified"] == "scraped":
                scraped.add(author)
    note = (f"{len(authors)}/{MIN_PAIN_AUTHORS} distinct authors in last {PAIN_WINDOW_DAYS} days "
            f"({len(scraped)} checked against saved text)")
    return (PASS if len(authors) >= MIN_PAIN_AUTHORS else short(section)), note


def check_spend(c, today):
    section = c.get("spend", {})
    items = [i for i in section.get("items", []) if counted(i) and i.get("type") in SPEND_TYPES]
    # A listing shows someone is selling. Passing needs a sign that someone is buying.
    proof = []
    reviews = [i.get("reviews") for i in items if i["type"] in ("template_sale", "freelance_gig")]
    best = max((r for r in reviews if isinstance(r, int)), default=0)
    if best >= MIN_REVIEWS:
        proof.append(f"listing with {best} reviews")
    jobs = {i["url"] for i in items if i["type"] == "job_post"}
    if len(jobs) >= MIN_JOB_POSTS:
        proof.append(f"{len(jobs)} paid job posts")
    if any(i["type"] == "paid_tool" and i.get("established") is True for i in items):
        proof.append("established paid tool")
    note = f"{len(items)} offers found; buyer traction: {', '.join(proof) or 'none'}"
    return (PASS if proof else short(section)), note


def check_build(c, today):
    fit = c.get("build_fit", {})
    parses, retype = fit.get("competitor_parses_files"), fit.get("requires_manual_reentry")
    # Blocker: retyping what a competitor reads from the file loses, whatever the step count.
    if parses is True and retype is True:
        if counted(fit.get("parser_evidence") or {}):
            return FAIL, "competitors read uploaded files; ours needs manual re-entry"
        return UNKNOWN, "competitor file parsing claimed but not verified"
    steps = [s for s in fit.get("steps", []) if str(s.get("step") or "").strip()]
    for s in steps:
        if s.get("essential") is True and s.get("covered") is False:
            return FAIL, f"essential step not covered: {s['step']}"
    if not steps or any(not isinstance(s.get(k), bool) for s in steps for k in ("covered", "essential")):
        return UNKNOWN, "job steps not fully assessed"
    covered = sum(s["covered"] for s in steps)
    note = f"{covered}/{len(steps)} job steps covered"
    if covered / len(steps) < MIN_STEP_COVERAGE:
        return FAIL, note
    if parses is not False and retype is not False:
        return UNKNOWN, note + "; not checked whether competitors read files we would make users retype"
    return PASS, note


def check_paid_offer(c, today):
    p = c.get("paid_offer", {})
    enough = p.get("chat_is_enough")
    if enough is True:
        return FAIL, "a chat assistant or spreadsheet already does the paid part well enough"
    if enough is False and all(p.get(k) for k in ("feature", "buyer", "why_not_chat")):
        return PASS, f"{p['buyer']} pays for: {p['feature']}"
    return UNKNOWN, "paid feature, buyer or reason to pay not recorded"


def check_incumbents(c, today):
    section = c.get("incumbents", {})
    items = [
        i for i in section.get("items", [])
        if i.get("verified") in COUNTED and str(i.get("url") or "").startswith("http")
    ]
    flags = ("free", "no_login", "offers_paid_feature")
    for i in items:
        if all(i.get(f) is True for f in flags) and i.get("export_checked") is True:
            return FAIL, f"{i.get('name') or i['url']} already gives the paid feature free with no login"
    # An incumbent is cleared once any one of the three conditions is known to be false.
    # That includes apparent killers whose export has not actually been tried.
    unclear = [i for i in items if not any(i.get(f) is False for f in flags)]
    note = f"{len(items)}/{MIN_INCUMBENTS_CHECKED} competitors checked, {len(unclear)} unclear"
    if unclear or len(items) < MIN_INCUMBENTS_CHECKED:
        # A thin market can have fewer than the minimum once the search is exhausted.
        if not unclear and section.get("search_complete") is True and section.get("queries"):
            return PASS, note + " (search exhausted)"
        return UNKNOWN, note
    return PASS, note


def check_reachable(c, today):
    section = c.get("communities", {})
    names = {
        str(i.get("name") or "").strip().lower()
        for i in section.get("items", [])
        if counted(i) and i.get("self_link_allowed") is True
    } - {""}
    note = f"{len(names)}/{MIN_COMMUNITIES} communities that tolerate helpful self-links"
    return (PASS if len(names) >= MIN_COMMUNITIES else short(section)), note


CRITERIA = [
    ("Recurring pain", check_pain),
    ("Existing spend", check_spend),
    ("Buildable", check_build),
    ("Paid offer", check_paid_offer),
    ("Incumbent gap", check_incumbents),
    ("Reachable", check_reachable),
]


def evaluate(candidate, runs=(), labels=None):
    labels = labels or {}
    for key in ("slug", "title", "as_of"):
        if not candidate.get(key):
            raise ValueError(f"missing '{key}'")
    today = date.fromisoformat(candidate["as_of"])
    candidate, rejected = resolve(candidate, runs)
    candidate.setdefault("pain", {})["search_complete"] = pain_search_complete(runs, today, labels)
    results = [(name, *fn(candidate, today)) for name, fn in CRITERIA]
    statuses = [status for _, status, _ in results]
    if FAIL in statuses:
        verdict = "REJECT"
    elif UNKNOWN in statuses:
        verdict = "NEEDS_EVIDENCE"
    else:
        verdict = "SHORTLIST"
    # The operator can drop an idea. That is recorded as their call, not as failed evidence.
    archived = candidate.get("archived")
    if archived:
        if not str(archived.get("reason") or "").strip():
            raise ValueError("'archived' needs a reason")
        verdict = "ARCHIVED"

    warnings = rejected + [
        f"Fetch {r['status']}: {r['source']} \"{r['query']}\"" for r in runs if r.get("status") != "ok"
    ] + [
        f"Search not counted ({on_topic(r, labels)} on-topic authors, "
        f"{sum(x.get('id') not in labels for x in r.get('records', []))} unlabeled): {r['source']} \"{r['query']}\""
        for r in runs
        if r.get("status") == "ok" and r.get("source") in PAIN_SOURCES and on_topic(r, labels) < MIN_ON_TOPIC
        and not r.get("shared")
    ]
    cpc = candidate.get("signals", {}).get("cpc_usd")
    if AD_BUDGET_USD:
        if cpc is None:
            warnings.append(f"CPC unknown: cannot tell whether an ad test can reach {CLICKS_NEEDED} clicks")
        elif cpc > AD_BUDGET_USD / CLICKS_NEEDED:
            warnings.append(f"CPC ${cpc:.2f}: a ${AD_BUDGET_USD} budget buys about "
                            f"{int(AD_BUDGET_USD // cpc)} clicks, under the {CLICKS_NEEDED} needed")
    leads = [
        i["url"]
        for key in ("pain", "spend", "incumbents", "communities")
        for i in candidate.get(key, {}).get("items", [])
        if i.get("verified") == "search_summary" and str(i.get("url") or "").startswith("http")
    ]
    return {
        "slug": candidate["slug"],
        "title": candidate["title"],
        "verdict": verdict,
        "criteria": results,
        "warnings": warnings,
        "leads": list(dict.fromkeys(leads)),
        "passes": statuses.count(PASS),
        "cpc": cpc,
        "archived": archived["reason"] if archived else None,
    }


def update_log(log, results, today):
    """Append a row when an idea is new or its status changed. Rows are never rewritten."""
    if not log.exists():
        log.write_text(
            "# Idea log\n\nAppended by evaluate.py. The last row for a slug is its current status. Do not delete rows.\n\n"
            "| Date | Slug | Title | Verdict | Not passing | Rules |\n|---|---|---|---|---|---|\n", encoding="utf-8")
    text = log.read_text(encoding="utf-8")
    latest = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) == 6:
            latest[cells[1]] = cells[3:]
    rows = []
    for r in results:
        open_items = "; ".join(f"{n}: {s}" for n, s, _ in r["criteria"] if s != PASS) or "-"
        if r.get("archived"):
            open_items = "Operator: " + r["archived"].replace("|", "/")
        status = [r["verdict"], open_items, RULES_ID]
        if latest.get(r["slug"]) != status:
            title = r["title"].replace("|", "/")
            rows.append("| " + " | ".join([today, r["slug"], title, *status]) + " |")
    if rows:
        log.write_text(text.rstrip("\n") + "\n" + "\n".join(rows) + "\n", encoding="utf-8")


def rank(r):
    cpc = r["cpc"] if r["cpc"] is not None else float("inf")
    return (-r["passes"], cpc, r["slug"])


def render(results):
    lines = ["# Idea scorecard", ""]
    groups = [
        ("Shortlist (top 3)", "SHORTLIST", 3),
        ("Needs evidence", "NEEDS_EVIDENCE", None),
        ("Graveyard", "REJECT", None),
        ("Archived by operator", "ARCHIVED", None),
    ]
    for heading, verdict, limit in groups:
        rows = sorted((r for r in results if r["verdict"] == verdict), key=rank)
        lines += [f"## {heading}", ""]
        if not rows:
            lines += ["None.", ""]
            continue
        for r in rows[:limit]:
            lines += [f"### {r['title']} (`{r['slug']}`)", "", "| Criterion | Result | Detail |", "|---|---|---|"]
            lines += [f"| {n} | {s} | {d.replace('|', '/')} |" for n, s, d in r["criteria"]]
            lines.append("")
            if r.get("archived"):
                lines.append(f"- Archived: {r['archived']}")
            lines += [f"- Warning: {w}" for w in r["warnings"]]
            if verdict == "NEEDS_EVIDENCE":
                lines += [f"- Open and confirm: {u}" for u in r["leads"]]
            lines.append("")
        if limit and len(rows) > limit:
            lines += ["Also passed: " + ", ".join(r["slug"] for r in rows[limit:]), ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="candidate JSON file or directory")
    parser.add_argument("--out", type=Path, help="write the scorecard here as well")
    args = parser.parse_args()

    files = sorted(args.path.glob("*.json")) if args.path.is_dir() else [args.path]
    if not files:
        sys.exit(f"No candidate files in {args.path}")
    results, errors = [], []
    for f in files:
        try:
            candidate = json.loads(f.read_text(encoding="utf-8-sig"))
            raw = f.resolve().parent.parent / "raw" / str(candidate.get("slug"))
            folders = [raw]
            # A candidate found in a discovery run may quote that run's saved records.
            shared = candidate.get("raw_from")
            if shared:
                if not re.fullmatch(r"discover-[a-z0-9-]+", str(shared)):
                    raise ValueError("'raw_from' must be a discover- slug")
                folders.append(raw.parent / shared)
            runs = [json.loads(r.read_text(encoding="utf-8")) for d in folders for r in sorted(d.glob("*.json"))]
            if shared:
                own = len(list(raw.glob("*.json")))
                for run in runs[own:]:
                    run["shared"] = True
            label_file = raw.parent.parent / "labels" / f"{candidate.get('slug')}.json"
            labels = json.loads(label_file.read_text(encoding="utf-8")) if label_file.exists() else {}
            results.append(evaluate(candidate, runs, labels))
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
            errors.append(f"{f}: {e}")

    folder = (args.path if args.path.is_dir() else args.path.parent).resolve()
    if folder.name == "candidates":
        update_log(folder.parent / "idea-log.md", results, date.today().isoformat())
    report = render(results)
    if errors:
        report += "\n## Files that could not be read\n\n" + "\n".join(f"- {e}" for e in errors) + "\n"
    sys.stdout.reconfigure(encoding="utf-8")
    print(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
