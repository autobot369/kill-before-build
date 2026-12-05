import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import serp

GOOD = {"weak_top5": [1, 2, 3], "free_tool_top10": False, "ai_overview_completes": False, "monthly_volume": 500}


class SerpTests(unittest.TestCase):
    def test_limit_counts_failures_and_follows_overview_token(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            replies = iter([{"ai_overview": {"page_token": "t"}}, {"ai_overview": {"text_blocks": []}}])
            result = serp.search(root, "x", send=lambda path, params: next(replies))
            self.assertEqual(result["ai_overview"], {"text_blocks": []})
            with self.assertRaises(SystemExit):
                serp.counted(root, "bad", {}, lambda path, params: {"error": "Invalid API key"})
            self.assertEqual(serp.used_this_month(root), 3)
            sent = mock.Mock()
            with mock.patch.dict(serp.RULES, monthly_request_cap=3), self.assertRaises(SystemExit):
                serp.counted(root, "c", {}, sent)
            sent.assert_not_called()

    def test_each_rule(self):
        status = lambda response={}, **change: serp.judge(response, {**GOOD, **change})[0]
        self.assertEqual(status(), "PASS")
        self.assertEqual(status(weak_top5=[1, 1, 2, 9]), "FAIL")
        self.assertEqual(status(free_tool_top10=True), "FAIL")
        self.assertEqual(status({"ai_overview": {"text_blocks": []}}, ai_overview_completes=True), "FAIL")
        self.assertEqual(status({"ai_overview": {"error": "not returned"}}), "UNKNOWN")
        self.assertEqual(status(monthly_volume=10), "FAIL")
        self.assertEqual(status(monthly_volume=None), "UNKNOWN")
        self.assertEqual(status(free_tool_top10=None), "UNKNOWN")
        self.assertEqual(serp.judge({}, None)[0], "UNKNOWN")

    def test_keyword_list_is_locked_and_set_is_scored(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            root = Path(d)
            serp.write(root / "t" / "keywords.json", {"keywords": [{"q": "a"}, {"q": "b"}]})
            serp.run(root, "t", send=lambda path, params: {"organic_results": []})
            self.assertEqual(serp.score(root, "t"), "NEEDS_EVIDENCE")
            serp.write(root / "t" / "labels.json", {"a": GOOD, "b": {**GOOD, "free_tool_top10": True}})
            self.assertEqual(serp.score(root, "t"), "PASS")
            serp.write(root / "t" / "keywords.json", {"keywords": [{"q": "a"}]})
            with self.assertRaises(SystemExit):
                serp.score(root, "t")


if __name__ == "__main__":
    unittest.main()
