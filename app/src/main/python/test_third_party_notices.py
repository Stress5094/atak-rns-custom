"""The notices in the APK must be the ones in the repository.

The firmware image and the esptool stub are GPL-licensed object code, so a
binary handed to somebody else has to carry both the licence texts and the
written offer for source. The assets are copies of the root files; this test
is what stops an edit to one from silently leaving the other stale.
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[4]
ASSETS = ROOT / "app" / "src" / "main" / "assets"
FILES = (
    "THIRD-PARTY-NOTICES.md",
    "licenses/GPL-2.0.txt",
    "licenses/GPL-3.0.txt",
    # rns is bundled into the APK and the Windows console exe.
    "licenses/RETICULUM.txt",
)


class TestBundledNotices(unittest.TestCase):
    def test_the_apk_carries_the_current_notices_and_licences(self):
        for rel in FILES:
            with self.subTest(rel=rel):
                self.assertEqual(
                    (ROOT / rel).read_bytes(), (ASSETS / rel).read_bytes(),
                    "%s in assets is stale; copy the root file over it" % rel)

    def test_the_written_offer_is_in_the_bundled_notice(self):
        text = (ASSETS / "THIRD-PARTY-NOTICES.md").read_text()
        self.assertIn("Written offer for corresponding source", text)
        self.assertIn("GPL source request", text)
