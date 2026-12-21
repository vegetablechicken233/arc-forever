import unittest
from pathlib import Path

from sync import sidebar_parser

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_sidebar.json"


class TestSidebarParser(unittest.TestCase):
    def setUp(self):
        self.parsed = sidebar_parser.load_and_parse(FIXTURE)

    def test_parse_structure_and_stats(self):
        stats = self.parsed["stats"]
        self.assertEqual(stats["spaces"], 2)
        self.assertEqual(stats["topApps"], 1)
        # Work: T-DEEP, T-IN-ROOT, T-DIRECT, T-SV-L, T-SV-R (5) + Personal: E-1 (1) = 6
        self.assertEqual(stats["pinnedTabs"], 6)
        self.assertEqual(stats["unpinnedTabs"], 1)
        self.assertEqual(stats["folders"], 2)

        work = self.parsed["spaces"][0]
        self.assertEqual(work["title"], "Work")
        self.assertEqual(work["icon"], "💻")
        self.assertEqual(work["profile"], "default")
        # Check nested folder hierarchy
        docs_folder = work["pinned"][0]
        self.assertEqual(docs_folder["type"], "folder")
        self.assertEqual(docs_folder["title"], "Docs")
        self.assertEqual(docs_folder["children"][0]["type"], "folder")
        self.assertEqual(docs_folder["children"][0]["children"][0]["url"], "https://example.org/rfc2606")
        # Null item title falls back to tab.savedTitle
        self.assertEqual(docs_folder["children"][1]["title"], "Python Docs")
        # SplitView children preserved
        split = work["pinned"][2]
        self.assertEqual(split["type"], "splitView")
        self.assertEqual(len(split["children"]), 2)

        personal = self.parsed["spaces"][1]
        self.assertEqual(personal["profile"], "Profile 1")
        self.assertEqual(personal["pinned"][0]["type"], "easel")
        self.assertEqual(personal["pinned"][0]["url"], "https://arc.net/e/synthetic-easel-123")

    def test_export_netscape_html(self):
        out = sidebar_parser.to_netscape_html(self.parsed, include_unpinned=False)
        self.assertIn("<!DOCTYPE NETSCAPE-Bookmark-file-1>", out)
        self.assertIn("Arc Top Apps", out)
        self.assertIn("https://example.org/rfc2606", out)
        self.assertNotIn("https://scratch.example.com", out)

        out_all = sidebar_parser.to_netscape_html(self.parsed, include_unpinned=True)
        self.assertIn("https://scratch.example.com", out_all)

    def test_export_markdown(self):
        md = sidebar_parser.to_markdown(self.parsed, include_unpinned=True)
        self.assertIn("# Arc Bookmarks", md)
        self.assertIn("## Work", md)
        self.assertIn("- **Docs**", md)
        self.assertIn("- [RFC 2606](https://example.org/rfc2606)", md)
        self.assertIn("### Today (Unpinned)", md)

    def test_export_single_space_html(self):
        html_doc = sidebar_parser.to_single_space_html(self.parsed, space_query="Work")
        self.assertIn("<title>Work — Arc Space</title>", html_doc)
        self.assertIn("https://sqlite.org/", html_doc)
        self.assertNotIn("Trip Board", html_doc)

        with self.assertRaises(ValueError):
            sidebar_parser.to_single_space_html(self.parsed, space_query="DoesNotExist")


if __name__ == "__main__":
    unittest.main()
