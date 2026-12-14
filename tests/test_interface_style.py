"""Looks the owner has banned from everything kSync shows ("never ever do it again").

The list and the reasons are in .agents/skills/ksync-interface-design, "Never".
If this fails, change the design, not the test.
"""

import re
import unittest
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "remote" / "templates"

BANNED = {
    "coloured stripe on one side of a box": (
        r"border-(?:left|right|inline-start|inline-end)(?:-width)?\s*:\s*(?:[2-9]|\d\d+)(?:\.\d+)?px"
        r"|border-(?:left|right|inline-start|inline-end)-color\s*:"
        r"|box-shadow\s*:[^;]*inset\s+-?(?:[2-9]|\d\d+)px\s+0(?:px)?\s"
    ),
    "capital-letter labels": r"text-transform\s*:\s*uppercase",
    "gradient text": r"background-clip\s*:\s*text",
    "eyebrow line above a heading": r"\.eyebrow\b|class=\"eyebrow",
}


def banned_looks(text):
    return [name for name, pattern in BANNED.items() if re.search(pattern, text)]


class TestInterfaceStyle(unittest.TestCase):
    def test_banned_looks_stay_out(self):
        files = [path for path in TEMPLATES.rglob("*") if path.suffix in (".html", ".css", ".js")]
        self.assertIn("timeline.css", [path.name for path in files])
        # Not a page, but the same eyes see it. It is absent on a device.
        client_sheet = TEMPLATES.parents[2] / "docs" / "ksync-client-sheet.css"
        files += [client_sheet] if client_sheet.exists() else []
        for path in files:
            with self.subTest(path=path.name):
                self.assertEqual(banned_looks(path.read_text(encoding="utf-8")), [])

    def test_the_check_recognises_the_stripe(self):
        for css in (
            "border-left: 3px solid var(--green);",
            "border-left-color: red;",
            "border-inline-start: 4px solid;",
            "box-shadow: inset 3px 0 0 var(--accent);",
        ):
            self.assertIn("coloured stripe on one side of a box", banned_looks(css), css)
        # A thin divider between two panes is fine.
        self.assertEqual(banned_looks("border-right: 1px solid var(--line);"), [])


if __name__ == "__main__":
    unittest.main()
