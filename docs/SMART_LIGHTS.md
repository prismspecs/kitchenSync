# Smart Lights (WiZ)

**Status, 2026-12-15:** built. **Bulbs** is a fourth kind of layer in the timeline
editor, beside OSC, MIDI and DMX. The protocol was tried by hand on two bulbs, and the
code was tested against a fake bulb. Not yet run on a Pi leader with real bulbs.

## What was tried

Two WiZ RGBW bulbs (model `ESP24_SHRGBW_01`, firmware 1.39.4) on a home Wi-Fi. A
computer on the same network sent them:

- a colour,
- a 2-second fade from blue to red at 20 steps a second (the owner watched it: smooth),
- a scene, to put them back as they were.

Both bulbs did all three and answered each command.

## Setting up the bulbs (WiZ app)

1. In the WiZ app, open Settings → (the home) → Security, and turn on **Allow local
   communication**. It is on by default.
2. Under it, choose **Allow all controls**, not **Only verified controls**.

With **Only verified controls**, reading a bulb still works, but every command, even
"turn on", comes back as:

```json
{"method":"setPilot","env":"pro","error":{"code":-32602,"message":"Invalid params"}}
```

In that mode a bulb only obeys messages signed with the home's security key. The
bulb's replies carry an `hmac` field. WiZ doesn't publish how the signing works, so
kSync needs **Allow all controls**. The cost: any device on that Wi-Fi can control the
bulbs. A separate Wi-Fi just for the bulbs limits that, and the leader then has to join
that network too.

Other things to know:

- A bulb switched off at the wall drops off the network.
- The bulbs use 2.4 GHz Wi-Fi only.
- WiZ's own page on this setting:
  <https://faq.wizconnected.com/hc/en/7-wiz-v2/faq/548-disabling-local-network-communication>

## The protocol

Each command is one JSON object in a UDP packet to port **38899**. The bulb replies to
the port it came from. An `id` in the command comes back in the reply, which lets you
match a reply to its command.

| To | Send `{"method": …, "params": …}` | It answers |
|---|---|---|
| Find bulbs | broadcast `getPilot` or `getSystemConfig`, `{}`, to `255.255.255.255:38899` or the subnet broadcast address | every bulb that's switched on |
| Read the state | `getPilot`, `{}` | `state`, `sceneId`, `temp`, `dimming`, `r`/`g`/`b`, `rssi` |
| Identify it | `getSystemConfig`, `{}` | `mac`, `moduleName`, `fwVersion` |
| Colour | `setPilot`, `{"r":0,"g":80,"b":255,"dimming":60}` | `{"result":{"success":true}}` |
| White | `setPilot`, `{"temp":2700,"dimming":90}` | the same |
| Scene | `setPilot`, `{"sceneId":11,"dimming":90}` (11 is warm white) | the same |
| Off | `setPilot`, `{"state":false}` | the same |

- `dimming` runs from 10 to 100, and `r`, `g`, `b` from 0 to 255. The range for `temp`
  is 2200–6500 K (from `getModelConfig`). RGBW bulbs are also said to take `c` (cool
  white) and `w` (warm white), 0–255. Not tried.
- A bulb's address can change when the router hands out a new one. Its `mac` doesn't,
  so use the `mac` as its name.
- Commands sent this way can't set a fade time, so a fade has to be sent as many small
  steps. The bulbs do fade on their own when switched on or off (`fadeIn` and `fadeOut`,
  500 ms, in `getUserConfig`).

A minimal example:

```python
import socket, json
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
s.settimeout(1.0)
s.sendto(b'{"method":"getPilot","params":{}}', ("255.255.255.255", 38899))
bulb = s.recvfrom(4096)[1][0]           # address of the first bulb to answer
cmd = {"id": 1, "method": "setPilot", "params": {"r": 255, "g": 0, "b": 0, "dimming": 60}}
s.sendto(json.dumps(cmd).encode(), (bulb, 38899))
print(s.recvfrom(4096)[0])              # {"method":"setPilot","id":1,...,"result":{"success":true}}
```

## Timing

Measured 2026-12-15 from a wired computer to bulbs on the home Wi-Fi.

| Situation | Time to the bulb's reply |
|---|---|
| Bulb idle | about 100 ms (median); the fastest was 6 ms. Its Wi-Fi radio dozes between packets. |
| A colour command to an idle bulb | 105–115 ms |
| Queries sent one after another | 8 ms median; 1 in 10 took 85 ms or more; the slowest took 134 ms |

So the bulbs are fine for lighting cues but not frame-accurate the way the video is.
A steady stream of packets keeps the radio awake. How often a packet is needed to keep
it awake hasn't been measured, and kSync doesn't try: expect a cue after a quiet spell
to land about 0.1 s late. A reply means the bulb took the command. It doesn't tell you
when the light actually changed.

## In kSync: the Bulbs layer

### Using it

1. Set up the bulbs as above. They must be on the same network as the leader. A
   leader on Ethernet is fine if the router puts the Wi-Fi on the same network. A
   leader running its own kSync hotspot has not been tried.
2. In the timeline editor, add a layer and choose **Bulbs** under "What it sends".
   The layer looks for bulbs the first time it opens. Tick the bulbs this layer
   controls. With none ticked, it controls every bulb kSync finds. **Blink** flashes
   one bulb twice, so you can see which one it is. A bulb is called by the last four
   characters of its MAC address, like "Bulb D128". Advanced shows each bulb's
   address and model.
3. Add a cue on that layer. **Light** is Colour, White (Candle 2200 K to Cool
   6500 K), Scene (WiZ's own 32, from Ocean to Steampunk) or Off. Then
   **Brightness**, 10 to 100, and **Fade**, in seconds.
   - Off keeps the colour, so the next cue can fade up from it.
   - A scene plays on the bulbs by itself until the next cue.
4. **Try it now** sends the cue at once and says whether the bulbs answered: "Both
   bulbs answered.", or which bulb did not, or that the bulbs refuse commands
   (**Allow all controls** is off).

The settings page lists "Bulbs" under the screen's cue outputs, with the number of
cues.

### In the schedule

A layer names its bulbs by MAC address, as 12 lowercase hex characters (at most 32).
No IP addresses are stored, because the router can hand out new ones. Each cue carries
a copy of its layer's bulbs, as other layers' cues carry their address.

```json
{"name": "Hall", "protocol": "wiz", "bulbs": ["d8a011000001", "d8a011000002"]}
{"time": 4, "lane": "Hall", "protocol": "wiz", "bulbs": ["d8a011000001", "d8a011000002"],
 "color": "#ff3300", "brightness": 60, "fade": 2}
```

A cue has exactly one of `color` (`"#rrggbb"`), `white` (2200–6500, in kelvin) or
`scene` (1–32), plus `brightness` (0–100, default 100; 0 is off) and `fade` (0–3600
seconds, default 0). `src/core/schedule.py` checks this when the schedule is saved.

### How it works

- Only the leader sends, as with OSC and DMX: `src/protocols/wiz_handler.py`, with
  a `CueScheduler` like the others.
- **Finding:** the leader broadcasts `getPilot` and `getSystemConfig` to
  255.255.255.255 and to the broadcast address of each network it is on. It does
  this when a schedule with Bulbs cues is loaded or saved, at Play, and every 30
  seconds after that. A cue for a named bulb that hasn't answered yet waits, and is
  sent when the bulb answers.
- **Fades** are sent at 20 steps a second, and the last step is the exact target.
  - colour to colour mixes red, green and blue;
  - white to white moves the kelvin;
  - colour to white, or white to colour, mixes through the white's RGB;
  - a scene starts at once, and only its brightness fades;
  - to or from off, only the brightness fades. The bulbs' lowest brightness is 10%,
    so a fade up from off starts there.
  A fade starts from what the bulb last said it showed, so the first cue of a show
  fades from the room's light as it is.
- **After Stop**, the bulbs keep their last look. Jumping to another moment sends
  nothing; the next cue does.
- Each bulb's answer is matched to its command by `id`. A bulb that refuses is logged
  once, with the fix.
- **Not done:** `c`/`w` (the RGBW bulbs' own white LEDs, untried), the scenes' speed,
  and bulbs on another network than the leader.
