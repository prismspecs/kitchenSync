---
name: ksync-interface-design
description: >
  The living design record for the kSync web interface: the owner's vision and
  references, decisions with dates and reasons, palette/type/motion tokens, what
  belongs in Simple vs Advanced, the vocabulary, how the timeline editor works,
  and open questions. Load this before changing anything a user sees in the web UI
  (templates, app.css, app.js, timeline.css, timeline.js, look.js), and update it in the same change whenever
  a design decision is made or reversed.
---

# kSync Interface Design

Started 2026-12-14. This file is the one home for interface decisions. When the
owner decides something, add it to **Decisions**; when they reverse it, edit the
row rather than adding a second one.

When NOT to use: cluster state, endpoints, DOM-morphing rules →
`ksync-architecture-contract`; config keys → `ksync-config-reference`; gates →
`ksync-change-control`.

## The goal, in the owner's words

> "this is an incredibly advanced piece of software so i trust it, and wow it is
> so easy to use."

Dead simple, minimal, sexy. "Rice linux": the careful minimal desktops people build
on i3. Advanced controls exist but sit behind one toggle at the top.

References they chose, and what they liked in each:

| Reference | Take from it |
|---|---|
| Green admin panel | simple toolbar, Ubuntu feel, easy to use |
| Headphone shop | minimal, still technical because of the typeface |
| Blue phone landing page | the short line at the top left |
| Kirby CMS | picture cards, calm grey ground, status dots |
| Photo + typewriter sheet | floating labels over a photo, one line across the page |

## Decisions

"Owner" = they said it. "Agent" = chosen while building; open to change.

| Date | Decision | By |
|---|---|---|
| 2026-12-14 | Draft A (Desktop) sets the look of the main page. Draft C (Line) is the editor: "for editing that is THE WAY" | Owner |
| 2026-12-14 | One palette for both. C is "really clean", so its paper, ink and blue are the base | Owner asked to converge; Agent chose the base |
| 2026-12-14 | One fixed palette. The film gives the main page its wallpaper, never the interface its colours. Colours sampled from the film were built and dropped the same day: "keep the film colors thing out of the UI choices" | Owner |
| 2026-12-14 | Keep all three drafts forever, unedited. New rounds are new files | Owner |
| 2026-12-14 | Editor: the lanes for what cues drive (lights, motor, ...) are ALWAYS visible, not Advanced: "a really great sexy clean feature" | Owner |
| 2026-12-14 | The main page is the grid of screens with film thumbnails | Owner |
| 2026-12-14 | Wallpaper on the main page only. Settings and editing sit on plain paper | Agent |
| 2026-12-14 | A device loops its last film from boot, even if its TV is switched on later. With nothing to play, the TV shows the kSync logo and "Awaiting command" | Owner |
| 2026-12-14 | Cue outputs (OSC, MIDI, ...) have no on/off settings. The timeline and what is plugged in decide; the settings page reports it in one group | Owner |
| 2026-12-14 | Settings run from everyday to specialist. Specialist ones (sync method, installation name, direct cable address, ...) have their own Advanced tab | Owner |
| 2026-12-14 | Nobody is told to restart anything. A saved setting restarts kSync on that device by itself | Owner asked why OSC needed it; Agent applied it to every setting |
| 2026-12-14 | One button, Play or Stop, when the show reports what it is doing. Both when it cannot (older device) | Agent |
| 2026-12-14 | Uploading sits in the Films tab instead of above the settings | Agent |
| 2026-12-14 | No stock AI design, ever. Seeing the pop-up message with a green stripe down its left edge: "I reallllllly dislike this AI slop design ... never ever do it again. ever." See **Never** | Owner |
| 2026-12-14 | Messages appear as a tile in the top bar, where they cover nothing, and only when the page does not already show the result | Agent |
| 2026-12-14 | The ban on stock AI looks covers everything kSync shows, also the client sheet and the Classic UI: "we need to rid the design of this stuff" | Owner |
| 2026-12-14 | Timeline editor built from draft C. The chosen cue takes the place of the screen's name beside the picture, so nothing floats and the line stays put | Agent |
| 2026-12-14 | In the editor blue means the running show and ink means where you are working. Touching the line lets go of the show; "Back to the show" takes hold again | Agent |
| 2026-12-14 | Lanes name themselves from the message and can be renamed. A bar runs from "on" to "off"; a name turns blue while its thing is on | Agent |
| 2026-12-14 | Films cannot be switched with one click in the editor, as in draft C, because that restarts the show. "Change film" leads to the films of the leader | Agent |
| 2026-12-14 | The computer that runs kSync never asks for a password, so nothing changes for whoever sits there. Other devices are turned away until one is set, with the way to set it | Agent |
| 2026-12-14 | The login looks like the idle screen: the name, the line, the blue stop | Agent |
| 2026-12-14 | One computer with several displays can mirror or show different films, "easily configurable from our interface". One wide picture across displays is two films for now | Owner |
| 2026-12-14 | No mode switch for that. In the films of a screen: pick a display or "Both displays", then its film. The picker exists only with more than one display | Agent |
| 2026-12-14 | A screen with a film per display shows them side by side on its tile, left to right as plugged in | Agent |
| 2026-12-14 | Light and dark both exist, following the system until the visitor picks one | Agent; owner unsure it matters |
| 2026-12-14 | Simple speaks in words, Advanced adds the numbers. Advanced adds; it does not move things | Agent |

## Look

Values live in `src/remote/templates/static/css/app.css` (`:root` and
`[data-theme="dark"]`). Do not copy them here; they would drift.

- **Type**: Saira for words, Spline Sans Mono for what the machine reports (times,
  addresses, drift, file names). Both are served from `static/fonts/`, because
  venue networks are often offline. Never link a font CDN.
- **Shape**: floating tiles with equal gaps, 10 px corners, 6 px inside a tile.
- **The line**: brand mark, switches and playback bar all use one thin line with a
  stop on it. It is the timeline, seen everywhere.
- **Blur** only on the top bar and dock. Blurring every tile is slow with many screens.
- Sentence case.
- **Messages** are one solid tile in the top bar: ink, or red when something failed.
  Play and Stop say nothing, because the button and the tiles already change.

### Never

The look that says nobody designed this. Read it before drawing anything, and again
when looking at the screenshot. `tests/test_interface_style.py` catches the first three
and eyebrow lines in every template and the client sheet; the rest need eyes.

| Never | Instead |
|---|---|
| A coloured stripe on one side of a box, rounded or not: messages, notices, cards, quotes, selected rows | Say it in words. If colour carries meaning, colour the whole tile or use the status dot |
| Small spaced-out capitals as labels | Sentence case at a readable size |
| Gradient text, purple-to-blue, glows, neon on dark | One flat accent, used for the main action |
| A small category line above a heading ("eyebrow") | The heading |
| Pill badges for facts | Plain text |
| A box around every fact, a box inside a box, big-number tiles | Space and alignment. Box only what can be picked up or pressed |
| Facts strung together with middle dots or dashes | Space between them, or a sentence |
| Tinted green, amber or red boxes with a matching border | Plain text that starts with what happened |
| Dots or colours that stand for nothing | A dot is always a screen's state, with the word beside it |
| A message repeating what the page shows | Nothing |
| Emoji as icons, an icon above every heading, bounce, fade-up on load | Leave it out |
| Blur and shadow as decoration | Blur only where tiles float over the film. One exception: the deep shadow under the picture in the editor, which came with draft C |

Where the list comes from: "That damn left-edge coloured line + curve on a panel!"
(Kosta Canatselis, "Spot the Slop"); "Multicolored side tabs on every block of content"
(Fountain Institute, "7 Signs a UI Has Been Vibe Coded"); "Lazy Border Accent" and
"One-Sided Accent Borders" (the impeccable and pixelslop catalogues); on messages that
repeat what is already visible, the Canva toast guidelines.

### The idle screen

What a TV shows when no film covers it: during boot, with no film, after Stop, after
a failure. White wordmark on black, the line across the full width, and its stop
parked at the left: nothing is playing yet. Black because it hangs in dark rooms and
hides the edges on screens that are not 16:9. Source
`docs/interface/idle-screen/idle-screen.html`, shipped as
`src/ui/assets/idle-screen.png`, shown by `src/ui/screen_keeper.py`. A
`desktop-background.png` on the USB stick replaces it.

## Simple and Advanced

`<html data-mode="simple|advanced">`, remembered per browser. Mark anything that
should disappear in Simple with the class `adv`; there is no other mechanism.

| | Simple | Advanced adds |
|---|---|---|
| Top bar | brand, screens online, light/dark, Advanced | Scan network, Classic UI |
| Screen tile | thumbnail, name, status in words, settings | role, address, drift, latency, sync method, last seen, hardware, player, file |
| This computer | only when no leader is on the network | always |
| Films panel | thumbnail, title, length, Choose, add a film | file name, size, codec, resolution, location, Load again |
| Playback bar | Play all, Stop all, film, where it is, Edit timeline | file name |
| Password | all of it | nothing |
| Timeline editor | everything, lanes included | each cue's message under its name, MIDI channel, snap step, drift lane, screen details |
| Settings page | Settings tab (screen, sound, cue outputs, venue WiFi) and Films tab | Advanced tab, Logs tab, role and address, live numbers, refresh buttons, reset |

`SETTINGS_TABS` in `app.js` is the one place that says which setting sits where, and
`SETTING_WORDS` gives each its plain label and one line of help. The device decides
which settings exist. One it sends that is not listed shows under Advanced, "Other",
so a new config key is never hidden, but it deserves a place and plain words.

## Words

| Say | Not |
|---|---|
| screen | node, device, collaborator |
| display, by the name the monitor gives itself ("GRUNDIG TV") | output, connector, HDMI-A-0 (Advanced only) |
| film | media, video file, asset |
| Playing / Stopped | running, leading, system state |
| Keeps time | leader |
| In sync / Catching up | deviation, hard seek |
| Check its power | offline |
| Waiting to be set up | bystander |
| Choose / Chosen | load, selected |
| Installation name | cluster name |
| Timeline file | schedule file |
| this computer | controller |

"In sync" in the UI means within 40 ms (one frame at 25 fps, `IN_SYNC_SECONDS`).
It is wording for visitors, NOT a sync-quality claim; those come from instruments.

## The editor (draft C)

`#/schedule`, in `timeline.js` and `timeline.css`, from
`docs/interface/drafts-2026-12-14/C-line.html`. How to use it:
`docs/MIDI_CONTROL.md`, "Timeline editing controls".

- **Polls never rebuild it.** `render` builds once and again only when the film, its
  length or the list of screens changes, and never while someone types or drags.
  `refresh` updates words and dots, `place` moves things after a zoom, `tick` runs
  every frame for whatever moves with the film.
- **Only the line scrolls sideways**: cues, lanes and ruler share one scroller, the
  play button and lane names stand beside it.
- Crowded labels hide, the chosen cue's label never does. Where touch areas overlap,
  the nearest cue is meant.
- "Saved" appears only after the leader has sent the same timeline back.
- Unsaved work survives a lost leader and a visit to another page.
- The picture moves only if this computer's copy is as long as the film on the leader.
- The drift lane shows one pass of the film and one 25 fps frame either way. It exists
  only for a screen that follows another.

## Honest limits the design must respect

- A leader reports whether it plays and where it is, about every 10 s and right after
  Play or Stop. The browser counts on from there (`livePosition` in `app.js`), so the
  playhead can lag a seek by up to 10 s. A leader from before 2026-12-14 reports no
  position; then the line stays empty rather than showing a guess.
- Thumbnails exist only for films this computer has a copy of.
- Two identical TVs on one computer have the same name; only the socket tells them apart.
- Choosing a film for one display restarts all displays of that computer, for about 5 s.
- Pictures are this computer's copy of the film, not camera views of the screens.
- "On" in a lane is what the timeline asked for. Nothing reports back whether the
  light really came on. The relay box also switches itself off after 5 s
  (`docs/MIDI_CONTROL.md`), which a longer bar does not show.

## Open questions

- Should Stop ask first, or be locked during opening hours?
- Friendly names: tiles show `device_id` (`pi-a0dd99`) until someone renames the box.
- Should a saved timeline take over at the next loop instead of the next Play?
- Should a screen that follows another play its own film when nothing leads? Today it
  shows the idle screen until the leader answers.

## Testing a change

Serve the templates against a made-up `/api/state`. Do not test Play or Stop on a
live controller: they reach real screens. Cover: one screen, 20+, none, one offline,
no leader, two or three displays, controller unreachable, an older device (no `is_playing`, no
`cue_outputs`), 390 px wide, light and dark.
Confirm keyboard focus survives a poll (1.5 s). Bump `?v=N` in `index.html` for
every changed stylesheet or script.

## Drafts

`docs/interface/drafts-2026-12-14/` holds A, B and C as working pages plus
screenshots. They are the record: do not edit them. The repo is PUBLIC and the
drafts contain stills from the owner's work, so ask before committing them.

## Provenance and maintenance

Re-verify: tokens `grep -n "^:root" -A32 src/remote/templates/static/css/app.css` ·
Simple/Advanced inventory `grep -n "adv\b" src/remote/templates/index.html src/remote/templates/static/js/{app,timeline}.js` ·
what leaders report `grep -n "def _film_report" -A16 leader.py`
