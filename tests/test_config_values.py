"""Settings must come back exactly as they were typed."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from config.manager import ConfigManager  # noqa: E402


class TestPercentSign(unittest.TestCase):
    """configparser gives "%" a meaning by default. Found 2026-12-14: a WiFi
    password with one read back as empty, a film with one could not be chosen."""

    def test_is_read_saved_and_updated_as_it_is(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "ksync.ini")
            Path(path).write_text("[KITCHENSYNC]\nrole = leader\nwifi_password = ab%cd\n")
            self.assertEqual(ConfigManager(path).get("wifi_password"), "ab%cd")

            ConfigManager(path).clean_and_save_config(path, {"video_file": "50% off.mp4"}, role="leader")
            saved = ConfigManager(path)
            self.assertEqual((saved.video_file, saved.get("wifi_password")), ("50% off.mp4", "ab%cd"))

            saved.update_local_config(path, {"video_file": "100%.mp4"})
            self.assertEqual(ConfigManager(path).video_file, "100%.mp4")


if __name__ == "__main__":
    unittest.main()
