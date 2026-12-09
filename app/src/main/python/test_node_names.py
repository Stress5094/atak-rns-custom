"""node_names: what a person types, and what everyone else sees."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import node_names


class CleanTest(unittest.TestCase):
    def test_trims_and_collapses_space(self):
        self.assertEqual(node_names.clean("  Alex   Pixel \t "), "Alex Pixel")

    def test_control_characters_become_space_not_garbage(self):
        self.assertEqual(node_names.clean("Al\x00ex\n7"), "Al ex 7")

    def test_nothing_in_nothing_out(self):
        for v in (None, "", "   ", "\x00\x01"):
            self.assertEqual(node_names.clean(v), "")

    def test_cut_to_sixteen_bytes_not_characters(self):
        self.assertEqual(node_names.clean("abcdefghijklmnopqrstuvwxyz"), "abcdefghijklmnop")
        # Three-byte characters: five fit (15 bytes), a sixth would make 18.
        self.assertEqual(node_names.clean("€" * 8), "€" * 5)
        self.assertLessEqual(len(node_names.clean("€" * 8).encode("utf-8")), 16)

    def test_a_cut_never_leaves_a_trailing_space(self):
        self.assertEqual(node_names.clean("abcdefghijklmno xyz"), "abcdefghijklmno")

    def test_a_longer_limit_is_honoured(self):
        self.assertEqual(len(node_names.clean("x" * 40, max_bytes=31)), 31)


class WithIdTest(unittest.TestCase):
    def test_the_id_follows_the_name(self):
        self.assertEqual(node_names.with_id("Alex Pixel", "a1b2c3"), "Alex Pixel · a1b2c3")

    def test_no_name_is_just_the_id(self):
        for n in (None, "", "  "):
            self.assertEqual(node_names.with_id(n, "a1b2c3"), "a1b2c3")

    def test_no_id_is_just_the_name(self):
        self.assertEqual(node_names.with_id("Alex", ""), "Alex")

    def test_an_id_already_at_the_end_is_not_doubled(self):
        for name in ("Alex a1b2c3", "Alex-a1b2c3", "A1B2C3", "Alex · a1b2c3"):
            self.assertEqual(node_names.with_id(name, "a1b2c3"), name)

    def test_an_id_buried_inside_a_word_does_not_count(self):
        self.assertEqual(node_names.with_id("xa1b2c3", "a1b2c3"),
                         "xa1b2c3 · a1b2c3")

    def test_two_phones_of_one_model_are_told_apart(self):
        a = node_names.with_id("Google Pixel 7", "a1b2c3")
        b = node_names.with_id("Google Pixel 7", "d4e5f6")
        self.assertNotEqual(a, b)

    def test_a_tracker_name_keeps_its_full_length(self):
        name = "maple-trkr-field-north-01"
        self.assertTrue(node_names.with_id(name, "5e11a7").startswith(name))


class PhoneLabelTest(unittest.TestCase):
    def test_the_preview_shows_the_name_as_the_beacon_will_cut_it(self):
        self.assertEqual(node_names.phone_label("Alex Pixel Seven Pro Max", "a1b2c3"),
                         "Alex Pixel Seven \u00b7 a1b2c3")

    def test_a_blank_box_previews_as_the_id(self):
        self.assertEqual(node_names.phone_label("  ", "a1b2c3"), "a1b2c3")


class TrackerNameTest(unittest.TestCase):
    def test_one_word_then_trkr(self):
        self.assertEqual(node_names.tracker_name(["maple"]), "maple-trkr")

    def test_drawn_from_short_plain_words(self):
        for _ in range(300):
            word, suffix = node_names.tracker_name().rsplit("-", 1)
            self.assertEqual(suffix, "trkr")
            self.assertTrue(word.isalpha() and 3 <= len(word) <= 5, word)

    def test_it_fits_the_firmware_field(self):
        for _ in range(300):
            self.assertLessEqual(len(node_names.tracker_name().encode("utf-8")),
                                 node_names.MAX_TRACKER_NAME_BYTES)

    def test_names_vary(self):
        self.assertGreater(len({node_names.tracker_name() for _ in range(200)}), 50)


if __name__ == "__main__":
    unittest.main()
