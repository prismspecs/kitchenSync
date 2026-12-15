"""Choose the ALSA device for the sound on a PC: the HDMI of the main display, or the headphone jack."""

import ctypes
import ctypes.util
import glob
import re
from typing import Dict, List, Optional

ASOUND_DIR = "/proc/asound"
IFACE_PCM = 3


def list_playback_devices() -> List[Dict]:
    """Every playback device: {card, device, hdmi, monitor}. hdmi means it has an ELD
    control; monitor is the name the connected display reports, or None. Never raises."""
    devices: List[Dict] = []
    try:
        asound = ctypes.CDLL(ctypes.util.find_library("asound") or "libasound.so.2")
        asound.snd_ctl_elem_value_get_bytes.restype = ctypes.c_void_p
        card_dirs = sorted(glob.glob(f"{ASOUND_DIR}/card[0-9]*"))
    except Exception:
        return devices
    for card_dir in card_dirs:
        try:
            card = int(card_dir.rsplit("card", 1)[1])
            handle = ctypes.c_void_p()
            if asound.snd_ctl_open(ctypes.byref(handle), f"hw:{card}".encode(), 0) < 0:
                continue
            try:
                for pcm_dir in sorted(glob.glob(f"{card_dir}/pcm*p")):
                    device = int(re.search(r"pcm(\d+)p", pcm_dir).group(1))
                    devices.append(_read_device(asound, handle, card, device))
            finally:
                asound.snd_ctl_close(handle)
        except Exception:
            continue
    return devices


def _read_device(asound, handle, card: int, device: int) -> Dict:
    record = {"card": card, "device": device, "hdmi": False, "monitor": None}
    value = ctypes.c_void_p()
    if asound.snd_ctl_elem_value_malloc(ctypes.byref(value)) < 0:
        return record
    try:
        asound.snd_ctl_elem_value_set_interface(value, IFACE_PCM)
        asound.snd_ctl_elem_value_set_device(value, device)
        asound.snd_ctl_elem_value_set_name(value, b"ELD")
        if asound.snd_ctl_elem_read(handle, value) >= 0:
            eld = ctypes.string_at(asound.snd_ctl_elem_value_get_bytes(value), 128)
            length = eld[4] & 0x1F
            record["hdmi"] = True
            record["monitor"] = eld[20:20 + length].decode(errors="replace").strip() or None
    finally:
        asound.snd_ctl_elem_value_free(value)
    return record


def unmute_hdmi(card: int) -> int:
    """Turn on every "IEC958 Playback Switch" of a card. An HDMI output starts muted at
    boot, and a mini PC has no sound server or alsactl to turn it on. Returns how many
    were set. Never raises."""
    count = 0
    try:
        asound = ctypes.CDLL(ctypes.util.find_library("asound") or "libasound.so.2")
        asound.snd_ctl_elem_id_get_name.restype = ctypes.c_char_p
        handle = ctypes.c_void_p()
        if asound.snd_ctl_open(ctypes.byref(handle), f"hw:{int(card)}".encode(), 0) < 0:
            return 0
        listing, elem, value = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            asound.snd_ctl_elem_list_malloc(ctypes.byref(listing))
            asound.snd_ctl_elem_id_malloc(ctypes.byref(elem))
            asound.snd_ctl_elem_value_malloc(ctypes.byref(value))
            asound.snd_ctl_elem_list(handle, listing)
            total = asound.snd_ctl_elem_list_get_count(listing)
            asound.snd_ctl_elem_list_alloc_space(listing, total)
            asound.snd_ctl_elem_list(handle, listing)
            for index in range(total):
                asound.snd_ctl_elem_list_get_id(listing, index, elem)
                if asound.snd_ctl_elem_id_get_name(elem) != b"IEC958 Playback Switch":
                    continue
                asound.snd_ctl_elem_value_set_id(value, elem)
                asound.snd_ctl_elem_value_set_boolean(value, 0, 1)
                if asound.snd_ctl_elem_write(handle, value) >= 0:
                    count += 1
        finally:
            if listing:
                asound.snd_ctl_elem_list_free_space(listing)
                asound.snd_ctl_elem_list_free(listing)
            if elem:
                asound.snd_ctl_elem_id_free(elem)
            if value:
                asound.snd_ctl_elem_value_free(value)
            asound.snd_ctl_close(handle)
    except Exception:
        pass
    return count


def pick_alsa_device(audio_output: str, monitor_name: Optional[str], devices: Optional[List[Dict]] = None) -> Optional[str]:
    """The ALSA device for the setting, e.g. "plughw:0,7", or None. Never raises."""
    try:
        if devices is None:
            devices = list_playback_devices()
        if str(audio_output or "").strip().lower() == "headphone":
            chosen = next((d for d in devices if not d.get("hdmi")), None)
        else:
            hdmi = [d for d in devices if d.get("hdmi")]
            wanted = (monitor_name or "").strip().lower()
            chosen = None
            if wanted:
                chosen = next((d for d in hdmi if (d.get("monitor") or "").strip().lower() == wanted), None)
            if chosen is None:
                chosen = next((d for d in hdmi if d.get("monitor")), None)
        if chosen is None:
            return None
        return f"plughw:{chosen['card']},{chosen['device']}"
    except Exception:
        return None
