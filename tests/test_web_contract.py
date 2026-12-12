"""Slice C contract tests: SPEC.md + static demo page.

Stdlib only, unittest, Python 3.10/3.12. These tests assert the demo and
spec honour CONTRACT.md slice C: files exist, no external resources, key
element ids/strings present, SPEC.md carries the required sections and
honest-limits phrases, and the demo JS names every policy and pruning
reason from the contract vocabulary.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
SPEC = ROOT / "SPEC.md"
INDEX = WEB / "index.html"
SCRIPT = WEB / "superposition.js"
STYLE = WEB / "superposition.css"
ROOT_INDEX = ROOT / "index.html"


def read(path):
    return path.read_text(encoding="utf-8")


class TestFilesExist(unittest.TestCase):
    def test_spec_exists(self):
        self.assertTrue(SPEC.is_file(), "SPEC.md missing")

    def test_web_files_exist(self):
        for path in (INDEX, SCRIPT, STYLE):
            self.assertTrue(path.is_file(), f"{path.relative_to(ROOT)} missing")
            self.assertGreater(path.stat().st_size, 0, f"{path} is empty")

    def test_root_index_redirects_to_web(self):
        self.assertTrue(ROOT_INDEX.is_file(), "root index.html missing")
        self.assertIn("web/", read(ROOT_INDEX))


class TestNoExternalResources(unittest.TestCase):
    def test_no_external_urls_in_web_files(self):
        url_pattern = re.compile(r"https?://", re.IGNORECASE)
        for path in (INDEX, SCRIPT, STYLE):
            text = read(path)
            self.assertIsNone(
                url_pattern.search(text),
                f"external URL found in {path.relative_to(ROOT)}",
            )

    def test_no_external_src_or_href(self):
        html = read(INDEX)
        for attr in re.findall(r'(?:src|href)\s*=\s*"([^"]*)"', html):
            self.assertFalse(
                attr.startswith(("http:", "https:", "//")),
                f"external resource reference: {attr}",
            )
        # The only assets are the local stylesheet and script.
        self.assertIn('href="superposition.css"', html)
        self.assertIn('src="superposition.js"', html)

    def test_no_css_imports_or_remote_fonts(self):
        css = read(STYLE)
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)


class TestDemoStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read(INDEX)
        cls.js = read(SCRIPT)
        cls.css = read(STYLE)

    def test_key_element_ids_present(self):
        for element_id in (
            "loading",
            "app",
            "scenario",
            "policy",
            "availability-controls",
            "budget",
            "budget-output",
            "collapse-button",
            "status-summary",
            "request-node",
            "branch-paths",
            "explanation-list",
            "counters-table",
            "counter-super-round-trips",
            "counter-seq-round-trips",
            "counter-super-work",
            "counter-seq-work",
            "counter-super-wasted",
            "counter-seq-wasted",
            "counter-super-outcome",
            "counter-seq-outcome",
        ):
            self.assertIn(f'id="{element_id}"', self.html, f"missing #{element_id}")

    def test_loading_state_first(self):
        # Loading block appears before the (hidden) app in document order.
        self.assertLess(self.html.index('id="loading"'), self.html.index('id="app"'))
        self.assertIn('id="app" hidden', self.html)
        self.assertIn("Preparing superposition", self.html)

    def test_honest_simulation_label(self):
        self.assertIn("in-browser simulation", self.html)
        self.assertIn("metaphor, not quantum", self.html)
        self.assertIn("No server is", self.html)

    def test_accessibility_hooks(self):
        # Labelled controls, live status region, status in words.
        for control in ("scenario", "policy", "budget"):
            self.assertIn(f'<label for="{control}"', self.html)
        self.assertIn('aria-live="polite"', self.html)
        self.assertIn('role="status"', self.html)
        self.assertIn("Collapsed — executed", self.js)
        self.assertIn("Pruned", self.js)
        self.assertIn("Satisfiable, not chosen", self.js)

    def test_reduced_motion_respected(self):
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("prefers-reduced-motion", self.js)

    def test_counters_vs_sequential_fallback(self):
        self.assertIn("sequential fallback", self.html.lower())
        self.assertIn("Round trips", self.html)
        self.assertIn("Wasted work", self.html)
        self.assertIn("sequentialFallback", self.js)


class TestDemoLogicVocabulary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read(SCRIPT)

    def test_all_policies_present(self):
        for policy in ("priority", "best_fit", "weighted"):
            self.assertIn(policy, self.js, f"policy {policy} missing from demo JS")

    def test_all_pruning_reasons_present(self):
        for reason in (
            "unsatisfied: ",
            "over_budget",
            '"budget"',
            "lower_priority",
            "dominated",
        ):
            self.assertIn(reason, self.js, f"pruning reason {reason} missing")

    def test_verdicts_and_statuses_present(self):
        for word in (
            "collapsed",
            "pruned",
            "satisfiable_not_chosen",
            "no_collapse",
        ):
            self.assertIn(word, self.js, f"verdict/status {word} missing")

    def test_scoring_formulas_present(self):
        # priority score, best_fit quality, weighted amplitude^2 * quality / (1+cost)
        self.assertIn("-branch.priority", self.js)
        self.assertIn("branch.quality", self.js)
        self.assertIn("amplitude * branch.amplitude", self.js)
        self.assertIn("(1 + branch.cost)", self.js)

    def test_work_accounting_present(self):
        for word in ("spent", "wasted", "evaluated", "eval_cost"):
            self.assertIn(word, self.js)

    def test_seat_and_compute_scenarios(self):
        for word in ("first", "business", "economy", "gpu-large", "gpu-small", "cpu"):
            self.assertIn(word, self.js, f"scenario branch {word} missing")


class TestSpecContent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = read(SPEC)
        cls.lower = cls.spec.lower()

    def test_required_sections(self):
        for heading in (
            "Abstract",
            "Terminology",
            "Superposition Format",
            "Predicate Language",
            "Policies and Scoring",
            "Collapse Rules",
            "Work Accounting",
            "Determinism Guarantees",
            "HTTP Binding",
            "Security Considerations",
            "Honest Limits",
        ):
            self.assertIn(heading, self.spec, f"SPEC section missing: {heading}")

    def test_not_an_ietf_document(self):
        self.assertIn("not an IETF document", self.spec)

    def test_security_topics(self):
        for topic in (
            "branch flooding",
            "budget abuse",
            "declared quality/cost lying",
            "state probing",
        ):
            self.assertIn(topic, self.lower, f"security topic missing: {topic}")

    def test_honest_limits_phrases(self):
        for phrase in (
            "metaphor, not quantum",
            "speculative",
            "single-server",
            "no authentication",
            "lied about",
        ):
            self.assertIn(phrase, self.lower, f"honest-limit phrase missing: {phrase}")

    def test_contract_semantics_present(self):
        for phrase in (
            "lower_priority",
            "dominated",
            "over_budget",
            "unsatisfied: <path> <op> <value>",
            "satisfiable_not_chosen",
            "no_collapse",
            "amplitude^2 * quality / (1 + cost)",
            "1 to 16",
            "POST /collapse",
            "GET /health",
        ):
            self.assertIn(phrase, self.spec, f"contract phrase missing: {phrase}")

    def test_field_tables_present(self):
        for field in (
            "request_id",
            "branch_id",
            "operation",
            "params",
            "priority",
            "amplitude",
            "quality",
            "cost",
            "requires",
            "budget",
            "collapsed_branch_id",
            "explanation",
            "eval_cost",
            "wasted",
        ):
            self.assertIn(f"`{field}`", self.spec, f"field {field} not in SPEC tables")


if __name__ == "__main__":
    unittest.main()
