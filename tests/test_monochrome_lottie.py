import unittest

from monochrome_lottie import (
    MONO_LOTTIE_VERSION,
    compare_dominant_colors,
    extract_background_rgb,
    remove_non_gift_layers,
)


class LottieMonochromeTests(unittest.TestCase):
    def sample(self):
        return {
            "v": "5.7.4",
            "layers": [
                {
                    "nm": "Background",
                    "shapes": [{
                        "ty": "gf",
                        "g": {"k": {"k": [0, 0.8, 0.2, 0.1, 1, 0.8, 0.2, 0.1]}},
                    }],
                },
                {"nm": "Pattern", "ty": 4},
                {"nm": "Color Icon", "ty": 4},
                {"nm": "Gift Model", "ty": 4},
            ],
        }

    def test_extract_exact_background_gradient_color(self):
        self.assertEqual(extract_background_rgb(self.sample()), (204, 51, 26))

    def test_remove_background_pattern_and_icon_without_mutating_source(self):
        source = self.sample()
        cleaned = remove_non_gift_layers(source)
        self.assertEqual([layer["nm"] for layer in cleaned["layers"]], ["Gift Model"])
        self.assertEqual(len(source["layers"]), 4)

    def test_same_color_scores_as_monochrome(self):
        result = compare_dominant_colors((180, 55, 35), (185, 58, 38))
        self.assertTrue(result["is_monochrome"])
        self.assertGreaterEqual(result["score"], 80)

    def test_different_hue_is_rejected(self):
        result = compare_dominant_colors((180, 55, 35), (35, 90, 180))
        self.assertFalse(result["is_monochrome"])
        self.assertLessEqual(result["score"], 62)

    def test_rule_version_is_explicit(self):
        self.assertEqual(MONO_LOTTIE_VERSION, "fragment-lottie-dominant-v1")


if __name__ == "__main__":
    unittest.main()
