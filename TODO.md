# kSync Todo

Completed items are pruned — history lives in CHANGELOG.md and git log.
The active technical campaign is `.agents/skills/ksync-sub10ms-campaign`;
cleanup execution follows `docs/CLEANUP_REPORT.md`.

## Open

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
- [ ] DMX: try with a real Art-Net box and lamp. USB DMX sticks are not supported, and `find_serial_port` would take one for the MIDI box.
- [ ] MIDI: only the Arduino box is supported, and it ignores control changes. A normal USB MIDI interface would need `python-rtmidi` and a choice of port.
  - [ ] PCs have no device tree, so `pi_model` is empty. The web UI shows no model, and auto-transcode falls back to HEVC, which is fine on AMD. The proper fix is ROADMAP A0 (`platform` + `decode_profile`).
