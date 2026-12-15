# Changelog

## [Unreleased]

### Fix: Screens with a Display Showed No Video After the Subtitles Update (2026-12-15)

- **The GL video sink took text instead of video** (`gst_driver.py`). It was built with "ghost the unlinked pad", and the subtitle overlay's text input, left unlinked, became the bin's input. playbin then found no decoder that fitted, and a Pi 4 fell back to `fakesink`, so it played to nothing. The input is now named and ghosted by hand. `tests/test_gst_sink.py` builds the real sinks in a fresh Python and checks that video reaches the overlay; the earlier tests replaced GStreamer and could not see this.
- **Subtitles failed on gst-python 1.26** (Pi OS and Debian 13; `src/subtitles/overlay.py`). There `get_structure()` returns a wrapper that must be entered before it can be read, so the overlay raised when it read the frame size. `frame_size()` reads both forms. Tests: `tests/test_subtitles_srt.py`.
- **Tried on two screens:** `ks-pi-2457` (Pi 4, one display) and `ks-pc-dd99` (mini PC, two displays), with the `noodles` triptych. German was shown on one display and Chinese on the others, and switched on and off live with no restart. Chinese was drawn as real characters once a CJK font was present. CPU was 62-69% of one core on the Pi 4 and 64-67% on the mini PC, with subtitles on or off, as on the code before. The Pi 4's median drift from the leader was 1-4 ms with subtitles off and 3-4 ms with them on (1.9 ms before the update), with no hard seeks. A longer run would show whether the overlay adds a millisecond.

### Subtitles: Whisper, Rendering on the Screens, and Web UI Controls (2026-12-15)

- **Subtitles can be made, sent and shown.** `src/subtitles/transcribe.py` runs Whisper (installed into a venv by `tools/setup_whisper.sh`) on a video and writes `<video>.<language>.srt` beside it, reporting progress as JSON lines. Screens draw the file over the video (`src/video/subtitle_control.py`, `gst_driver.py`, `displays_driver.py`; parsing in `src/subtitles/`), per display for screens with a video each. The config keys are `subtitles_on`, `subtitle_file` and `display_subtitles`; an update holding only those keys applies live, with no restart, and any other key still restarts the screen.
- **The controller keeps this computer's subtitle files** (`src/remote/controller.py`): `.srt` names are accepted by download, upload and receive with the same path checks as videos, listed in the polled state with their video and language words, and sent to the screens when made, added, or when a video is synced. A screen that finishes downloading one applies it at once (`leader.py`, `collaborator.py`). `/api/subtitles/save`, `/api/subtitles/all` and `/api/subtitles/transcribe` take the new controls; screens that report no `subtitles_on` field are never sent subtitle keys, as an older kSync would restart. One transcription runs at a time; `KSYNC_WHISPER_PYTHON` names another interpreter.
- **Web UI** (`index.html`, `app.js`, `subtitles.js` new, `app.css`): a Subtitles switch for all screens in the playback bar and one on each tile; a Subtitles group in each screen's Settings with a choice per display, applied at once; on the Videos panel, Advanced only, each video's subtitle languages and Transcribe; "Add a video" also takes `.srt`. Recorded in `ksync-interface-design`.
- Tests: `tests/test_subtitles_controller.py`, `tests/test_web_ui_js.py`, `tests/test_subtitles_srt.py`, `tests/test_subtitles_transcribe.py`, `tests/test_login.py`.

### Fixed: Main-Grid Video Clips Stuttering & Timeline Display Picker (2026-12-15)

- **Live video previews on the main grid stuttered and flashed back to thumbnails** on high-bitrate videos (`live.js`). Every animation frame hard-seeked whenever playback lagged more than `0.25 s` (faster than a 30–43 Mbps MP4 seek finishes, creating a seek loop), hid canvases during `readyState` seek dips, kept non-wallpaper `<video>` elements detached from the DOM, and redrew full-resolution canvases every frame. `live.js` (and `timeline.js` live-follow) now catch up smoothly via `playbackRate` nudging with a `3 s` hard-seek cooldown, retain the last painted frame across brief seeks, keep off-wallpaper `<video>` elements in an offscreen `.live-deck`, and skip redundant canvas blits.
- **The timeline editor (`#/schedule`) now lists displays instead of devices** on the left-hand side (`timeline.js`, `displays.js`, `timeline.css`). Each display shows its monitor name and screen name underneath, so selecting a secondary display on a multi-display device switches the preview video, poster, title, and Advanced `Output` / `File` facts to that display.
- Code: `src/remote/templates/static/js/live.js`, `displays.js`, `timeline.js`, `src/remote/templates/static/css/app.css`, `timeline.css`. Tests: `tests/test_web_ui_js.py`.

### Fixed: The Sync Record Filled a Pi's Card (2026-12-15)

- **`logs/sync_deviation.csv` grew without end**, a row per sync tick, about 17 MB an hour of playing. On a Pi it had reached 237 MB of a card with 1.1 GB free. Past 20 MB it now moves to `sync_deviation.1.csv`, replacing the older part, and starts again, so the two files hold the newest 70-140 minutes and never more than 40 MB. A record already past the limit is moved aside when the player starts, and is gone at the next rollover.
- Code: `collaborator.py`. Tests: `tests/test_sync_simulation.py`.

### Fixed: A Video Sent to a Screen Arrived Scrambled (2026-12-15)

- **Every screen fetched a sent video twice at once.** The controller sends each command twice, straight to the screen and as a broadcast, and neither the leader nor a collaborator ignored the repeat. When the second download started after the first had written something, it asked only for the rest and appended it while the first kept writing: two videos sent to the mini PC came out 0.6 MB and 140 MB too long and would not play right. Whether it happened was down to timing; a Pi got lucky the same afternoon. A screen now fetches a file once and drops a repeat that arrives while it runs. The same holds for "Copy it from <screen>", whose repeat the controller refused but which still read the file twice.
- Code: `src/networking/transfers.py` (new), `leader.py`, `collaborator.py`, `src/networking/media_send.py`. Tests: `tests/test_transfers.py`.

### USB DMX (ENTTEC DMX USB Pro) (2026-12-15)

- **kSync now drives a plugged-in USB DMX box** (ENTTEC DMX USB Pro / DMXking ultraDMX protocol over `/dev/serial/by-id/`) alongside Art-Net on the network. Cues with an empty box address on universe 0 write ENTTEC Pro DMX frames at 57600 baud (repeating every second and at 40 Hz during fades), while cues naming an IP address or another universe stay on Art-Net only.
- **MIDI no longer grabs the USB DMX port.** `find_serial_port()` skips `/dev/ttyUSB*` paths owned by USB DMX boxes, and `setup.sh` adds the user to `dialout` so the serial port can be opened without `sudo`.
- **Settings and "Try it now" report the USB box** (e.g. "USB box plugged in" in Cue outputs, and a clear `dialout` permission error if the box cannot be opened).
- **Verified live on hardware (2026-12-15):** tested on `ks-pc-dd99` with an ENTTEC DMX USB Pro (`EN243943`) driving a Stairville Wild Wash 132 LED in `6ch` mode (DMX address `200`).
- Code: `src/protocols/dmx_handler.py`, `src/protocols/midi_handler.py`, `leader.py`, `setup.sh`, `static/js/app.js`, `cues.js`. Tests: `tests/test_protocol_schedule.py`, `tests/test_leader_transport.py`.

### Copy a Video From a Screen to This Computer (2026-12-15)

- **"No picture" and "No preview" now have a button, "Copy it from <screen>".** It asks a screen that has the video to send it to this computer's media folder, and the page shows "Copying from <screen>: 42%". It is a button and not automatic because videos are 400-600 MB and this computer's disk may be nearly full: it refuses, in words, when less than the video plus 1 GB is free, when this computer already has it, or when a copy is already running.
- The screen sends the file with `file_send_request` (new UDP command, `src/networking/media_send.py`, handled in `leader.py` and `collaborator.py`, which only send a video found by exact name in their own list). The controller takes it at `PUT /api/media/receive`, open only to a signed 12 h link and only while a copy of that name is waiting. It writes `.<name>.part` and renames it when every byte arrived; a short copy leaves nothing behind. A screen that never starts (an older kSync) turns into an error after 30 s. `/api/state` has a new `fetch_jobs`.
- Code: `src/remote/controller.py`, `src/networking/media_send.py`, `leader.py`, `collaborator.py`, `static/js/app.js`, `timeline.js`, `app.css`, `timeline.css`. Tests: `tests/test_media_fetch.py`.

### Fixed: Videos Added After Startup Were Missing (2026-12-15)

- **The list of videos was read once, at startup**, and again only after an upload or a conversion. A video copied into `media/` by other means stayed unknown, so the timeline said "No picture: this computer has no copy of the video" while it had one. The list now looks at the media folders every 10 seconds and reads them again when a video arrived, went or changed.

### Fixed: Sound on a Mini PC (2026-12-15)

- **A mini PC never played sound.** With no sound server, GStreamer's automatic choice opens the first device of the first sound card, which on an AMD mini PC does not exist (its HDMI outputs are devices 3, 7, 8 and 9). "Sound comes out of" was saved but nothing read it. The player now asks each HDMI output which monitor hangs on it (the ELD the monitor sends back) and plays the main video's sound on the main display's HDMI. "Headphone" picks the analog jack. If none is found, it does what it did before. A Raspberry Pi is not touched. New: `src/video/audio_output.py`.
- **The HDMI outputs also start muted.** The kernel turns every HDMI output's "IEC958 Playback Switch" off at boot, and a mini PC has neither a sound server nor `alsactl` to turn it on, so the sound reached the TV's socket and stopped. The player now turns those switches on when it sends sound to HDMI.

### Fixed: Sync Ticks on a Network Without Internet (2026-12-15)

- **The leader found its broadcast address by asking for a route to 8.8.8.8** and guessed a /24 network from it. On a network with no internet, such as the leader's own hotspot, there is no such route, and it fell back to 255.255.255.255. It now reads the subnet's own broadcast address from `ip`, right for any netmask; the route only chooses between two networks (WiFi and cable). Brought over from the `fix-offline-lan-ip` branch (January 2026), which never reached `main`.

### Fixed: setup.sh Installs iptables on a Pi Too (2026-12-15)

- **A Pi leader's hotspot never sent phones to the setup page.** The redirect (port 80 to the portal on 8081) is an `iptables` rule that `setup.sh` writes on every platform, but it installed `iptables` only on PCs, and Raspberry Pi OS 13 does not ship it. Found on `ks-pi-2457`, a Pi 4 on Raspberry Pi OS 13. `iptables` is now in the common package list.

### Fixed: Dropping a Video on a Screen's Page (2026-12-15)

- **Dropping a video on "Drop a video here" did nothing**, and had never worked: the page looked for the screen's name on the wrong attribute, found none, and stopped without a word. "Choose a file" was not affected. One line in `static/js/app.js`.

### Bulbs: WiZ Smart Bulbs as a Timeline Layer (2026-12-15)

- **A fourth kind of layer, Bulbs**, beside OSC, MIDI and DMX, for WiZ Wi-Fi bulbs. A cue sets a colour, a white (Candle to Cool, 2200–6500 K), one of WiZ's 32 scenes, or Off, with a brightness and a fade. Off keeps the colour, so the next cue can fade up from it. Only the leader sends, as with OSC and DMX.
- **The layer finds the bulbs itself.** Tick the ones it controls, or none for every bulb found. **Blink** flashes one so you can see which it is. Bulbs are named by their MAC address ("Bulb D128"), never by IP address, and looked up again by broadcast when the schedule loads, at Play and every 30 seconds.
- **Fades are sent by kSync** at 20 steps a second, since the bulbs have no fade of their own: colours mix as RGB, whites by kelvin, and a scene fades only its brightness.
- **"Try it now" says what the bulbs answered:** "Both bulbs answered.", which bulb did not, or that the bulbs refuse commands until **Allow all controls** is on in the WiZ app.
- Tried from a computer on two bulbs: colour, fade, scene, dimming a scene, fade to off, blink. Every command was answered in 0.03–0.13 s. Not yet run on a Pi leader during a show.
- `schedule.json` cues with `"protocol": "wiz"` carry `bulbs`, one of `color`/`white`/`scene`, `brightness` and `fade`. Leaders now list the layer kinds they know (`protocols`), and the page offers Bulbs only on a leader that knows them.
- Code: `src/protocols/wiz_handler.py`, `src/core/schedule.py`, `leader.py`, `src/remote/controller.py` (`/api/bulbs/find`, `/api/bulbs/blink`), `static/js/cues.js`, `timeline.js`. Tests: `tests/test_protocol_schedule.py`, `tests/test_leader_transport.py`. Docs: `docs/SMART_LIGHTS.md`.

### A Quiet Boot with the kSync Logo on Mini PCs (2026-12-15)

- **Mini PCs no longer show the GRUB menu or any boot text.** From the PC maker's logo to the film, the screen shows the kSync idle screen saying "Starting", then "Awaiting command". Esc right after the maker's logo still opens the boot menu, and Esc during the splash shows the boot messages. Raspberry Pis are unchanged.
- The picture stays on screen from Plymouth to X, with no console text between. `kitchensync.service` releases Plymouth's hold on the display before X starts and ends it once X is up. X now starts on the first console with `-background none`, so it takes over the splash as it is. If X fails, Plymouth quits as before and shows the boot messages.
- `setup.sh` step 12 [PC]: installs `plymouth` and the theme in `tools/boot-splash/`, hides the GRUB menu (`/etc/default/grub.d/ksync.cfg`, kernel `quiet splash loglevel=3 vt.global_cursor_default=0`, Debian's "Loading Linux" lines off), and turns off the tty1 login prompt (Ctrl+Alt+F2 still has one). A small change to `tools/start_x.sh` puts X on vt1 only where the kSync splash is installed.
- On a PC with two displays, each shows the whole splash, fitted the way the idle screen is. Plymouth otherwise centres a smaller display inside the larger one's picture, so the smaller display would show a crop.
- Not yet tried on hardware.

### Screen Names Start With ks- (2026-12-15)

- **Behaviour change: every screen's name (`device_id`) starts with `ks-`.** A screen nobody named is `ks-pc-` or `ks-pi-` plus four characters of its hardware: the end of the network card's address on a PC, of the serial number on a Pi. The mini PC `pi-a0dd99` becomes `ks-pc-dd99`.
- **Names that don't start with `ks-` are replaced by that default the next time kSync starts**, also names typed by hand (`pi5_1`, `pi4_1`) and names on a USB stick. The owner chose this. kSync saves the new name in the screen's own `ksync.ini`; a stick is never written.
- A name is `ks-` and then lowercase letters, numbers and single hyphens, 24 characters at most. In the settings "ks-" stands before the field and you type the rest. The page and the web server both refuse other names, and a name another screen already has.
- When a screen gets a new name, the control page drops the old tile at once instead of after five minutes. It moves the unsaved timeline to the new name and goes along to the new screen's page.
- "Reset to defaults" keeps the name.

### Layers, DMX, and Cues That Fire Once (2026-12-14)

- **Fixed: every cue of the film was sent at once, about a second before each loop.** The player learns early that the file has been read to its end, and the driver then reported position 0 for a tenth of a second. The cue schedulers took that for a loop and a jump to the last second. The driver no longer does it, and OSC, DMX and MIDI now share one scheduler that does not believe sudden jumps (`src/protocols/cue_scheduler.py`). It also sends cues at the very end of the film and a MIDI cue at 0:00, which were skipped. Measured with a real leader, player and network: each cue once per loop.
- **Layers.** A layer is one thing the show controls: name, what it sends, where to. Add, rename, mute, reorder and delete them in the timeline editor. Cues hold only a moment and a command. Timelines from before are sorted into layers when the editor reads them.
- **DMX**, as Art-Net over the network, with fades. Tested against a program that listens, not against a lamp.
- **"Try it now" works for MIDI and DMX too, and reports what happened** instead of only that the request left.
- `schedule.json` may be `{"layers": [...], "cues": [...]}`; a plain list stays valid. Leaders send `layers` with `schedule_state`. To an older leader the page sends only the cues and does not offer DMX.
- Code: `static/js/cues.js`, `timeline.js`, `src/protocols/`, `src/core/schedule.py`. Tests: `tests/test_protocol_schedule.py`, `tests/test_leader_transport.py`.

### The Main Page Moves, and Displays Start Over Together (2026-12-14)

- **Behaviour change: displays of one computer with videos of different length now start over together**, when the main video ends. Before, each repeated on its own. A shorter one goes black, a longer one is cut. New key `display_loop`: `together` (default) or `alone`, "When it ends" in the web UI. Screens on other computers are not covered yet (TODO.md).
- **The background and the tiles of the main page show the moment the screens are at.** Only on the computer that runs kSync. The bar below shows the time and a moving stop.
- The display with the sound and the timeline is called **Main video**.
- A chosen tile keeps its size. The page says "video" instead of "film".
- **The page loads again by itself after an update**, once, and not while someone is typing or has unsaved work. Versions of scripts and styles come from the files (`page_version`), so `?v=N` is no longer raised by hand.
- Code: `static/js/live.js`, `displays.js`, `src/video/drivers/displays_driver.py`. Tests: `tests/test_displays_driver.py`, `tests/test_remote_controller.py`.

### Several Displays on One Computer (2026-12-14)

- **A computer with more than one display can mirror a film or show a different one on each.** In the web UI open a screen's films, pick a display (or "Both displays"), then choose its film. The choice appears only on a screen with more than one display. The main page shows the films side by side.
- Mirroring is the default and now deliberate: `screen_keeper.py` puts all displays at the same place in a resolution they share. Before, it depended on which display was plugged in first. A display that is alone keeps its resolution.
- With a film each, the displays sit side by side and `DisplaysDriver` runs one player per display on one clock. The film of the device (`video_file`) has the sound and the timeline. Films of the same length stay together, others loop on their own.
- Displays can come and go while it plays. A film belongs to the socket, so a missing TV does not push its film onto another display.
- New keys `display_mode` (`mirror` or `separate`) and `display_films`. Devices report their displays in `leader_announce` and the heartbeat. Everyone who mirrors or has one display keeps plain `GstDriver`.
- The idle screen is painted once per display.
- Verified on the mini PC with a TV (HDMI) and a monitor (USB-C), both 1080p, by comparing what each display showed with the film files: both modes, switching through the web page (4 to 6 s), two restarts with both cables in, Stop and Play, a display switched off and on. Two test films of equal length stayed on the same millisecond over a loop and a seek. Not tested: more than two displays, 4K, different resolutions, a Raspberry Pi.
- Code: `src/ui/displays.py`, `src/ui/display_window.py`, `src/video/drivers/displays_driver.py`, `static/js/displays.js`. Tests: `tests/test_displays.py`, `tests/test_displays_driver.py`, `tests/test_screen_keeper.py`.

### A Percent Sign in a Setting (2026-12-14)

- **Fixed**: a WiFi password, film name or any other setting with a `%` read back as empty, and saving one failed. `%` is now an ordinary character (`_new_parser` in `src/config/manager.py`). Tests: `tests/test_config_values.py`.

### A Password for the Web Page (2026-12-14)

- **Other devices now need a password to open the web UI.** The computer that runs the controller does not. Behaviour change: until a password is set, phones and other computers are turned away. Set one under Password in the top bar, or with `python3 src/remote/controller.py --set-password` on a controller without a screen.
- One check (`_may_enter`) stands in front of every route, Classic UI included. Only the styles, scripts and fonts are open.
- Screens cannot log in, so the controller hands each one a signed link for the film or timeline it should fetch, valid for 12 hours (`Login.link`). Devices need no update for this.
- Requests from other websites are refused, so a page open in the same browser cannot press Play or Stop through `localhost`.
- Wrong tries are slowed down per device after five. A login lasts 30 days, survives a controller restart, and ends when the password changes.
- The password is stored hashed in `.ksync_login`, which is not in git. `ksync_webui.ini` is.
- The controller finds its own address by asking for the way to the device, so uploads also work at a venue without internet.
- **What it does not do**: the page is plain HTTP, and screens still obey anyone who can send UDP to port 5006 on the same network. Give a show its own WiFi.
- Code: `src/remote/login.py`, `login.html`, `password.js`. Tests: `tests/test_login.py`.

### New Leaders Start With No Cues (2026-12-14)

- `schedule.json` is no longer in git. It held 30 MIDI test cues that every leader would have sent to a plugged-in MIDI box, now that MIDI needs no switch. They are kept as `examples/relay_test_schedule.json`.
- Each leader owns its timeline, like its `ksync.ini`. The editor writes that file, so a tracked copy would have blocked `git pull`, and with it the Update button, after the first saved timeline.
- Updating removes the file from a leader that never changed it. A leader whose copy was edited by hand must keep it aside once: `mv schedule.json mine.json`, `git checkout schedule.json`, `git pull`, `mv mine.json schedule.json`.

### The Timeline Editor and a Live Playhead (2026-12-14)

- **New editor**, from design draft C: one line across the page with the cues on it, the picture at that moment, and an always visible row for each thing the cues control, with a bar from "on" to "off". It replaces the 2026-12-13 editor and keeps its interactions. New: MIDI cues can be edited too, undo, adding a cue while the show runs, and "Saved" appears only once the leader has confirmed the timeline. Controls: `docs/MIDI_CONTROL.md`.
- **Live playhead**: `leader_announce` carries `position` and `duration`. `/api/state` counts the position on (`film_position`) and the browser moves the line between polls, in the editor and on the main page. Older leaders report nothing and the line stays empty.
- Cues may carry a `lane`, the row they appear in. Leaders ignore it.
- **Fixed: "Send test" fired a cue twice.** Commands go out directly and by broadcast, so each arrives twice. `schedule_test` and `schedule_update` now carry a `request_id` and the leader acts once. The second copy of a save used to fail with a missing temporary file.
- The code is in `timeline.js` and `timeline.css`; the old editor is gone from `app.js` and `app.css`.
- Verified with a real leader and controller in a sandbox: the reported position stayed steady within 2 ms over 24 s, and OSC cues arrived within 20 ms of the time the page showed. That is software timing, not a measurement against picture.

### A TV Switched On Late Now Lights Up, and an Idle Screen (2026-12-14)

- **Symptom**: Play in the web UI did nothing. The mini PC had booted with its TV off, the TV was switched on later and stayed dark, and the leader answered every Play with "System is already running".
- **Root cause**: X sets a mode only for displays it finds at startup. With none, it made a 1024x768 desktop with no output (`HDMI-A-0 connected`, no mode), and nothing turned the output on when the TV appeared. The video was looping all along, to nobody.
- **Fix**: new `src/ui/screen_keeper.py`, started by `kitchensync.py` for every role. It watches the kernel's connector status and runs `xrandr --auto` on an output that is connected but dark. Verified on the mini PC: started with no HDMI cable (blind 1024x768 desktop, film looping), the cable plugged in three minutes later, and the film was on the TV at 1920x1080 in 2.1 s without a restart. If `/sys/class/drm/card*-HDMI*/status` stays `disconnected`, check the cable: this fix acts only once the kernel sees the TV.
- **Idle screen**: the same helper paints a kSync logo with "Awaiting command" on the desktop behind the video window. It shows during boot, with no film, after Stop and after a failure. It replaces `_set_desktop_background`, which needed `feh` or `pcmanfm` (neither was ever installed) and ran only on leaders. `desktop-background.png` on the USB stick still overrides it.
- **Play means "show it"**: if the leader is running but no video is playing, `remote_start` now starts over. A leader with no film looks again on Play. Start, stop and Play can no longer overlap.
- **A leader ignores its own broadcasts.** Hearing its own `start` caused a warning every 30 seconds. `stop` now carries `leader_id`.
- `leader_announce` carries `is_playing`, so the web UI says Playing or Stopped, shows one button instead of two, and reports when Play had no effect.
- **Fixed: no sync after Stop, then Play.** `SyncBroadcaster.stop_broadcasting` closed its socket but kept it, so the next start sent every tick into a closed socket. Collaborators ran unsynced until the leader was restarted. Test: `test_sync_resumes_after_stop_and_start`.

### Web Server: Files Outside the UI Were Readable (2026-12-14)

- **Anyone on the network could read any file the controller could**, including configs with WiFi passwords: `GET /static/../../controller.py` worked. Static files now resolve inside `templates/static` or return 404.
- The same flaw existed in other places, all fixed: an upload's file name could write outside the media folder, deleting a film could delete any file (controller, leaders and collaborators), a collaborator's film download could write anywhere, and `/video_file` could stream any file.
- **The film download also handed out kSync's own files by plain name**: `GET /api/media/download?filename=ksync_webui.ini` returned the WiFi passwords, because the search for a film includes kSync's folder. Deleting had the same gap (`leader.py`). File names from the network must now be those of films (`is_film_name`) in the controller, leaders and collaborators.
- **WiFi passwords no longer reach the browser.** `/api/state` listed them in plain text. They are masked, and saving an untouched field keeps the password. They are also kept out of the logs, which the web UI shows.
- **The controller no longer looks on external drives.** It listed the films in the top folder of any drive plugged into its computer, and the page could play or delete them. Only a stick with a `ksync.ini` on it counts now. Screens still play from any stick.
- Still open: devices exchange settings over the local network unencrypted.

### Settings Page Reorganised, Cue Outputs Automatic (2026-12-14)

- **MIDI and OSC have no switches any more.** The leader sends the OSC cues in its schedule, and MIDI cues when a serial MIDI box is plugged in at Play. `enable_midi` and `enable_osc` are gone from leader configs (removed on the next save) and ignored there. Behaviour change: a leader whose schedule contains cues now sends them even if the old switches were off.
- **Settings are grouped and ordered** from everyday (screen, sound, cue outputs, venue WiFi) to specialist, which moved to an Advanced tab: files, picture size, kSync network, finding faults, sync, sync tuning. Each has a plain name and a line of help. One Save covers both tabs and sends only what changed.
- **Leaders restart kSync by themselves after a changed setting**, as collaborators always have. Most leader settings were saved without taking effect until someone restarted it.
- Uploading moved from above the settings into the Films tab.
- Cache-busters are `app.css?v=16` / `app.js?v=21` / `timeline.css?v=2` / `timeline.js?v=2` / `look.js?v=2`. Tests: `tests/test_leader_transport.py`, `tests/test_screen_keeper.py`, and additions to the controller and networking tests.

### Web UI: Stock AI Styling Removed (2026-12-14)

- **Messages moved into the top bar** as a plain tile. They were a floating box with a coloured left stripe that could cover a form field. Play and Stop no longer announce themselves, because the button and tiles already change; failures stay up longer.
- Also gone: the striped warning boxes, capital-letter labels, category lines above headings, pill badges, boxed numbers, tinted result boxes, and facts joined by middle dots.
- The banned list and its sources are in `ksync-interface-design` under "Never". `tests/test_interface_style.py` fails if the stripe, capital labels, gradient text or category lines return in any template or the client sheet.
- The Classic UI lost its capital-letter badges, the client sheet its striped quote style.

### Web UI: New Main Page (2026-12-14)

- **The main page has a new look**: screens float as tiles over a still of the current film, with one playback bar along the bottom. Clicking a screen opens its films beside the grid, now with thumbnails. Design decisions, vocabulary and open questions live in the new `ksync-interface-design` skill; the three drafts it came from are in `docs/interface/`.
- **Simple and Advanced**: a switch in the top bar, remembered per browser. Simple describes each screen in words ("In sync", "Check its power"). Advanced adds role, address, drift, latency, sync method, hardware and file, plus network scan, the Classic UI link, and the Logs tab and tuning fields in settings.
- **Play all and Stop all are on the main page**, using the existing `/api/play` and `/api/stop`.
- `GET /api/thumbnail` accepts `size=wall` (up to 1600 px wide, unpadded) for the wallpaper. The default size, its cache files and existing callers are unchanged. Unknown sizes return 404.
- Light and dark themes follow the system until one is picked. Fonts (Saira, Spline Sans Mono, both OFL) are served locally so the page looks right offline.
- Drift now shows in milliseconds instead of seconds.
- Fixed: the timeline toolbar pushed its add-cue button outside the panel at common window widths.
- Test: `test_thumbnail_sizes_are_cached_apart_and_limited_to_known_names`.

### Timeline OSC Scheduling (2026-12-13)

- The controller now has a **Schedule** timeline for leader-owned OSC cues. It reads the active JSON schedule from the discovered leader, preserves existing legacy MIDI cues, and edits only `protocol: "osc"` cues (`time`, host, port, address, JSON arguments, and label). Saving writes a controller draft and has the leader pull it over HTTP, rather than fragmenting a schedule across UDP; the leader validates and atomically installs it for the next playback.
- OSC effects are **leader-only**: collaborators do not emit duplicated external messages. The leader offers a one-cue Send test path, but output remains disabled until `enable_osc` is enabled and the leader is restarted. USB-provisioned schedules remain deliberately read-only from the UI.
- Timeline manipulation now follows direct-manipulation conventions: an in-place, pointer-anchored time scale and zoom (up to 320px/s; mouse wheel to zoom), ruler-based snap grid (Alt for exact placement), pointer-captured drags with a threshold and live time readout, direct playhead scrubbing, Escape-to-cancel, and keyboard nudging. A time-ordered OSC cue navigator selects any cue directly, including near-simultaneous cues, and shows millisecond timecode. The leader’s selected video is now the timeline source: its local controller copy supplies the preview and fixes the ruler duration. A single shared time↔pixel mapping governs ruler, cue and playhead positions. The playhead is continuous and does not inherit cue-grid snapping; preview seeks are coalesced while scrubbing. Cues outside the selected video are explicitly preserved-but-flagged instead of silently stretching the video timeline. Cue labels are compact hover/focus tooltips rather than overlapping timeline pills. The 1.5-second controller state poll no longer replaces the editor DOM or interrupts an active drag. Cache-busters are `app.css?v=10` / `app.js?v=15`.

### Web UI: Prominent Uploads + Device Thumbnails (2026-12-13)

- The new UI now has a **prominent upload panel on every device detail page**. Choosing or dropping a video uploads it to the controller, then shows live stage-by-stage progress: browser upload → ffmpeg conversion (for remote devices) → network transfer to the device. Completion offers **Load on device** (or **Use in cluster** for the controller). Local controller uploads skip conversion. The panel uses the existing `/api/media/upload` and `/api/media/convert-and-upload` endpoints.
- **Leaders now accept controller-pushed media too.** `leader.py` handles `file_upload_notify` with the same HTTP range/resume download and `download_progress` beacons collaborators use, so the UI does not mark a transfer complete when the target is the playout leader. Previously only collaborators handled the command, and the controller’s no-beacon fallback falsely reported success.
- **Converted uploads no longer race the media inventory.** The conversion output is now directly and safely downloadable by exact basename before the asynchronous media scan finishes. Previously a target leader could receive `HTTP Error 404: File not found` despite ffmpeg reporting successful conversion, because the transfer notification was sent before its source file appeared in the controller’s cached inventory.
- **Refreshing during conversion no longer produces a false upload failure.** A browser refresh aborts its original upload request, even though the controller may already have received the file and started ffmpeg. Active jobs are now returned in `/api/state`, and the page restores their conversion/transfer progress after reload.
- **The device grid is now media-first.** Clicking a device opens a persistent sidebar alongside the grid, with the current selection marked, Load controls, and upload controls. The separate `Settings →` link opens that device’s configuration/log detail page. Cache-busters are `app.css?v=6` / `app.js?v=7`.
- The device grid now shows a **real 16:9 thumbnail** for each device's current video. The controller generates and caches JPEGs on first request (`GET /api/thumbnail?filename=...`) with ffmpeg, serves only exact filenames from the media manager, and falls back to a "Preview unavailable" tile when the controller does not have a local copy of the device's file.
- Config-tab helper text now points only fleet update and cluster transport at `/classic`; uploads are available in both UIs.

### Web UI: Device Grid Landing Page + Per-Device Detail (2026-12-13)

- The web UI is now **device-grid first**: `/` lists every node the controller knows about (status, role, IP, model, latency, sync mode, driver, current video, HEVC badge) and clicking a device opens a detail view with Configuration / Media / Logs tabs. The classic interface remains unchanged at `/classic`, and a "Classic controls" link is in the new header for cluster transport and fleet update (deliberately not exposed in the grid UI).
- **Config editing is included**, with a confirmation dialog for critical keys (`role`, `device_id`, `video_file`, `sync_mode`, `remote_sync_mode`, `sync_peer_ip`, `cluster_name`, `wifi_ssid`, `wifi_password`, `hotspot_password`). Reset-to-defaults and media Load also confirm. No schema changes: the grid reads the existing `/api/state` payload plus `config_request`/`file_list_request`; saves still go through the existing `/api/config/save`.
- Discovery: the controller now has a manual **Scan** (`POST /api/discover`) in addition to its periodic broadcast. Devices report `last_seen`, and nodes that only advertise `status = leader` (no config snapshot yet) are labeled `leader` instead of `collaborator`.
- The local controller's "reset config" now rebuilds the config snapshot from the in-memory config, so the UI reflects the defaults instead of keeping stale values until the next request.
- New UI is responsive (single-column grid and detail at ≤780px), follows `prefers-color-scheme` for dark mode, keeps the 1.5s state poll (10s config poll), and shows the classic "saved" message only after an actual save. It uses no frontend dependencies, so the controller still runs from a stock `python3` on a laptop.
- Tests: `test_build_ui_state_labels_discovered_leader_without_snapshot` covers the role fallback. Full suite (29 unittest + 23 pytest) passes.

### setup.sh: x86 Mini PC (Debian 13) Path (2026-11-05)

- `setup.sh` now detects the platform (`/proc/device-tree/model` says "Raspberry Pi" → `pi`, otherwise `pc`). The Pi path runs the same commands as before. The one shared addition, creating the `netdev` group if it is missing, does nothing on Pi OS.
- **PC path**, for a minimal Debian 13 install (first trial: ACEMAGICIAN K1, Ryzen 3 4300U):
  - **Packages** Pi OS ships but Debian lacks:
    - VA-API hardware decode (`mesa-va-drivers`, `vainfo`)
    - GStreamer GL/X/ALSA plugins and Mesa GL
    - the NetworkManager stack plus `polkitd`, `iptables` and `iw` (to check whether the WiFi chip supports AP mode)
    - `avahi-daemon`, `python3-venv` and `ffmpeg`
    - on AMD only, `xserver-xorg-video-amdgpu` and `firmware-amd-graphics`
  - **Display**: the Pi-only `99-vc4.conf` (which forces `/dev/dri/card1`) is not written, and is removed if present. AMD gets `TearFree`. Screen blanking/DPMS is turned off: Xorg's 10-minute idle blank otherwise fires during playback.
  - **NetworkManager permissions**: a polkit rule lets `netdev` manage NetworkManager. Debian's own rule only covers an active desktop session, so the kSync service could not create the hotspot.
  - **USB auto-mount**: a udev rule plus `systemd-mount` mounts sticks at `/media/usb-<name>`, where `USBConfigLoader` and `VideoFileManager` look. A minimal Debian mounts nothing by itself, which breaks USB provisioning.
  - **Network handover**: moves the network from the installer's ifupdown config to NetworkManager, which ignores interfaces listed in `/etc/network/interfaces`. WiFi credentials from the installer carry over, the original is backed up to `interfaces.ksync-bak`, and the change applies at the next reboot. The file is read with `sudo`: the installer makes it root-only when it holds a WiFi password, and an unprivileged read had silently skipped the whole step (found on the hardware).
- **Verified on the K1** (Debian 13.7, WiFi-only install):
  - `setup.sh` ran cleanly.
  - After the reboot the WiFi came back under NetworkManager, and X ran on amdgpu with TearFree.
  - kSync booted to bystander mode, and `vah264dec`/`vah265dec` were the active decoders.
  - 1080p30 and 4K30 played cleanly; 4K60 is not yet clean (numbers in `docs/INSTALLATION.md`).
- Docs:
  - `docs/INSTALLATION.md` gains a "Mini PC (x86) with Debian 13" section (BIOS, installer choices, decode verification, measured results). It's the single home for the details; the docs below point to it.
  - The PC was added to the PROJECT_OVERVIEW hardware table and to the codec matrix (`ksync-media-encoding-reference`).
  - An x86 section was added to `gstreamer-hwaccel-verify`, and the PC bring-up to `ksync-build-run-operate`.
  - Notes in ROADMAP A5, DEPLOYMENT_CHECKLIST and CLAUDE.md, plus the open follow-ups in TODO.md.

### NetClock Fallback, Video Offset, Leader HEVC Badge (2026-07-06)

- **netclock → udp fallback**: a collaborator configured for netclock whose net clock never establishes (leader in udp mode, port blocked) now falls back to the UDP rate controller with a one-time warning. Previously it sat ~1s off forever with rate pinned at 1.0 while the watchdog attempted ~14,000 futile realigns (the inflated hard-seek counter in sync_deviation.csv). Failed realigns now back off 2.5s and no longer increment the counter.
- **`video_offset`** (collaborator, Advanced): static per-device offset in seconds — positive delays the device relative to the leader. Applied in both udp comparison and the netclock join. This is the knob for display-chain latency differences between screens, the residual clock sync cannot see (e.g. device appears 30ms ahead → set 0.030).
- **Leader HEVC badge fixed**: `leader_announce` never included `is_optimized` and the web UI hardcoded it to False, so the leader always showed "Non-HEVC" regardless of the file.

### Unified Config — Single [KITCHENSYNC] Section (2026-07-06)

- Every config key now lives in one `[KITCHENSYNC]` section; the `[DEFAULT]`/`[KITCHENSYNC]` split is gone. The split caused a live-observed bug class: configparser resolves a section's own key before `[DEFAULT]`, so a stale duplicate (stamped at boot) shadowed every later edit — the pi5 kept playing `bbb_1080p_24fps_hevc.mp4` while `[DEFAULT]` said `sync_test_pi5_hevc.mp4`.
- All writers (`clean_and_save_config`, `update_local_config`, `set_param`) target the unified section and strip legacy `[DEFAULT]` duplicates; readers keep a `[DEFAULT]` fallback, so existing device files work unchanged and migrate on first save. `CONFIG_ROLE_SECTIONS` → flat `CONFIG_ROLE_KEYS`; `section` dropped from editable-field definitions.
- Repo config mirrors (`ksync.ini`, `ksync_collaborator.ini`, `ksync_webui.ini`) rewritten in the unified format.

### Web UI: Load Button, Leader Media List, Edit Stability (2026-07-06)

- **Load button** on every Available Videos entry: sets that file as the device's `video_file` and restarts playback (new `/api/media/load`; leader now restarts on video change like it does on role change).
- **Available Videos fixed for the Pi leader**: `leader.py` never registered a `file_list_request` handler (and the dead implementation used a hardcoded `leader-pi` id + broadcast reply); now registered, target-filtered, unicast reply. Frontend also auto-requests media for the Pi leader (was collaborators-only).
- **Edit stability**: the 1.5s refresh loop no longer re-renders while a config field is focused (edits were being clobbered mid-typing). After Save/Load the UI re-pulls the device's config at +4s/+9s so the panel shows what was actually persisted post-restart.
- **Deviation CSV restored**: `enable_deviation_log` (plus `netclock_max_drift`/`netclock_port`) were missing from the config-save whitelist, so ANY web-UI save silently stripped them from ksync.ini — that's why logs/sync_deviation.csv stopped appearing. Whitelisted, exposed as an Advanced toggle, and default flipped to true.

### Codec Detection & Per-Device Media Strategy (2026-07-06)

- Fixed `_discover_via_cli` in `file_manager.py`: it only understood the legacy `Video:` gst-discoverer output, so on modern GStreamer it parsed nothing, and the dotted `"h.265"` codec string failed the HEVC check — the same file showed **HEVC** on one Pi and **Non-HEVC** on another purely depending on which metadata fallback ran. Parser now handles `video #N: H.265 (...)` and strips dots before matching.
- Documented the per-device codec reality (Pi 5: HEVC HW only; Pi 4: H.264 HW always, HEVC HW only with `v4l2slh265dec`) plus ffmpeg recipes with 1s keyframe intervals in `docs/PROJECT_OVERVIEW.md`. Sparse default GOPs (~8s) made KEY_UNIT hard seeks land seconds off target — the observed 23-hard-seek divergence spiral.

### Leader Config Clobbering Fix (2026-07-06)

- **Critical**: `config_update`/`config_request` are sent with a `target_device_id` but also broadcast; the collaborator filtered by target, the leader did not. Editing a collaborator's config in the web UI therefore overwrote the leader's `ksync.ini` with the collaborator's entire config (`role = collaborator`, `device_id = pi4_1`, …), demoting the leader to a second collaborator on restart. Leader now ignores config messages addressed to other devices (`_message_targets_this_device`, same as collaborator). Regression tests added.

### Sync Investigation & NetClock Repair (2026-07-06)

Root-caused the constant ~1s collaborator lag (three compounding issues) and repaired the netclock path. Full write-up: `docs/PROJECT_OVERVIEW.md`.

- **Config**: `sync_mode` returned to `udp` on both device mirrors; `sync_peer_ip` removed — it was set to the **leader's own IP**, so sync ticks were unicast to ourselves with broadcast disabled and the collaborator received nothing.
- **Guard**: leader now detects a self-IP `sync_peer_ip`, logs an error, and falls back to broadcast. `SyncBroadcaster` send failures are rate-limit logged instead of silently swallowed.
- **NetClock join fixed** (`GstDriver._align_to_network_clock`): collaborator prerolls paused, seeks to where the leader will be 0.5s from now, and anchors `base_time` so that frame renders exactly then. Previously it shared base_time and started at position 0, relying on QoS frame-dropping that Pi decoders can't sustain — the source of the permanent startup lag.
- **NetClock watchdog**: `_maintain_video_sync` now runs in netclock mode too — deviation CSV + heartbeat `Dev` stay honest (they previously reported 0.000 forever) — and realigns via `GstDriver.netclock_realign()` when |median deviation| > `netclock_max_drift` (default 0.5s), recovering from leader seeks/EOS rebases.
- **Stale base_time race fixed**: `get_pipeline_base_time()` waits for pending seeks to settle (the gapless-loop SEGMENT seek redistributes base_time when it completes), and the leader re-reads base_time on every 30s start re-broadcast instead of caching the initial value.
- **fakesink fallback** now sets `sync=true` so headless pipelines stay clocked at realtime instead of free-running.
- Verified end-to-end with the real driver on desktop GStreamer 1.28: late join settles at +0.0ms; a deliberate 5s leader seek recovers to -0.1ms after one realign. Test suite extended (`test_netclock_watchdog`); 36/36 pass.

### Ethernet Direct-Cable Sync
- Added `sync_peer_ip` config field for leader (e.g. `10.0.0.2` for Pi 4's Ethernet IP).
- When set, leader sends sync packets via unicast over Ethernet (port 5005) instead of WiFi broadcast.
- Eliminates ~0.3ms ping jitter from WiFi for tighter sync.
- Collaborator receives unicast without changes (listener binds to all interfaces).
- To activate: configure `sync_peer_ip` on the leader, set static Ethernet IPs on both Pis (`/etc/dhcpcd.conf`), and restart.
- Also added `set_unicast_targets()` to `SyncBroadcaster` so future code can add more peers easily.

### Logger & Driver Diagnostics
- `_should_log` in `logger.py` now passes WARNING+ through always (was ERROR+). Warnings like "Falling back to mock driver" appear in the log without `--debug`.
- `video_driver_name` tracked dynamically (`"gst"`, `"mock"`, `"gst (fakesink)"`) on leader and collaborator.
- Driver name included in all heartbeats and discover responses.
- Web UI device card shows `Driver: gst / mock / gst (fakesink)`.

### Web UI Sync Diagnostics
- Collaborator tracks `_current_deviation` and `_current_playback_rate` in `_maintain_video_sync()`.
- Sent in heartbeats every 2s, displayed per-device as `Dev: -0.500s` and `Rate: 1.1250x`.
- Fixed display condition to show when value is `0` (was hiding falsy `0.0`).
- `Hard Seeks` counter displayed for all collaborators.

### Max Drift & Seek Threshold
- Default `max_drift` lowered from `0.5` to `0.3`.
- Comparison changed from `>` to `>=` so a deviation of exactly the threshold triggers a seek.
- Fixed the case where rate control (1.125x) was ineffective because the decoder couldn't sustain 33.75fps.

### Config Editor
- All numeric config fields now have `min`/`max` bounds and explicit `step` values.
- JS added `clampValue()` to enforce min/max on `onchange` events.
- `step="any"` replaced with field-appropriate steps (e.g. `0.01` for floats, `1` for ints).
- Prevents spinner buttons from going negative or past reasonable bounds.
- Config cache busted to `v13` (browser hard refresh required).

### Sync Source Fix (Fakesink)
- `SyncBroadcaster.is_wall_clock` flag added.
- When set (fakesink/mock), sync packets send `source: "wall"` regardless of time provider.
- Collaborator uses wall-clock time base (`now - _play_start_wall`) instead of hardware-decoded position, fixing ~400ms offset from pipeline delay.

### Device Update / Reboot
- `_handle_device_update` now tries 4 reboot methods: `reboot`, `/sbin/reboot`, `/usr/sbin/reboot`, `systemctl reboot`.
- Actual stderr from each attempt logged to file for diagnostics.
- Previous: only one `reboot` attempt with static error message.

### Cleanup
- Removed duplicate (dead) `_handle_config_request` method in `leader.py`.
- First implementation (flat fields + unicast) was overwritten by second implementation (editable fields + broadcast).
- Second implementation is the active one used by the web UI config panel.

### Persistent Ethernet IP Setup
Two Pis connected via direct Ethernet cable need static IPs. On each Pi, edit `/etc/dhcpcd.conf`:

**Pi 5** (leader, 10.0.0.1):
```
interface eth0
static ip_address=10.0.0.1/24
```

**Pi 4** (collaborator, 10.0.0.2):
```
interface eth0
static ip_address=10.0.0.2/24
```

Then reboot or `sudo systemctl restart dhcpcd`.

**Important:** The `sync_peer_ip` config field in `ksync_webui.ini` on the leader must be set to the collaborator's Ethernet IP (`10.0.0.2`). Without this, sync still uses WiFi broadcast.
