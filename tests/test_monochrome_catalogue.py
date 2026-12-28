import unittest

from monochrome_catalogue import RULE_VERSION, classify, coverage, resolve_collection


class AuditedMonochromeCatalogueTests(unittest.TestCase):
    def test_exact_positive_pair(self):
        result = classify("Ice Cream", "Strawberry", "Coral Red")
        self.assertIs(result["is_monochrome"], True)
        self.assertEqual(result["analysis_source"], "audited_pair_catalogue")
        self.assertEqual(result["color_family"], "red")

    def test_known_model_wrong_backdrop_is_negative(self):
        result = classify("Cookie Heart", "Cheesecake", "Rosewood")
        self.assertIs(result["is_monochrome"], False)
        self.assertEqual(result["confidence"], "high")

    def test_known_model_and_approved_backdrop(self):
        result = classify("Light Sword", "Darksaber", "Onyx Black")
        self.assertIs(result["is_monochrome"], True)

    def test_unknown_model_is_not_guessed(self):
        result = classify("Ice Cream", "Brand New Unknown Model", "Coral Red")
        self.assertIsNone(result["is_monochrome"])
        self.assertEqual(result["confidence"], "none")

    def test_collection_title_with_number(self):
        self.assertEqual(resolve_collection("Ice Cream #175596"), "Ice Cream")

    def test_catalogue_coverage(self):
        result = coverage()
        self.assertEqual(result["models_analyzed"], 7940)
        self.assertEqual(result["backdrops_analyzed"], 80)
        self.assertEqual(result["pairs"], 28278)

    def test_rule_version(self):
        self.assertEqual(RULE_VERSION, "giftfinder-audited-pairs-2026-11-01")


if __name__ == "__main__":
    unittest.main()
