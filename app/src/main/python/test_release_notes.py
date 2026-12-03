"""The release workflow takes its notes from CHANGELOG.md. These tests pin the
extraction so a tag cannot quietly publish the wrong section (or a generated
commit list) because a heading changed shape."""

import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "release_notes", ROOT / "tools" / "release_notes.py")
release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_notes)


class TestReleaseNotes(unittest.TestCase):
    def test_a_version_section_runs_to_the_next_heading(self):
        text = ("# Changelog\n\n"
                "## [1.0.1] - 2026-12-03\n\n"
                "First line.\n\nSecond line.\n\n"
                "## [1.0.0] - 2026-11-13\n\nOld notes.\n")
        self.assertEqual(release_notes.section(text, "1.0.1"),
                         "First line.\n\nSecond line.")
        self.assertEqual(release_notes.section(text, "v1.0.1"),
                         "First line.\n\nSecond line.")

    def test_a_bare_heading_works_too(self):
        self.assertEqual(release_notes.section("## 1.0.2\nBody\n", "1.0.2"), "Body")

    def test_a_version_does_not_match_a_longer_one(self):
        text = "## [1.0.10]\nTen.\n\n## [1.0.1]\nOne.\n"
        self.assertEqual(release_notes.section(text, "1.0.1"), "One.")
        self.assertIsNone(release_notes.section(text, "1.0"))

    def test_a_missing_or_empty_section_is_none(self):
        self.assertIsNone(release_notes.section("## [1.0.0]\nOld.\n", "1.0.1"))
        self.assertIsNone(release_notes.section("## [1.0.1]\n\n## [1.0.0]\n", "1.0.1"))


if __name__ == "__main__":
    unittest.main()
