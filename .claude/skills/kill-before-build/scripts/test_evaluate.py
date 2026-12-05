import copy
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import evaluate as gate
from evaluate import on_topic, render, update_log
from fetch import ENV_FILE, load_token, logged_status, normalize, to_records


def ev(**extra):
    return {"url": "https://example.com/x", "quote": "words", "verified": "page", **extra}


def evaluate(candidate, runs=()):
    labels = {r["id"]: r.get("title") != "perfume review" for x in runs for r in x["records"]}
    return gate.evaluate(candidate, runs, labels)


def run(source, query, status="ok", records=None, kind=None):
    if records is None:  # three on-topic hits, so the search counts
        records = [{"id": f"{source}:{query}:{i}", "title": "", "text": f"lease {query}"} for i in range(3)]
    extra = {"kind": kind} if kind else {}
    return {**extra, "source": source, "query": query, "status": status,
            "fetched_at": "2026-12-05T00:00:00+00:00", "records": list(records)}


GOOD = {
    "slug": "good",
    "title": "Good",
    "as_of": "2026-12-05",
    "pain": {"items": [ev(author=f"user{i}", date="2026-11-01", quote=f"words {i}") for i in range(5)]},
    "spend": {"items": [ev(type="paid_tool", established=True)]},
    "build_fit": {"competitor_parses_files": False, "steps": [{"step": f"s{i}", "covered": i < 4, "essential": i < 2} for i in range(5)]},
    "paid_offer": {"feature": "export", "buyer": "shop owner", "why_not_chat": "saved history", "chat_is_enough": False},
    "incumbents": {
        "items": [{"url": f"https://example.com/{i}", "free": False, "verified": "page"} for i in range(5)]
    },
    "communities": {"items": [ev(name=n, self_link_allowed=True) for n in ("a", "b")]},
    "signals": {"cpc_usd": 2.0},
}


class GateTests(unittest.TestCase):
    def setUp(self):
        self.c = copy.deepcopy(GOOD)

    def status(self, name):
        return {n: s for n, s, _ in evaluate(self.c)["criteria"]}[name]

    def test_all_pass(self):
        self.assertEqual(evaluate(self.c)["verdict"], "SHORTLIST")

    def test_search_summary_does_not_count(self):
        self.c["pain"]["items"][0]["verified"] = "search_summary"
        r = evaluate(self.c)
        self.assertEqual(r["verdict"], "NEEDS_EVIDENCE")
        self.assertEqual(r["leads"], ["https://example.com/x"])

    def test_shortfall_fails_only_after_real_searches(self):
        self.c["pain"]["items"].pop()
        self.c["pain"]["search_complete"] = True  # a hand-set flag is ignored
        self.assertEqual(self.status("Recurring pain"), "UNKNOWN")
        runs = [run("hn", "alpha"), run("hn", "bravo"), run("reddit", "alpha", status="empty")]
        self.assertEqual(evaluate(self.c, runs)["verdict"], "NEEDS_EVIDENCE")
        noise = [{"id": "reddit:n", "title": "perfume review", "text": "smells nice"}] * 25
        self.assertEqual(evaluate(self.c, runs + [run("reddit", "bravo", records=noise)])["verdict"], "NEEDS_EVIDENCE")
        runs.append(run("reddit", "bravo", kind="symptom"))
        runs.append(run("upwork", "charlie"))
        self.assertEqual(evaluate(self.c, runs)["verdict"], "NEEDS_EVIDENCE")  # one reddit search
        runs.append(run("reddit", "delta"))
        self.assertEqual(evaluate(self.c, runs)["verdict"], "REJECT")
        for r in runs:
            r.pop("kind", None)
        self.assertEqual(evaluate(self.c, runs)["verdict"], "NEEDS_EVIDENCE")  # no symptom query

    def test_scraped_quote_is_checked_and_metadata_comes_from_record(self):
        record = {"id": "hn:1", "author": "real", "published_at": "2026-11-20",
                  "url": "https://example.com/r", "title": "", "text": "I redo this  lease sheet every week"}
        runs = [run("hn", "a", records=[record])]
        self.c["pain"]["items"][0] = {"record_id": "hn:1", "quote": "redo this lease sheet", "verified": "scraped",
                                      "author": "user1", "date": "1999-01-01"}
        r = evaluate(self.c, runs)
        self.assertEqual(r["verdict"], "SHORTLIST")
        self.assertIn("(1 checked", r["criteria"][0][2])
        self.c["pain"]["items"][0]["quote"] = "I hate this lease sheet"
        r = evaluate(self.c, runs)
        self.assertEqual(r["verdict"], "NEEDS_EVIDENCE")
        self.assertIn("quote not found", r["warnings"][0])

    def test_topic_comes_from_labels_not_words(self):
        r = run("reddit", "contractor quotes")
        self.assertEqual(on_topic(r, {}), 0)
        self.assertEqual(on_topic(r, {i["id"]: False for i in r["records"]}), 0)
        self.assertEqual(on_topic(r, {i["id"]: True for i in r["records"]}), 3)

    def test_file_parsing_blocker(self):
        fit = self.c["build_fit"]
        fit.update(competitor_parses_files=True, requires_manual_reentry=True, parser_evidence=ev())
        self.assertEqual(self.status("Buildable"), "FAIL")
        fit["parser_evidence"] = ev(verified="search_summary")
        self.assertEqual(self.status("Buildable"), "UNKNOWN")
        fit.update(competitor_parses_files=None, requires_manual_reentry=None)
        self.assertEqual(self.status("Buildable"), "UNKNOWN")

    def test_job_board_posts_are_not_pain(self):
        self.c["pain"]["items"][0]["url"] = "https://www.upwork.com/jobs/1"
        self.assertEqual(self.status("Recurring pain"), "UNKNOWN")

    def test_spend_needs_buyer_traction(self):
        self.c["spend"]["items"] = [ev(type="template_sale", reviews=0), ev(type="paid_tool"),
                                    ev(type="job_post")]
        self.assertEqual(self.status("Existing spend"), "UNKNOWN")
        self.c["spend"]["search_complete"] = True
        self.assertEqual(self.status("Existing spend"), "FAIL")
        self.c["spend"]["items"][0]["reviews"] = 5
        self.assertEqual(self.status("Existing spend"), "PASS")
        self.c["spend"]["items"] = [ev(type="job_post", url=f"https://example.com/{i}") for i in range(3)]
        self.assertEqual(self.status("Existing spend"), "PASS")

    def test_log_appends_only_on_change(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "idea-log.md"
            first = evaluate(self.c)
            update_log(log, [first], "2026-12-05")
            update_log(log, [first], "2026-12-06")
            self.c["paid_offer"]["chat_is_enough"] = True
            update_log(log, [evaluate(self.c)], "2026-12-07")
            self.assertEqual(log.read_text(encoding="utf-8").count("| good |"), 2)
            self.assertEqual(logged_status(Path(d)), {"good": "REJECT"})

    def test_operator_archive_overrides_verdict_and_is_logged(self):
        self.c["archived"] = {"reason": "free rival"}
        r = evaluate(self.c)
        self.assertEqual(r["verdict"], "ARCHIVED")
        self.assertIn("free rival", render([r]))
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "idea-log.md"
            update_log(log, [r], "2026-12-05")
            self.assertEqual(logged_status(Path(d)), {"good": "ARCHIVED"})
        self.c["archived"] = {"reason": " "}
        with self.assertRaises(ValueError):
            evaluate(self.c)

    def test_copied_text_counts_once(self):
        self.c["pain"]["items"][1]["quote"] = "words 0"
        self.assertEqual(self.status("Recurring pain"), "UNKNOWN")

    def test_essential_step_uncovered_fails(self):
        self.c["build_fit"]["steps"][4]["essential"] = True
        self.assertEqual(self.status("Buildable"), "FAIL")

    def test_untried_export_does_not_kill(self):
        self.c["incumbents"]["items"][0] = {
            "url": "https://example.com/f", "verified": "page", "free": True, "no_login": True,
            "offers_paid_feature": True}
        self.assertEqual(self.status("Incumbent gap"), "UNKNOWN")

    def test_duplicate_author_and_old_posts(self):
        self.c["pain"]["items"][1]["author"] = "USER0"
        self.assertEqual(self.status("Recurring pain"), "UNKNOWN")
        self.c = copy.deepcopy(GOOD)
        self.c["pain"]["items"][0]["date"] = "2026-01-01"
        self.assertEqual(self.status("Recurring pain"), "UNKNOWN")

    def test_template_below_threshold(self):
        self.c["build_fit"]["steps"][0]["covered"] = False
        self.assertEqual(self.status("Buildable"), "FAIL")

    def test_free_incumbent_with_feature_fails(self):
        self.c["incumbents"]["items"][0] = {
            "url": "https://example.com/f", "verified": "page", "free": True, "no_login": True, "offers_paid_feature": True, "export_checked": True
        }
        self.assertEqual(self.status("Incumbent gap"), "FAIL")

    def test_unclear_incumbent_is_unknown(self):
        self.c["incumbents"]["items"][0] = {"url": "https://example.com/u", "free": True, "verified": "page"}
        self.assertEqual(self.status("Incumbent gap"), "UNKNOWN")

    def test_unopened_competitor_does_not_count(self):
        self.c["incumbents"]["items"][0]["verified"] = "search_summary"
        self.assertEqual(self.status("Incumbent gap"), "UNKNOWN")

    def test_expensive_clicks_warn(self):
        self.c["signals"]["cpc_usd"] = 6.0
        self.assertEqual(evaluate(self.c)["warnings"], [])  # ad warnings are off by default
        with mock.patch.object(gate, "AD_BUDGET_USD", 300):
            self.assertIn("50 clicks", evaluate(self.c)["warnings"][0])

    def test_blank_template_is_not_rejected(self):
        path = Path(__file__).parent.parent / "assets" / "candidate.template.json"
        r = evaluate(json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(r["verdict"], "NEEDS_EVIDENCE")
        self.assertIn("Needs evidence", render([r]))


class NormalizeTests(unittest.TestCase):
    def test_capterra_date_and_nested_author(self):
        r = normalize("capterra", {"reviewId": "9", "reviewUrl": "https://x", "publishedAt": "August 30, 2026",
                                   "cons": "confusing", "reviewer": {"name": "J"}})
        self.assertEqual((r["published_at"], r["author"], r["text"]), ("2026-08-30", "J", "confusing"))

    def test_fiverr_gig_fields(self):
        r = normalize("fiverr", {"gigId": "7", "gigUrl": "https://x", "title": "I will do it",
                                 "sellerName": "s", "priceFrom": 25, "reviewsCount": 40})
        self.assertEqual((r["id"], r["author"], r["extra"]["priceFrom"]), ("fiverr:7", "s", 25))

    def test_hn_comment_does_not_inherit_story_headline(self):
        r = normalize("hn", {"objectID": "1", "author": "a", "created_at": "2026-11-01T00:00:00Z",
                             "story_title": "Someone else's words", "comment_text": "my words"})
        self.assertEqual((r["title"], r["text"]), ("", "my words"))

    def test_old_listing_is_kept_but_old_post_is_not(self):
        item = {"id": "1", "url": "https://x", "title": "t", "createdAt": "2020-01-01"}
        self.assertEqual(len(to_records("etsy", [item], date(2026, 9, 6))[0]), 1)
        self.assertEqual(to_records("reddit", [item], date(2026, 9, 6)), ([], 1))

    def test_undated_complaint_is_dropped_but_listing_is_kept(self):
        item = {"id": "1", "url": "https://x", "title": "t"}
        self.assertIsNone(normalize("reddit", item))
        self.assertIsNotNone(normalize("etsy", item))


class TokenTests(unittest.TestCase):
    def test_env_file_is_in_working_folder(self):
        self.assertEqual(ENV_FILE, Path(".env"))

    def test_env_file_and_precedence(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=True):
            f = Path(d) / ".env"
            self.assertIsNone(load_token(f))
            f.write_text("APIFY_TOKEN=\n", encoding="utf-8")
            self.assertIsNone(load_token(f))
            f.write_text('# note\nAPIFY_TOKEN = "abc"\n', encoding="utf-8-sig")
            self.assertEqual(load_token(f), "abc")
            os.environ["APIFY_TOKEN"] = "from-env"
            self.assertEqual(load_token(f), "from-env")


if __name__ == "__main__":
    unittest.main()
