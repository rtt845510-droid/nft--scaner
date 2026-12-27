from __future__ import annotations

import base64
import unittest
from pathlib import Path

from monochrome_image import MONO_RULE_VERSION, analyze_image_monochrome

FIXTURE_FILE = Path(__file__).with_name("monochrome_image_fixtures.b64")
FIXTURE_DIR = Path(__file__).with_name("fixtures")
EXPECTED = {
    "cookie_heart_112970": False,
    "lolpop_146940": True,
}


class MonochromeImageRegressionTests(unittest.TestCase):
    def test_rule_version(self):
        self.assertEqual(MONO_RULE_VERSION, "area-lab-v2")

    def test_user_portal_examples(self):
        fixtures = {}
        for line in FIXTURE_FILE.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            name, encoded = line.split("=", 1)
            fixtures[name] = base64.b64decode(encoded)
        for fixture_path in FIXTURE_DIR.glob("*.b64"):
            fixtures[fixture_path.stem] = base64.b64decode(
                fixture_path.read_text(encoding="ascii").strip()
            )

        self.assertEqual(set(fixtures), set(EXPECTED))
        for name, expected in EXPECTED.items():
            with self.subTest(gift=name):
                result = analyze_image_monochrome(fixtures[name])
                self.assertIs(
                    result.get("is_monochrome"),
                    expected,
                    msg=(
                        f"{name}: got={result.get('is_monochrome')}, "
                        f"score={result.get('score')}, "
                        f"confidence={result.get('confidence')}, "
                        f"reason={result.get('reason')}"
                    ),
                )


if __name__ == "__main__":
    unittest.main()
