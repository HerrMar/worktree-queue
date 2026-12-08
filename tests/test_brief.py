import unittest

import helpers  # noqa: F401  (puts the package on sys.path)

from wtq.brief import BriefError, parse

VALID = """\
verify: python -m unittest -q
owns:
  - src/greet.py
  - tests/**

## Problem
Greeting is missing.

## Expected outcome
greet() returns a greeting.

## Definition of done
The unit tests pass.
"""


class BriefTest(unittest.TestCase):
    def test_valid_brief(self):
        brief = parse(VALID, "add-greeting")
        self.assertEqual(brief.id, "add-greeting")
        self.assertEqual(brief.owns, ["src/greet.py", "tests/**"])
        self.assertEqual(brief.verify, "python -m unittest -q")

    def test_errors_name_the_problem(self):
        cases = {
            VALID.replace("owns:", "own:"): "unknown field 'own'",
            VALID.replace("## Definition of done", "## Notes"): "'## Definition of done'",
            VALID.replace("tests/**", "../outside"): "contains '..'",
            "verify: true\nowns:\n## Problem\nx\n": "'owns:' must list",
        }
        for text, expected in cases.items():
            with self.assertRaises(BriefError) as caught:
                parse(text, "t")
            self.assertIn(expected, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
