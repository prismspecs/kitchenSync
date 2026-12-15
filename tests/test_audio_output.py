import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from video.audio_output import pick_alsa_device, unmute_hdmi


def dev(card, device, hdmi, monitor=None):
    return {"card": card, "device": device, "hdmi": hdmi, "monitor": monitor}


DEVICES = [
    dev(0, 3, True),
    dev(0, 7, True, "GRUNDIG TV"),
    dev(0, 8, True),
    dev(0, 9, True, "SyncMaster"),
    dev(1, 0, False),
]


class PickAlsaDeviceTests(unittest.TestCase):
    def test_tv_matched_by_name_among_two_monitors(self):
        self.assertEqual(pick_alsa_device("hdmi", "GRUNDIG TV", DEVICES), "plughw:0,7")
        self.assertEqual(pick_alsa_device("hdmi", " syncmaster ", DEVICES), "plughw:0,9")

    def test_falls_back_to_first_connected_hdmi(self):
        self.assertEqual(pick_alsa_device("hdmi", "Other", DEVICES), "plughw:0,7")
        self.assertEqual(pick_alsa_device("hdmi", None, DEVICES), "plughw:0,7")

    def test_headphone(self):
        self.assertEqual(pick_alsa_device("headphone", "GRUNDIG TV", DEVICES), "plughw:1,0")

    def test_headphone_without_analog_device(self):
        self.assertIsNone(pick_alsa_device("headphone", None, DEVICES[:4]))

    def test_nothing_connected(self):
        empty = [dev(0, 3, True), dev(0, 8, True)]
        self.assertIsNone(pick_alsa_device("hdmi", "GRUNDIG TV", empty))
        self.assertIsNone(pick_alsa_device("hdmi", None, []))

    def test_unknown_value_is_hdmi(self):
        self.assertEqual(pick_alsa_device("bluetooth", "SyncMaster", DEVICES), "plughw:0,9")



class UnmuteHdmiTests(unittest.TestCase):
    def test_a_missing_card_changes_nothing_and_does_not_raise(self):
        self.assertEqual(unmute_hdmi(99), 0)


if __name__ == "__main__":
    unittest.main()
