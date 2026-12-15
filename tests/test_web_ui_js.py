"""Tests for client-side kSync web UI scripts (live.js, displays.js, timeline.js)."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS_DIR = Path(__file__).resolve().parents[1] / "src" / "remote" / "templates" / "static" / "js"
NODE = shutil.which("node")


def run_node(script: str) -> dict:
    """Execute a Node script that prints JSON on stdout and return the parsed payload."""
    result = subprocess.run(
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError(f"Node script failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}")
    return json.loads(result.stdout)


@unittest.skipUnless(NODE, "node is required to execute JS unit tests")
class TestWebUiJs(unittest.TestCase):
    def test_live_js_steering_deck_frame_retention_and_redraw_skip(self):
        script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

let nowMs = 1000;

class ClassList {{
    constructor(el) {{ this.el = el; this.set = new Set(); }}
    add(...names) {{ names.forEach((n) => this.set.add(n)); }}
    remove(...names) {{ names.forEach((n) => this.set.delete(n)); }}
    toggle(name, force) {{
        const on = force === undefined ? !this.set.has(name) : Boolean(force);
        if (on) this.set.add(name); else this.set.delete(name);
        return on;
    }}
    contains(name) {{ return this.set.has(name); }}
}}

class FakeElement {{
    constructor(tag = 'div') {{
        this.tagName = tag.toUpperCase();
        this.children = [];
        this.parentElement = null;
        this.dataset = {{}};
        this.style = {{}};
        this.attributes = {{}};
        this.listeners = {{}};
        this.classList = new ClassList(this);
        this.hidden = false;
        this.id = '';
        this.className = '';
        this.clientWidth = 320;
        this.clientHeight = 180;
        this.width = 0;
        this.height = 0;
        this.drawCalls = 0;
        this.fillCalls = 0;
        if (this.tagName === 'VIDEO') {{
            this._currentTime = 0;
            this.seekCount = 0;
            this.playCalls = 0;
            this.pauseCalls = 0;
            this.seeking = false;
            this.paused = true;
            this.playbackRate = 1;
            this.duration = 152.0;
            this.readyState = 0;
            this.videoWidth = 1920;
            this.videoHeight = 1080;
            this._src = '';
        }}
    }}
    get isConnected() {{
        let cur = this;
        while (cur) {{
            if (cur === doc.body || cur === doc.documentElement) return true;
            cur = cur.parentElement;
        }}
        return false;
    }}
    set src(val) {{ this._src = val; }}
    get src() {{ return this._src; }}
    set currentTime(val) {{
        this.seekCount += 1;
        this._currentTime = val;
    }}
    get currentTime() {{ return this._currentTime; }}
    play() {{
        this.playCalls += 1;
        this.paused = false;
        return Promise.resolve();
    }}
    pause() {{
        this.pauseCalls += 1;
        this.paused = true;
    }}
    load() {{}}
    removeAttribute(k) {{ if (k === 'src') this._src = ''; }}
    setAttribute(k, v) {{ this.attributes[k] = String(v); }}
    getAttribute(k) {{ return this.attributes[k] ?? null; }}
    addEventListener(type, fn) {{
        if (!this.listeners[type]) this.listeners[type] = [];
        this.listeners[type].push(fn);
    }}
    dispatch(type) {{
        (this.listeners[type] || []).forEach((fn) => fn({{ type, target: this }}));
    }}
    append(...nodes) {{
        nodes.forEach((node) => {{
            if (node.parentElement) node.remove();
            node.parentElement = this;
            this.children.push(node);
        }});
    }}
    appendChild(node) {{ this.append(node); return node; }}
    remove() {{
        if (!this.parentElement) return;
        this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
        this.parentElement = null;
    }}
    getContext() {{
        const self = this;
        return {{
            fillStyle: '#000',
            fillRect() {{ self.fillCalls += 1; }},
            drawImage() {{ self.drawCalls += 1; }},
        }};
    }}
    querySelectorAll(sel) {{
        if (sel === 'video') return this.children.filter((c) => c.tagName === 'VIDEO');
        if (sel === 'canvas[data-live]') return this.children.filter((c) => c.tagName === 'CANVAS' && c.dataset.live);
        return [];
    }}
}}

const wallpaper = new FakeElement('div');
wallpaper.id = 'wallpaper';
const view = new FakeElement('main');
const body = new FakeElement('body');
body.append(wallpaper, view);

const doc = {{
    hidden: false,
    documentElement: new FakeElement('html'),
    body,
    createElement: (tag) => new FakeElement(tag),
    getElementById: (id) => {{
        if (id === 'wallpaper') return wallpaper;
        if (id === 'liveDeck') return body.children.find((c) => c.id === 'liveDeck') || null;
        return null;
    }},
}};

const canvasWall = new FakeElement('canvas');
canvasWall.dataset.live = 'ks-pc-dd99';
canvasWall.dataset.index = '0';
const canvasSide = new FakeElement('canvas');
canvasSide.dataset.live = 'ks-pc-dd99';
canvasSide.dataset.index = '1';
view.append(canvasWall, canvasSide);

let livePos = 50.0;
const state = {{
    leader_media: [
        {{ name: 'main.mp4', duration: 152.0 }},
        {{ name: 'side.mp4', duration: 152.0 }},
        {{ name: 'other.mp4', duration: 152.0 }},
    ],
    devices: [
        {{
            device_id: 'ks-pc-dd99',
            role: 'leader',
            online: true,
            is_playing: true,
            video_file: 'main.mp4',
            displays: {{
                mode: 'separate',
                loop: 'together',
                list: [
                    {{ output: 'HDMI-A-0', film: 'main.mp4', main: true }},
                    {{ output: 'DisplayPort-1', film: 'side.mp4', main: false }},
                ],
            }},
        }},
    ],
}};

const context = vm.createContext({{
    window: {{
        matchMedia: () => ({{ matches: false }}),
        devicePixelRatio: 1,
    }},
    document: doc,
    performance: {{ now: () => nowMs }},
    fetch: () => Promise.resolve({{ json: () => Promise.resolve({{ this_computer: true }}) }}),
    view,
    state,
    deviceById: (id) => state.devices.find((d) => d.device_id === id) || null,
    timekeeper: () => state.devices.find((d) => d.role === 'leader'),
    livePosition: () => livePos,
    Displays: {{
        moments: (dev) => dev.displays.list.map((d) => ({{ name: d.film, at: livePos, dark: false }})),
    }},
    Map, Set, WeakMap, Promise, Math, Number, Boolean, String, Object, Array, encodeURIComponent,
}});

const liveCode = fs.readFileSync({json.dumps(str(JS_DIR / "live.js"))}, 'utf8');
vm.runInContext(liveCode + '\\nglobalThis.Live = Live;', context);

async function run() {{
    // Wait for /api/access promise microtask
    await new Promise((r) => setTimeout(r, 0));

    // Tick 1: opens main.mp4 and side.mp4, places them in DOM.
    Live = context.Live;
    Live.tick(true);

    const deck = doc.getElementById('liveDeck');
    assert.ok(deck, 'liveDeck should be created');
    const wallVideos = wallpaper.querySelectorAll('video');
    const deckVideos = deck.querySelectorAll('video');
    assert.strictEqual(wallVideos.length, 1, 'wallpaper holds main video');
    assert.strictEqual(deckVideos.length, 1, 'liveDeck holds side video');

    const mainVideo = wallVideos[0];
    const sideVideo = deckVideos[0];
    mainVideo.dispatch('loadedmetadata');
    sideVideo.dispatch('loadedmetadata');
    mainVideo.readyState = 4;
    sideVideo.readyState = 4;
    mainVideo.dispatch('canplay');
    sideVideo.dispatch('canplay');

    // Initial sync seeks once to 50.0.
    Live.tick(true);
    assert.strictEqual(mainVideo.seekCount, 1, 'initial sync performs 1 seek');
    assert.strictEqual(mainVideo.currentTime, 50.0);
    assert.strictEqual(canvasWall.hidden, false);
    assert.strictEqual(canvasSide.hidden, false);
    assert.strictEqual(wallpaper.classList.contains('is-moving'), true);
    assert.strictEqual(canvasWall.drawCalls, 1, 'first frame drawn');

    // Simulate 400ms seek lag (target moved to 50.4 while video finished seek at 50.0).
    nowMs += 400;
    livePos = 50.4;
    mainVideo.dispatch('seeked');
    Live.tick(true);
    assert.strictEqual(mainVideo.seekCount, 1, 'must NOT re-seek for 400ms lag');
    assert.ok(mainVideo.playbackRate > 1.0, 'must speed up playbackRate smoothly');

    // Simulate brief readyState dip while seeking: canvas & wallpaper stay visible!
    mainVideo.seeking = true;
    mainVideo.readyState = 1;
    nowMs += 50;
    livePos = 50.45;
    Live.tick(true);
    assert.strictEqual(canvasWall.hidden, false, 'canvas must stay visible during seek dip');
    assert.strictEqual(wallpaper.classList.contains('is-moving'), true, 'wallpaper stays moving during seek dip');
    assert.strictEqual(canvasWall.drawCalls, 1, 'does not redraw while seeking');

    // Same currentTime on consecutive animation frames skips redundant drawImage.
    mainVideo.seeking = false;
    mainVideo.readyState = 4;
    Live.tick(true);
    const drawsAfterFrame = canvasWall.drawCalls;
    Live.tick(true);
    assert.strictEqual(canvasWall.drawCalls, drawsAfterFrame, 'skips redundant drawImage at same currentTime');

    // Circular wraparound: video at 151.9s, live target at 0.1s -> +0.2s behind, NO hard seek!
    mainVideo._currentTime = 151.9;
    livePos = 0.1;
    nowMs += 200;
    Live.tick(true);
    assert.strictEqual(mainVideo.seekCount, 1, 'loop wraparound 151.9 -> 0.1 must not hard seek');
    assert.ok(mainVideo.playbackRate > 1.0, 'loop wraparound treats 0.1 as +0.2s ahead');

    // Large drift (>2.0s) triggers hard seek only after 3000ms cooldown.
    livePos = 60.0;
    nowMs += 500;
    Live.tick(true);
    assert.strictEqual(mainVideo.seekCount, 1, 'cooldown blocks hard seek before 3s');
    nowMs += 3000;
    Live.tick(true);
    assert.strictEqual(mainVideo.seekCount, 2, 'hard seek happens after 3s cooldown');

    // Deadband <= 0.12s resets playbackRate to 1.
    mainVideo._currentTime = 59.95;
    livePos = 60.0;
    nowMs += 100;
    Live.tick(true);
    assert.strictEqual(mainVideo.playbackRate, 1, 'within deadband playbackRate resets to 1');

    // Switch wallpaper video to other.mp4 while main.mp4 stays on canvasWall?
    // Move leader video_file to other.mp4 while side display keeps main.mp4:
    state.devices[0].video_file = 'other.mp4';
    state.devices[0].displays.list[0].film = 'other.mp4';
    state.devices[0].displays.list[1].film = 'main.mp4';
    Live.tick(true);
    assert.strictEqual(wallpaper.querySelectorAll('video').length, 1, 'wallpaper never stacks multiple videos');
    assert.strictEqual(deck.querySelectorAll('video').length, 1, 'previous wallpaper video returns to liveDeck');

    console.log(JSON.stringify({{ ok: true }}));
}}
run().catch((err) => {{ console.error(err); process.exit(1); }});
"""
        self.assertEqual(run_node(script), {"ok": True})

    def test_timeline_shows_displays_and_switches_preview(self):
        script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeState() {{
    return {{
        leader_media: [
            {{ name: 'noodles-middle-sound_pi5_hevc.mp4', duration: 152.03 }},
            {{ name: 'noodles-left_pi5_hevc.mp4', duration: 152.03 }},
            {{ name: 'noodles-right_pi4_h264.mp4', duration: 152.03 }},
        ],
        devices: [
            {{
                device_id: 'ks-pc-dd99',
                label: 'ks-pc-dd99',
                role: 'leader',
                ip: '192.168.178.23',
                status: 'leader',
                online: true,
                is_playing: true,
                position: 10,
                duration: 152.03,
                video_file: 'noodles-middle-sound_pi5_hevc.mp4',
                config: {{ values: {{ sync_mode: 'udp' }} }},
                displays: {{
                    mode: 'separate',
                    loop: 'together',
                    films: {{ 'DisplayPort-1': 'noodles-left_pi5_hevc.mp4' }},
                    list: [
                        {{ output: 'HDMI-A-0', model: 'GRUNDIG TV', width: 1920, height: 1080, film: 'noodles-middle-sound_pi5_hevc.mp4', main: true }},
                        {{ output: 'DisplayPort-1', model: 'SyncMaster', width: 1920, height: 1080, film: 'noodles-left_pi5_hevc.mp4', main: false }},
                    ],
                }},
            }},
            {{
                device_id: 'ks-pi-2457',
                label: 'ks-pi-2457',
                role: 'collaborator',
                ip: '192.168.178.30',
                status: 'syncing',
                online: true,
                sync_deviation: 0.004,
                video_file: 'noodles-right_pi4_h264.mp4',
                config: {{ values: {{ sync_mode: 'udp' }} }},
                displays: {{
                    mode: 'mirror',
                    loop: 'together',
                    films: {{}},
                    list: [
                        {{ output: 'HDMI-2', model: 'SMT24A350', width: 1920, height: 1080, film: 'noodles-right_pi4_h264.mp4', main: true }},
                    ],
                }},
            }},
        ],
    }};
}}

// Parse simple HTML snippets produced by timeline.js into lightweight queryable nodes.
function createHarness(initialState) {{
    const docListeners = {{}};
    const winListeners = {{}};
    const state = initialState;

    function parseAttributes(raw) {{
        const attrs = {{}};
        const re = /([a-zA-Z0-9_-]+)(?:="([^"]*)")?/g;
        let m;
        while ((m = re.exec(raw)) !== null) {{
            attrs[m[1]] = m[2] !== undefined ? m[2] : '';
        }}
        return attrs;
    }}

    class Node {{
        constructor(tag, attrs = {{}}, parent = null) {{
            this.tagName = tag.toUpperCase();
            this.attrs = attrs;
            this.parentElement = parent;
            this.children = [];
            this._text = '';
            this.style = {{}};
            this.dataset = {{}};
            this.hidden = 'hidden' in attrs;
            this.disabled = 'disabled' in attrs;
            this.clientWidth = 640;
            this.className = attrs.class || '';
            Object.keys(attrs).forEach((k) => {{
                if (k.startsWith('data-')) {{
                    const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
                    this.dataset[camel] = attrs[k];
                }}
            }});
        }}
        get classList() {{
            const self = this;
            const list = {{
                contains: (c) => self.className.split(/\\s+/).includes(c),
                add: (c) => {{ if (!list.contains(c)) self.className = (self.className + ' ' + c).trim(); }},
                remove: (c) => {{ self.className = self.className.split(/\\s+/).filter((x) => x !== c).join(' '); }},
                toggle: (c, f) => {{
                    const on = f === undefined ? !list.contains(c) : Boolean(f);
                    if (on) list.add(c); else list.remove(c);
                }},
            }};
            return list;
        }}
        set innerHTML(html) {{
            this._rawHtml = html;
            this.children = [];
            this._text = '';
            const tagRe = /<(\\/?)([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
            const stack = [this];
            const voidTags = new Set(['input', 'img', 'br', 'hr', 'meta', 'link']);
            let match;
            while ((match = tagRe.exec(html)) !== null) {{
                if (match[4] !== undefined) {{
                    stack[stack.length - 1]._text += match[4];
                    continue;
                }}
                const [, closing, tag, attrStr] = match;
                if (closing) {{
                    if (stack.length > 1) stack.pop();
                }} else {{
                    const node = new Node(tag, parseAttributes(attrStr), stack[stack.length - 1]);
                    stack[stack.length - 1].children.push(node);
                    if (!voidTags.has(tag.toLowerCase()) && !attrStr.trim().endsWith('/')) {{
                        stack.push(node);
                    }}
                }}
            }}
        }}
        get innerHTML() {{ return this._rawHtml || ''; }}
        set textContent(t) {{ this._text = String(t); }}
        get textContent() {{
            return (this._text + this.children.map((c) => c.textContent).join('')).replace(/\\s+/g, ' ').trim();
        }}
        getAttribute(k) {{ return this.attrs[k] ?? null; }}
        setAttribute(k, v) {{ this.attrs[k] = String(v); }}
        toggleAttribute(k, f) {{ if (f) this.attrs[k] = ''; else delete this.attrs[k]; }}
        addEventListener() {{}}
        focus() {{}}
        contains(n) {{ return n === this || this.children.some((c) => c.contains(n)); }}
        matches(sel) {{
            const tagMatch = sel.match(/^([a-zA-Z0-9-]+)/);
            const attrMatch = sel.match(/\\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\\]/);
            const classMatch = sel.match(/\\.([a-zA-Z0-9_-]+)/);
            if (tagMatch && this.tagName !== tagMatch[1].toUpperCase()) return false;
            if (attrMatch) {{
                const [, k, v] = attrMatch;
                if (!(k in this.attrs)) return false;
                if (v !== undefined && this.attrs[k] !== v) return false;
            }}
            if (classMatch && !this.classList.contains(classMatch[1])) return false;
            return Boolean(tagMatch || attrMatch || classMatch);
        }}
        closest(sel) {{
            let cur = this;
            while (cur) {{
                if (cur.matches && cur.matches(sel)) return cur;
                cur = cur.parentElement;
            }}
            return null;
        }}
        querySelectorAll(sel) {{
            const parts = sel.split(' ').filter(Boolean);
            const out = [];
            const walk = (n) => {{
                n.children.forEach((c) => {{
                    if (parts.length === 1 && c.matches(parts[0])) out.push(c);
                    else if (parts.length === 2 && c.matches(parts[1]) && c.parentElement?.closest(parts[0])) out.push(c);
                    walk(c);
                }});
            }};
            walk(this);
            return out;
        }}
        querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }}
    }}

    const view = new Node('main');
    const doc = {{
        title: '',
        activeElement: null,
        documentElement: {{ dataset: {{ mode: 'advanced' }} }},
        addEventListener: (t, fn) => {{ (docListeners[t] ||= []).push(fn); }},
        querySelector: (s) => view.querySelector(s),
    }};
    const win = {{
        setTimeout: () => 1,
        addEventListener: (t, fn) => {{ (winListeners[t] ||= []).push(fn); }},
        getComputedStyle: () => ({{ paddingLeft: '0', paddingRight: '0' }}),
        crypto: {{ getRandomValues: (a) => a.fill(1) }},
    }};

    const ctx = vm.createContext({{
        window: win,
        document: doc,
        performance: {{ now: () => 1000 }},
        CSS: {{ escape: (s) => s }},
        view,
        state,
        route: {{ name: 'schedule' }},
        connected: true,
        transportRequest: null,
        IN_SYNC_SECONDS: 0.04,
        esc: (v) => String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
        screens: () => state.devices,
        deviceById: (id) => state.devices.find((d) => d.device_id === id) || null,
        roleKey: (r) => r,
        statusKey: (d) => (d.online ? (d.role === 'leader' ? 'leading' : 'syncing') : 'offline'),
        statusLabel: (d) => (d.online ? (d.role === 'leader' ? 'Playing' : 'In sync') : 'Check its power'),
        fmtDeviation: (v) => `${{(Number(v || 0) * 1000).toFixed(1)}} ms`,
        videoTitle: (f) => String(f || '').replace(/\\.[^.]+$/, ''),
        videoLabel: (f) => String(f || ''),
        videoLength: (d) => Number(d?.duration) || 152.03,
        showIsPlaying: () => true,
        livePosition: () => 10,
        thumbnailUrl: (d, f) => `/api/thumbnail?filename=${{encodeURIComponent(f || d?.video_file || '')}}`,
        copyOfferHtml: () => '',
        refreshCopyOffers: () => {{}},
        renamedTo: () => null,
        postJson: (url) => {{
            if (url === '/api/schedule/request') {{
                return Promise.resolve({{ status: 'ok', layers: [], cues: [], editable: true, osc_enabled: true, protocols: ['osc', 'midi'] }});
            }}
            return Promise.resolve({{ status: 'ok' }});
        }},
        toast: () => {{}},
        sendTransport: () => Promise.resolve(),
        Map, Set, Array, Object, Number, Boolean, String, Math, JSON, Date, Promise, Error, encodeURIComponent,
    }});

    for (const file of ['cues.js', 'timeline.js', 'displays.js']) {{
        const code = fs.readFileSync({json.dumps(str(JS_DIR))} + '/' + file, 'utf8');
        const exportName = file === 'cues.js' ? 'Cues' : file === 'timeline.js' ? 'Timeline' : 'Displays';
        vm.runInContext(code + `\\nglobalThis.${{exportName}} = ${{exportName}};`, ctx);
    }}
    return {{ ctx, view, docListeners, state }};
}}

async function run() {{
    // 1. Multi-display leader + single-display collaborator => 3 display buttons.
    const h = createHarness(makeState());
    h.ctx.Timeline.render();
    await new Promise((r) => setTimeout(r, 0));

    const buttons = h.view.querySelectorAll('[data-tl="screen"]');
    assert.strictEqual(buttons.length, 3, 'should list 3 displays across 2 devices');
    const labelOf = (btn) => btn.querySelectorAll('span')[2].textContent;
    assert.strictEqual(labelOf(buttons[0]), 'GRUNDIG TV');
    assert.strictEqual(buttons[0].querySelector('.tl-screen-host').textContent, 'ks-pc-dd99');
    assert.strictEqual(labelOf(buttons[1]), 'SyncMaster');
    assert.strictEqual(buttons[1].querySelector('.tl-screen-host').textContent, 'ks-pc-dd99');
    assert.strictEqual(labelOf(buttons[2]), 'SMT24A350');
    assert.strictEqual(buttons[2].querySelector('.tl-screen-host').textContent, 'ks-pi-2457');
    assert.strictEqual(buttons[0].getAttribute('aria-pressed'), 'true', 'leader main display selected first');

    // Clicking the second display switches video src, poster, side title, and facts.
    h.docListeners.click.forEach((fn) => fn({{ target: buttons[1] }}));
    const afterButtons = h.view.querySelectorAll('[data-tl="screen"]');
    assert.strictEqual(afterButtons[1].getAttribute('aria-pressed'), 'true');
    const videoEl = h.view.querySelector('[data-tl-video]');
    assert.ok(videoEl.attrs.src.includes('noodles-left_pi5_hevc.mp4'), 'video switches to DisplayPort-1 film');
    assert.ok(videoEl.attrs.poster.includes('noodles-left_pi5_hevc.mp4'), 'poster switches to DisplayPort-1 film');
    assert.strictEqual(h.view.querySelector('.tl-title').textContent, 'SyncMaster');
    const factsText = h.view.querySelector('[data-tl-facts]').textContent;
    assert.ok(factsText.includes('DisplayPort-1, 1920×1080'), 'Output fact shows secondary display');
    assert.ok(factsText.includes('noodles-left_pi5_hevc.mp4'), 'File fact shows secondary display film');

    // 2. Single device with 2 identical monitors => 2 disambiguated display buttons.
    const twinState = makeState();
    twinState.devices = [twinState.devices[0]];
    twinState.devices[0].displays.list[1].model = 'GRUNDIG TV';
    const h2 = createHarness(twinState);
    h2.ctx.Timeline.render();
    await new Promise((r) => setTimeout(r, 0));
    const twinButtons = h2.view.querySelectorAll('[data-tl="screen"]');
    assert.strictEqual(twinButtons.length, 2, 'single device with 2 displays shows nav');
    assert.strictEqual(labelOf(twinButtons[0]), 'GRUNDIG TV (HDMI-A-0)');
    assert.strictEqual(labelOf(twinButtons[1]), 'GRUNDIG TV (DisplayPort-1)');

    // 3. Device reporting no displays falls back cleanly to device name.
    const legacyState = makeState();
    delete legacyState.devices[1].displays;
    const h3 = createHarness(legacyState);
    h3.ctx.Timeline.render();
    await new Promise((r) => setTimeout(r, 0));
    const legacyButtons = h3.view.querySelectorAll('[data-tl="screen"]');
    assert.strictEqual(legacyButtons.length, 3);
    assert.strictEqual(labelOf(legacyButtons[2]), 'ks-pi-2457');
    assert.strictEqual(legacyButtons[2].querySelector('.tl-screen-host'), null);

    // Exports Displays.list and Displays.name.
    assert.strictEqual(typeof h.ctx.Displays.list, 'function');
    assert.strictEqual(typeof h.ctx.Displays.name, 'function');

    console.log(JSON.stringify({{ ok: true }}));
}}
run().catch((err) => {{ console.error(err); process.exit(1); }});
"""
        self.assertEqual(run_node(script), {"ok": True})


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(NODE, "node is required to execute JS unit tests")
class TestSubtitlesJs(unittest.TestCase):
    SCRIPT = f"""
const fs = require('fs');
const vm = require('vm');
const dir = {json.dumps(str(JS_DIR))};
const code = fs.readFileSync(dir + '/displays.js', 'utf8') + '\\n' + fs.readFileSync(dir + '/subtitles.js', 'utf8')
    + '\\n;this.Subtitles = Subtitles;';
const sent = [];
const ctx = {{ console, Date, JSON, videoTitle: (name) => name, postJson: async (path, body) => sent.push([path, body]) }};
vm.createContext(ctx);
vm.runInContext(code, ctx);
const S = ctx.Subtitles;
const screen = (id, values, extra = {{}}) => ({{ device_id: id, online: true,
    config: {{ values, fields: [{{ key: 'subtitles_on' }}] }}, ...extra }});
const out = {{}};
"""

    def run_js(self, body):
        return run_node(self.SCRIPT + body + "\nconsole.log(JSON.stringify(out));")

    def test_groups_languages_and_the_all_switch(self):
        out = self.run_js("""
const files = [
  { name: 'B.de.srt', video: 'B.mp4', language: 'German', spoken: false },
  { name: 'A.en.srt', video: 'A.mp4', language: 'English', spoken: true },
  { name: 'A.de.srt', video: 'A.mp4', language: 'German', spoken: false },
  { name: 'x.srt', video: '', language: 'x.srt', spoken: false },
];
out.order = S.groups(files).map((g) => g.video);
out.languages = S.languagesOf(files, 'A.mp4');
out.none = S.languagesOf(files, 'C.mp4');
out.spoken = [S.hasSpoken(files, 'A.mp4'), S.hasSpoken(files, 'B.mp4')];
const a = screen('a', { subtitles_on: true }), b = screen('b', { subtitles_on: false });
const old = { device_id: 'o', online: true, config: { values: {}, fields: [{ key: 'video_file' }] } };
out.all = [S.allOn([a, old]), S.allOn([a, b]), S.allOn([old]), S.supported(old), S.supported({ ...a, device_id: 'remote-leader' })];
""")
        self.assertEqual(out["order"], ["A.mp4", "B.mp4", ""])
        self.assertEqual(out["languages"], "English, German")
        self.assertEqual(out["none"], "")
        self.assertEqual(out["spoken"], [True, False])
        self.assertEqual(out["all"], [True, False, False, False, False])

    def test_updates_are_subtitle_keys_only_and_split_by_display(self):
        out = self.run_js("""
const mixed = screen('m', { subtitle_file: 'A.en.srt' }, {
  displays: { mode: 'separate', list: [
    { output: 'HDMI-1', model: 'Left', main: true, film: 'A.mp4' },
    { output: 'HDMI-2', model: 'Right', main: false, film: 'B.mp4' }], subtitles: { 'HDMI-2': 'B.de.srt' } } });
const rows = S.rows(mixed);
out.rows = rows.map((r) => [r.output, r.main, r.name]);
out.files = rows.map((r) => S.fileOf(mixed, r));
out.main = S.updatesFor(mixed, rows[0], 'A.de.srt');
out.other = S.updatesFor(mixed, rows[1], 'B.fr.srt');
out.cleared = S.updatesFor(mixed, rows[1], '');
const mirrored = screen('n', { subtitle_file: 'A.en.srt' }, { displays: { mode: 'mirror', list: [] } });
out.mirror = S.rows(mirrored).map((r) => [r.output, r.main]);
""")
        self.assertEqual(out["rows"], [["HDMI-1", True, "Left"], ["HDMI-2", False, "Right"]])
        self.assertEqual(out["files"], ["A.en.srt", "B.de.srt"])
        self.assertEqual(out["main"], {"subtitle_file": "A.de.srt"})
        self.assertEqual(json.loads(out["other"]["display_subtitles"]), {"HDMI-2": "B.fr.srt"})
        self.assertEqual(out["cleared"], {"display_subtitles": "{}"})
        self.assertEqual(out["mirror"], [["", True]])

    def test_a_choice_shows_at_once_until_the_screen_reports_it(self):
        out = run_node(self.SCRIPT + """
(async () => {
  const a = screen('a', { subtitles_on: false });
  await S.save(a, { subtitles_on: true });
  out.sent = sent;
  out.now = S.isOn(a);
  S.settle([a]);
  out.kept = S.isOn(a);
  S.settle([screen('a', { subtitles_on: true })]);
  out.after = S.isOn(a);
  console.log(JSON.stringify(out));
})();
""")
        self.assertEqual(out["sent"], [["/api/subtitles/save", {"device_id": "a", "updates": {"subtitles_on": True}}]])
        self.assertEqual((out["now"], out["kept"], out["after"]), (True, True, False))
