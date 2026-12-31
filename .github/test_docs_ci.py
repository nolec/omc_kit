"""Public routing contracts, runnable before installing documentation dependencies."""
import unittest

import docs_ci


class DocumentationRouting(unittest.TestCase):
    def test_only_regular_guide_edits_qualify(self):
        guide = ("100644", "100644", "M", "README.md")
        code = ("100644", "100644", "M", "scripts/feature.py")
        self.assertEqual(docs_ci.route([guide]), (True, True))
        self.assertEqual(docs_ci.route([guide, code]), (True, False))
        self.assertEqual(docs_ci.route([code]), (False, False))

    def test_dependencies_and_deletions_require_checks(self):
        for change in [
            ("100644", "100644", "M", "scripts/install.py"),
            ("100644", "100644", "M", ".github/docs_ci.py"),
            ("100644", "000000", "D", "docs/operations.md"),
        ]:
            with self.subTest(change=change):
                self.assertEqual(docs_ci.route([change]), (True, False))

    def test_unknown_scope_keeps_checks_enabled(self):
        self.assertEqual(docs_ci.route([]), (True, False))
        self.assertEqual(docs_ci.classify("push", {}, "0" * 40), (True, False))


if __name__ == "__main__":
    unittest.main()
