import unittest

from monochrome_rules import (
    MONO_RULE_VERSION,
    score_area_similarity,
)


def features(matched, neutral=0, mismatched=0):
    """Build deterministic pixel-feature arrays for a known area mix."""
    delta_e = [35.0] * matched + [30.0] * neutral + [60.0] * mismatched
    hue = [0.06] * matched + [0.20] * neutral + [0.16] * mismatched
    object_c = [40.0] * matched + [8.0] * neutral + [55.0] * mismatched
    background_c = [38.0] * (matched + neutral + mismatched)
    return score_area_similarity(delta_e, hue, object_c, background_c)


class MonochromeAreaRuleTests(unittest.TestCase):
    def test_rule_version_is_explicit(self):
        self.assertEqual(MONO_RULE_VERSION, "area-lab-v2")

    def test_majority_matching_area_passes_with_small_accents(self):
        result = features(matched=60, neutral=15, mismatched=25)
        self.assertTrue(result["is_monochrome"])
        self.assertGreaterEqual(result["score"], 0.52)

    def test_green_on_green_style_match_passes(self):
        result = features(matched=78, neutral=2, mismatched=20)
        self.assertTrue(result["is_monochrome"])

    def test_minor_matching_area_does_not_pass(self):
        result = features(matched=22, neutral=0, mismatched=78)
        self.assertFalse(result["is_monochrome"])
        self.assertLessEqual(result["score"], 0.30)

    def test_neutral_handle_is_a_small_accent_not_a_colour_match(self):
        result = features(matched=48, neutral=40, mismatched=12)
        self.assertTrue(result["is_monochrome"])
        self.assertEqual(result["neutral_accent_ratio"], 0.40)
        self.assertAlmostEqual(result["score"], 0.58)

    def test_borderline_area_is_unknown(self):
        result = features(matched=40, neutral=0, mismatched=60)
        self.assertIsNone(result["is_monochrome"])

    def test_mismatched_feature_array_lengths_fail_loudly(self):
        with self.assertRaises(ValueError):
            score_area_similarity([1.0], [0.1, 0.2], [30.0], [30.0])


if __name__ == "__main__":
    unittest.main()
