# kSync Todo

Completed items are pruned — history lives in CHANGELOG.md and git log.
The active technical campaign is `.agents/skills/ksync-sub10ms-campaign`;
cleanup execution follows `docs/CLEANUP_REPORT.md`.

## Open

- [x] Merged `schedule-osc-timeline` into `main` (2026-12-15), and passed its
      boot test on a Pi 4: `pi4_1` became `ks-pi-2457`, ran `setup.sh`, rebooted
      and syncs within 4 ms of `ks-pc-dd99`. `main` is now the only branch; the
      January prototypes are kept as tags `archive/feature-gstreamer-player` and
      `archive/fix-offline-lan-ip`.
  - [ ] Boot splash on `ksync-pc1`: the owner runs `./setup.sh` there (needs their
        sudo password), then reboots with the TV on. Check: splash shows early (no
        long black), both displays fit, no text at the X handover, Esc still opens
        the GRUB menu. Read `journalctl -b -u kitchensync -u plymouth-quit`.
- [ ] A Pi 4 takes about 1.5 minutes to sync after kSync starts: it stays 0.3–0.5 s
      off at rate 1.0, then corrects to 4 ms in one step (`ks-pi-2457`,
      2026-12-15, after a reboot and after a restart). After a reboot it is also
      missing from the web page for about 2 minutes.
      Find out why it waits before correcting.
- [ ] Local content caching (`enable_caching` is a stub).
- [ ] Multi-channel MIDI improvements (feature dormant; see docs/MIDI_CONTROL.md).
- [ ] Bystander Status Overlay: visual status screen (IP, ID, status) for
      unconfigured nodes so setup never shows a black screen.
- [ ] Calibration wizard / per-device auto-transcode UI (deferred — see
      `.agents/skills/ksync-research-frontier` F2/F4).
- [ ] x86 mini PC (`ksync-pc1`, experimental; see `docs/INSTALLATION.md` → Mini PC):
  - [ ] Sync test against a Pi, using `logs/sync_deviation.csv` (no Pi was running on 2026-11-05).
  - [ ] Clean 4K60 playback:
    - Decode has headroom, so the loss is in the display path.
    - Things to try: the GPU perf level, a video-only native playbin (`flags=0x41`) with the VA path, and kSync's own sink bin, which hasn't been measured.
    - Test on a real 4K screen.
  - [ ] Leader hotspot on the Realtek RTL8821CE (it reports AP mode support, but hosting hasn't been tested).
  - [ ] USB provisioning (`ksync.ini` on a stick) via the new `/media/usb-*` auto-mount.
  - [ ] Several displays: 2×1080p works, mirrored or with a video each (2026-12-14). Untested: 3×1080p, 4K, displays of different resolutions, and a Pi with two.
- [ ] Screens on OTHER computers with a shorter video still repeat it until the main video starts over. On one computer they go black (`display_loop`). Needs a second computer to test.
- [ ] Network names (hostnames, `ksync-pc1`) don't follow the `ks-` screen names. setup.sh could set one from the same rule; the web UI can't (needs root).
- [ ] Bulbs (WiZ smart bulbs) layer, built 2026-12-15 and tried from a computer on two
      bulbs. Still to do: a show on a Pi leader with real bulbs, and a leader running
      its own kSync hotspot (the bulbs would have to join it). `docs/SMART_LIGHTS.md`.
- [ ] Subtitles need a proper font for every language a screen may show. Without
      one, the text is drawn as empty boxes and nothing reports it.
  - [ ] Chinese, Japanese and Korean: `fonts-noto-cjk` (setup.sh, about 90 MB).
        Subtitles ask for "Noto Sans CJK SC", so Japanese, Korean and Traditional
        Chinese are drawn with Simplified Chinese glyph shapes. Choose the font from
        the file's language code (JP, KR, TC/HK variants).
  - [ ] Arabic, Hebrew, Hindi, Thai and the other scripts in the controller's
        `LANGUAGE_WORDS`: probably `fonts-noto-core` (about 42 MB). Check that each
        draws on a Pi and on the mini PC, including right-to-left lines.
  - [ ] Install the fonts on every screen: `setup.sh` on each, or one `apt install`.
        `ks-pi-2457` and `ks-pc-dd99` have `NotoSansCJK-Bold.ttc` copied into
        `~/.local/share/fonts` as a stopgap (2026-12-15). Remove it once
        `fonts-noto-cjk` is installed.
  - [ ] A screen should say when it lacks a font for the chosen subtitles, in its
        log and in the web UI, rather than draw boxes.
- [ ] gst-python 1.26 (Pi OS, Debian 13) returns a wrapper from `caps.get_structure()`
      that has no `get_name()` until it is entered (seen on `ks-pi-2457`, 2026-12-15).
      `_discover_active_decoder` (`gst_driver.py`) therefore never finds the decoder and
      quietly reports the last candidate, and `file_manager.py`'s Discoverer check fails
      into its gst-discoverer and ffprobe fallbacks. Read both the way
      `src/subtitles/overlay.py` `frame_size()` does.
- [ ] DMX: ENTTEC DMX USB Pro verified live on `ks-pc-dd99` with a Stairville Wild Wash 132 LED (`6ch` mode, 2026-12-15); Art-Net still needs verification against a real Art-Net box. Generic Open DMX (unbuffered FTDI) sticks are not supported.
- [ ] MIDI: only the Arduino box is supported, and it ignores control changes. A normal USB MIDI interface would need `python-rtmidi` and a choice of port.
  - [ ] PCs have no device tree, so `pi_model` is empty. The web UI shows no model, and auto-transcode falls back to HEVC, which is fine on AMD. The proper fix is ROADMAP A0 (`platform` + `decode_profile`).
