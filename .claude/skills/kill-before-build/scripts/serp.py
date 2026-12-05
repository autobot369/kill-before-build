"""Keyword test: is page one weak enough for a small free tool to rank? (stdlib only, SerpApi)

  python serp.py check            plan and searches left (free)
  python serp.py run <name>       fetch every keyword in research/serp/<name>/keywords.json
  python serp.py score <name>     apply the pass rules to labels.json (free)

keywords.json: {"keywords": [{"q": "...", "gl": "us"}]}
labels.json:   {"<q>": {"weak_top5": [1, 3, 4], "free_tool_top10": false,
                        "ai_overview_completes": false, "monthly_volume": null}}
Needs SERPAPI_KEY in the environment or a .env file in the folder you run this from.
The key is never printed or saved.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

from settings import CONFIG

RULES = CONFIG["serp"]
ENV_FILE = Path(".env")
# country code: (google domain, location). Add a line to test another market.
LOCALES = {"us": ("google.com", "United States"), "sg": ("google.com.sg", "Singapore"),
           "in": ("google.co.in", "India"), "my": ("google.com.my", "Malaysia"),
           "ph": ("google.com.ph", "Philippines")}


def api_key():
    if os.environ.get("SERPAPI_KEY"):
        return os.environ["SERPAPI_KEY"]
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "SERPAPI_KEY" and value.strip():
                return value.strip().strip("\"'")
    except OSError:
        pass
    sys.exit("SERPAPI_KEY is not set in the environment or .env")


def call(path, params):
    """The key travels in the URL, so errors never include the URL, and it is scrubbed from replies."""
    key = api_key()
    url = f"https://serpapi.com/{path}?" + urllib.parse.urlencode({**params, "api_key": key})
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "kill-before-build"})
        with urllib.request.urlopen(request, timeout=180) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code} from {path}")
    except (OSError, ValueError) as e:
        sys.exit(f"Request failed for {path}: {type(e).__name__}")
    return json.loads(body.replace(key, "REDACTED"))


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def used_this_month(root):
    month = date.today().isoformat()[:7]
    return sum(entry["date"].startswith(month) for entry in read(root / "ledger.json", []))


def counted(root, label, params, send=call):
    """Count the request before sending, so a failed one still counts."""
    used = used_this_month(root)
    if used >= RULES["monthly_request_cap"]:
        sys.exit(f"Request limit: {used} of {RULES['monthly_request_cap']} used this month")
    write(root / "ledger.json", read(root / "ledger.json", []) + [{"date": date.today().isoformat(), "label": label}])
    response = send("search.json", params)
    # "no results" arrives as an error message too, and is a real answer rather than a failure.
    if response.get("error") and "hasn't returned any results" not in response["error"]:
        sys.exit(f"API error: {response['error']}")
    return response


def search(root, keyword, gl="us", send=call):
    if gl not in LOCALES:
        sys.exit(f"Unknown country '{gl}': add it to LOCALES")
    domain, location = LOCALES[gl]
    response = counted(root, f"search: {keyword}", {
        "engine": "google", "q": keyword, "google_domain": domain, "gl": gl, "hl": "en",
        "location": location, "device": "desktop"}, send)
    overview = response.get("ai_overview") or {}
    # Google sometimes loads the overview separately; the token expires within about a minute.
    if overview.get("page_token"):
        more = counted(root, f"overview: {keyword}",
                       {"engine": "google_ai_overview", "page_token": overview["page_token"]}, send)
        response["ai_overview"] = more.get("ai_overview") or {"error": more.get("error") or "not returned"}
    return response


def load_plan(folder):
    plan = read(folder / "keywords.json")
    if not plan or not plan.get("keywords"):
        sys.exit(f"No keywords in {folder / 'keywords.json'}")
    return plan["keywords"]


def lock(folder, rows):
    """Fix the keyword list at the first run, so weak keywords cannot be swapped out afterwards."""
    digest = hashlib.sha1(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    path = folder / "lock.sha1"
    if not path.exists():
        path.write_text(digest, encoding="utf-8")
    elif path.read_text(encoding="utf-8").strip() != digest:
        sys.exit("keywords.json changed after the first run; use a new test name")


def snippets(node):
    if isinstance(node, dict):
        own = [node["snippet"]] if isinstance(node.get("snippet"), str) else []
        return own + [s for value in node.values() for s in snippets(value)]
    if isinstance(node, list):
        return [s for value in node for s in snippets(value)]
    return []


def summarize(keyword, response):
    """What the person or agent labelling the keyword needs to see."""
    overview = response.get("ai_overview")
    print(f"\n## {keyword}\nAI Overview: {'yes' if overview else 'no'}")
    if overview:
        print("  text:", " ".join(" ".join(snippets(overview)).split())[:500] or overview.get("error"))
    for i in (response.get("organic_results") or [])[:10]:
        print(f"  {i.get('position')}. {urllib.parse.urlparse(i.get('link') or '').netloc} | {str(i.get('title'))[:90]}")


def run(root, name, send=call):
    folder = root / name
    rows = load_plan(folder)
    lock(folder, rows)
    for index, row in enumerate(rows, 1):
        out = folder / "raw" / f"{index:03d}.json"
        saved = read(out)
        if not saved:
            saved = {"keyword": row["q"], "response": search(root, row["q"], row.get("gl", "us"), send)}
            write(out, saved)
        summarize(row["q"], saved["response"])
    print(f"\nRequests this month: {used_this_month(root)} of {RULES['monthly_request_cap']}")


def judge(response, label):
    """PASS, FAIL or UNKNOWN for one keyword. The labels are judgments; these rules are not."""
    if response is None or label is None:
        return "UNKNOWN", "not fetched or not labeled"
    weak, tool = label.get("weak_top5"), label.get("free_tool_top10")
    overview = response.get("ai_overview")
    answered = False if not overview else label.get("ai_overview_completes")
    if overview and overview.get("error"):
        answered = None
    if tool is True:
        return "FAIL", "a free no-signup tool is already on page one"
    if answered is True:
        return "FAIL", "the AI Overview completes the task"
    if isinstance(weak, list):
        count = len({p for p in weak if p in (1, 2, 3, 4, 5)})
        if count < RULES["weak_results_needed"]:
            return "FAIL", f"only {count} of the top 5 are weak"
    volume = label.get("monthly_volume")
    if isinstance(volume, int) and volume < RULES["volume_floor"]:
        return "FAIL", f"volume {volume} is under {RULES['volume_floor']}"
    if not isinstance(weak, list) or tool is not False or answered is not False:
        return "UNKNOWN", "page rules not fully judged"
    if not isinstance(volume, int):
        return "UNKNOWN", "passes the page rules; monthly volume not looked up"
    return "PASS", f"weak page one, no tool, not answered, volume {volume}"


def score(root, name):
    folder = root / name
    rows = load_plan(folder)
    lock(folder, rows)
    labels = read(folder / "labels.json", {})
    results = []
    for index, row in enumerate(rows, 1):
        saved = read(folder / "raw" / f"{index:03d}.json")
        results.append((row["q"], *judge(saved and saved["response"], labels.get(row["q"]))))
    passed = sum(s == "PASS" for _, s, _ in results)
    unknown = sum(s == "UNKNOWN" for _, s, _ in results)
    needed = math.ceil(RULES["pass_share"] * len(results))
    verdict = "PASS" if passed >= needed else "FAIL" if passed + unknown < needed else "NEEDS_EVIDENCE"
    for q, status, why in results:
        print(f"{status:7} | {q} | {why}")
    print(f"\n{verdict}: {passed} passed, {unknown} unknown, {needed} of {len(results)} needed")
    return verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("research/serp"))
    parser.add_argument("command", choices=["check", "run", "score"])
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "check":
        account = call("account.json", {})
        for field in ("plan_name", "searches_per_month", "total_searches_left"):
            print(f"{field}: {account.get(field)}")
        print(f"requests logged here this month: {used_this_month(args.root)}")
        return
    if not re.fullmatch(r"[a-z0-9-]+", args.name or ""):
        sys.exit("name must be lowercase letters, digits and hyphens")
    (run if args.command == "run" else score)(args.root, args.name)


if __name__ == "__main__":
    main()
