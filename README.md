# kSync

kSync is a Raspberry Pi video-sync system for synchronized playback and protocol output (MIDI, OSC, DMX) across leader and collaborator nodes.

> **Start here:** [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md) — architecture, how both sync modes work, network/port reference, config deployment model, and a diagnostics runbook.

The active stack is:
- **GStreamer** for high-performance video playback
- **Openbox/X11** for the display session
- **UDP Broadcast** for time sync and cluster control
- **USB-driven** configuration and media discovery
- **MIDI/OSC** synchronized protocol output

## Current Project Structure

- `kitchensync.py`: Main boot-time entry point (handles USB mounting and role detection).
- `leader.py`: Leader runtime (broadcasts time, manages schedule).
- `collaborator.py`: Collaborator runtime (receives sync, adjusts playback speed).
- `setup.sh`: Node setup and provisioning script (Raspberry Pi OS; x86 Debian 13 experimental).
- `src/`: Core implementation modules (networking, video, protocols, etc.).
- `src/remote/`: Web-based remote controller and schedule editor.
- `docs/`: Detailed guides for installation, testing, and MIDI control.
- `arduino/`: Firmware for Arduino-based MIDI relay control.
- `.agents/skills/`: The project skill library (start with `ksync-architecture-contract`).

## Quick Start

### 1. Installation
```bash
git clone https://github.com/prismspecs/kitchenSync.git
cd kitchenSync
./setup.sh
sudo reboot
```

After reboot, the `kitchensync.service` launches `kitchensync.py`, which detects USB configuration and starts either `leader.py` or `collaborator.py`.

### 2. Manual Execution (For Debugging)

If you are testing from SSH or a text console, ensure the local X session is running:
```bash
./tools/start_x.sh
```

**Run Leader:**
```bash
./.venv/bin/python3 leader.py --config ksync_webui.ini --debug
```

**Run Collaborator:**
```bash
DISPLAY=:0 ./.venv/bin/python3 collaborator.py --config collaborator_config.ini --debug
```

**Run Remote Controller:**
```bash
./.venv/bin/python3 src/remote/controller.py
```
Available at `http://localhost:8080`, and for other devices once a password is set (see
Remote Control below).

## Documentation

- [Installation Guide](docs/INSTALLATION.md) - OS setup and provisioning.
- [WiFi Provisioning](docs/WIFI_PROVISIONING.md) - How devices get on a network with zero configuration (leader-hosted kSync network, optional venue WiFi).
- [Testing Guide](docs/TESTING.md) - Manual and automated testing procedures.
- [MIDI Control Guide](docs/MIDI_CONTROL.md) - Using MIDI for relay and show control.
- [Project Roadmap](ROADMAP.md) - Future enhancements and architecture goals.

## USB Drive Layout

The system is designed for "plug-and-play" operation using USB drives.

**Leader USB:**
```text
kitchensync.ini
test_video.mp4
schedule.json # optional, needed for sending MIDI, DMX, (etc.) data
desktop-background.png   # optional, replaces the kSync idle screen
```

**Collaborator USB:**
```text
kitchensync.ini
collaborator_video.mp4   # can be different from leader
```

Example `kitchensync.ini`:
```ini
[KITCHENSYNC]
is_leader = true
device_id = ks-lobby
debug = false
video_file = test_video.mp4
video_driver = gst
```

## Connecting the Devices (Network)

kSync nodes only need to reach **each other** — video plays from local
storage and only small sync packets cross the network. Three options, best
first:

1. **Ethernet** — wire every Pi into one router/switch. Nothing to configure.
2. **kSync private WiFi (automatic)** — with no ethernet and no known WiFi,
   the leader hosts its own network (`kSync-<cluster_name>`, password
   `kitchensync`) and collaborators find and join it by themselves. A
   10-channel installation syncs wirelessly with zero setup.
3. **Venue WiFi (optional)** — join the `kSync-...` network with a phone; a
   setup page opens automatically (or visit `http://10.42.0.1`). Pick the
   venue network, type its password once, and every device switches together.
   If the venue WiFi ever stops working, the devices return to their private
   network on their own.

The one-line version for exhibition manuals: *plug everything in — it syncs
by itself. To put it on your WiFi, join the kSync network with your phone
and type the password once.*

Details, config keys, and troubleshooting: [docs/WIFI_PROVISIONING.md](docs/WIFI_PROVISIONING.md).

## Remote Control & Monitoring

kSync includes a web-based remote controller for cluster management:

```bash
python3 src/remote/controller.py
```
Open `http://localhost:8080` on that computer. To use a phone or another computer,
set a password there first: **Password** in the top bar, or
`python3 src/remote/controller.py --set-password`. Then open `http://<its-ip>:8080`.

The landing page is a device grid with live video thumbnails (status, role,
latency, current video). Clicking a device opens its media sidebar, where its
current selection, available files, Load controls, and upload progress live;
`Settings →` opens the per-device Configuration / Media / Logs view. Remote
uploads are transcoded for the target device and then transferred. The original
interface is still available at `/classic`;
cluster transport and fleet update remain there. The controller uses only the
Python standard library, so it can also run on a laptop on the same LAN
(discovery is layer-2 broadcast; there is no authentication).

### Subtitles

A video's subtitles are `.srt` files next to it, named `<video stem>.<language>.srt`
(for example `noodles.de.srt`). The web UI sends them to the screens, and each
screen draws them over the video, in sync. **Subtitles** switches turn them on and
off without restarting anything. Each display's language is chosen in the screen's
settings. Screens need the `fonts-noto-cjk` package (in `setup.sh`) for Chinese.

To make an English (or whatever is spoken) `.srt` with Whisper, use **Transcribe**
on a video in Advanced mode. It runs on the computer running the web UI and needs
a one-time setup there:

```bash
tools/setup_whisper.sh   # needs uv; about 4 GB with an NVIDIA GPU, less without
```

A 2.5-minute video takes about 7 seconds on an NVIDIA GPU (RTX 2080). Without one it
runs on the CPU: 95 seconds on a 24-core desktop, longer on smaller machines.

## Hardware Acceleration (Pi 5)

kSync prefers hardware-accelerated GStreamer sinks:
- **X11/Openbox**: `glimagesink`
- **KMS/DRM**: `kmssink`

To verify HEVC hardware decoding on a Pi 5:
```bash
DISPLAY=:0 python3 tools/verify_gst_hwaccel.py --video videos/bbb_1080p_24fps_hevc.mp4 --json
```

Successful decode signal: `"active_decoder": "v4l2slh265dec"`

## Looping Behavior

Leader and collaborator both loop locally inside the GStreamer driver when they receive EOS. At the loop seam, raw positions can briefly jump from `duration` back to `0`, so sync logic must treat that boundary as wrapped time rather than linear drift.

Current behavior:
- The Gst driver resets its cached position to `0` before issuing the EOS loop seek so leader broadcasts do not keep advertising a stale tail-frame timestamp.
- The collaborator normalizes loop-boundary drift against video duration, which prevents false multi-second deviation spikes and unnecessary hard seeks immediately after looping.

## Testing

Run the automated test suite:
```bash
python3 -m unittest tests/test_core.py
python3 -m unittest tests/test_networking.py
python3 -m unittest tests/test_sync_regressions.py
pytest tests/test_sync_regressions.py tests/test_sync_simulation.py
```

If you need a sample file for manual testing, download a test video into `videos/`:
```bash
mkdir -p videos
wget -O videos/bbb_1080p_24fps_h264.mov https://download.blender.org/peach/bigbuckbunny_movies/big_buck_bunny_1080p_h264.mov
```

For distributed manual testing, use the commands in [docs/TESTING.md](docs/TESTING.md).
