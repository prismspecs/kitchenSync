/* The timeline editor: one line, the cues on it, and the layers they belong to.
   Design: .agents/skills/ksync-interface-design, "The editor".

   What a cue sends is in cues.js. Uses the state, requests and wording helpers of app.js. State polls only
   refresh words and dots; they never rebuild what someone is editing. */

const Timeline = (() => {
    const DRAG_THRESHOLD_PX = 4;
    const MAX_PX_PER_SECOND = 320;
    const LABEL_INSET_PX = 11;      // a cue's label starts this far left of its moment
    const UNDO_STEPS = 60;
    let schedule = null;            // what the leader sent: status, layers, cues, editable, osc_enabled
    let knowsLayers = false;        // older versions of kSync keep only the cues
    let leaderId = null;
    let loading = false;
    let loadedAt = 0;
    let savedAs = '';               // fingerprint of what the leader has
    let dirty = false;
    let saving = false;
    let note = '';                  // what saving led to
    let undoSteps = [];
    let found = [];                 // the bulbs the last find saw: { mac, host, model, on }
    let findState = 'not yet';      // not yet, looking, done or failed
    let findMessage = '';           // why the last find failed, in the leader's words
    const blinking = new Set();     // bulbs asked to blink, waiting for the answer

    let displayKey = null;          // whose display picture is shown ("device_id\noutput")
    let selectedId = null;          // the cue whose form is open
    let selectedLayer = null;       // or the layer, by name
    let freshId = null;             // a new cue whose command nobody has touched
    let length = 60;                // seconds the line covers
    let zoom = 1;                   // 1 shows the whole video
    let playhead = 0;
    let following = true;           // the playhead rides along with the running show
    let previewing = false;         // the picture plays on this computer only

    let builtKey = '';
    let drag = null;
    let scrub = null;
    let editedField = null;
    let suppressClick = false;
    let pictureLinked = false;
    let pictureSynced = false;
    let pictureSeekAt = 0;
    let pictureStarting = false;
    let picturePlayAt = 0;
    let riding = true;              // a zoomed-in line scrolls along with the show
    let scrolledAt = 0;             // when this code, not a person, last scrolled
    let zoomAnchor = null;          // { x, time, at } during one turn of the wheel
    let sentPlaying = false;        // for devices that do not report what they do
    let spans = [];                 // { lane, from, to } while something is switched on
    let drift = [];                 // { screen, at, value } over the last pass of the video

    const icon = (path) => `<svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="2"><path d="${path}"/></svg>`;
    const PLUS = icon('M7 1v12M1 7h12');
    const ARROW_UP = icon('M7 13V2M2 7l5-5 5 5');
    const ARROW_DOWN = icon('M7 1v11M2 7l5 5 5-5');

    const find = (selector) => view.querySelector(selector);
    const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
    const cues = () => (Array.isArray(schedule?.cues) ? schedule.cues : []);
    const cueById = (id) => cues().find((cue) => cue.id === id) || null;
    const layers = () => (Array.isArray(schedule?.layers) ? schedule.layers : []);
    const layerNamed = (name) => layers().find((layer) => layer.name === name) || null;
    const cuesOn = (name) => cues().filter((cue) => cue.lane === name);
    const writable = () => schedule?.editable !== false;
    const leader = () => screens().find((device) => roleKey(device.role) === 'leader') || null;
    const playingNow = () => (transportRequest ? transportRequest.playing : showIsPlaying() ?? sentPlaying);

    /* Every display across all screens, or the screen itself when it reports none. */
    function displayEntries() {
        const entries = [];
        screens().forEach((device) => {
            const attached = Displays.list(device);
            if (attached.length) {
                attached.forEach((display, index) => {
                    entries.push({
                        key: `${device.device_id}\n${display.output}`,
                        device,
                        deviceId: device.device_id,
                        output: display.output,
                        display,
                        name: Displays.name(device, display.output),
                        film: display.film || device.video_file || '',
                        main: display.main !== false,
                        index,
                    });
                });
            } else {
                entries.push({
                    key: `${device.device_id}\n`,
                    device,
                    deviceId: device.device_id,
                    output: '',
                    display: null,
                    name: screenName(device),
                    film: device.video_file || '',
                    main: true,
                    index: 0,
                });
            }
        });
        return entries;
    }

    function activeDisplay() {
        const entries = displayEntries();
        if (displayKey) {
            const direct = entries.find((entry) => entry.key === displayKey);
            if (direct) return direct;
            const splitAt = displayKey.indexOf('\n');
            const oldId = splitAt >= 0 ? displayKey.slice(0, splitAt) : displayKey;
            const output = splitAt >= 0 ? displayKey.slice(splitAt + 1) : '';
            const nextId = typeof renamedTo === 'function' ? renamedTo(oldId) : null;
            if (nextId) {
                const renamed = entries.find((entry) => entry.deviceId === nextId && entry.output === output)
                    || entries.find((entry) => entry.deviceId === nextId);
                if (renamed) {
                    displayKey = renamed.key;
                    return renamed;
                }
            }
        }
        const leaderEntry = entries.find((entry) => entry.deviceId === leaderId && entry.main)
            || entries.find((entry) => entry.deviceId === leaderId)
            || entries[0];
        if (leaderEntry) return leaderEntry;
        const fallback = deviceById(leaderId);
        return fallback ? {
            key: `${fallback.device_id}\n`,
            device: fallback,
            deviceId: fallback.device_id,
            output: '',
            display: null,
            name: screenName(fallback),
            film: fallback.video_file || '',
            main: true,
            index: 0,
        } : null;
    }

    function setText(selector, text) {
        const el = find(selector);
        if (el && el.textContent !== text) el.textContent = text;
    }

    /* From the moment something is turned on until it is turned off. Things that
       are never turned off (a scene number, a single message) get no span. */
    function findSpans() {
        const targets = new Map();
        [...cues()].sort((a, b) => a.time - b.time).forEach((cue) => {
            const key = `${cue.lane}\n${Cues.target(cue)}`;
            if (!targets.has(key)) targets.set(key, []);
            targets.get(key).push(cue);
        });
        const found = [];
        targets.forEach((list) => {
            let from = null;
            list.forEach((cue) => {
                const on = Cues.switches(cue);
                if (on && from === null) from = cue.time;
                if (on === false && from !== null) {
                    found.push({ lane: cue.lane, from, to: cue.time });
                    from = null;
                }
            });
        });
        return found;
    }

    /* ---------- Reading and writing what people type ---------- */

    function formatMoment(seconds) {
        const total = Math.round(Math.max(0, Number(seconds) || 0) * 1000) / 1000;
        const minutes = Math.floor(total / 60);
        const rest = (total - minutes * 60).toFixed(3).replace(/\.?0+$/, '');
        const [whole, part] = rest.split('.');
        return `${minutes}:${(whole || '0').padStart(2, '0')}${part ? `.${part}` : ''}`;
    }

    const clock = (seconds) => {
        const total = Math.max(0, Math.floor(seconds));
        return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
    };

    function parseMoment(text) {
        const parts = String(text).trim().replace(',', '.').split(':');
        const numbers = parts.map(Number);
        if (!parts.length || parts.length > 3 || parts.some((part) => !part.trim()) || numbers.some((n) => !Number.isFinite(n) || n < 0)) {
            throw new Error('Write the time as minutes and seconds, like 0:14.5.');
        }
        const seconds = numbers.reduce((total, part) => total * 60 + part, 0);
        if (seconds > 86400) throw new Error('A cue can be at most 24 hours in.');
        return Number(seconds.toFixed(3));
    }

    /* 1, gallery-a, true  or, for anything unusual, JSON. */
    function parseValues(text) {
        const trimmed = text.trim();
        if (!trimmed) return [];
        if (/["[\]{}]/.test(trimmed)) {
            // Quoted text mixed with plain words: quote the plain words first.
            const pieces = trimmed.match(/"(?:[^"\\]|\\.)*"|\[[^\]]*\]|\{[^}]*\}|[^,]+/g) || [];
            try {
                return pieces.map((piece) => piece.trim()).filter(Boolean)
                    .map((piece) => (/^["[{]/.test(piece) ? JSON.parse(piece) : Cues.readValue(piece)));
            } catch {
                throw new Error('Those values cannot be read. Separate them with commas, like 1, gallery-a.');
            }
        }
        return trimmed.split(',').map((piece) => Cues.readValue(piece.trim()));
    }

    function parseTarget(text) {
        const match = text.trim().match(/^([^\s:]+)(?::(\d+))?$/);
        const port = match?.[2] ? Number(match[2]) : 9000;
        if (!match || port < 1 || port > 65535) {
            throw new Error('Write the address it goes to, like 192.168.1.50:9000.');
        }
        return { host: match[1], port };
    }

    function parseWhole(text, low, high, name) {
        const value = Number(text);
        if (text.trim() === '' || !Number.isInteger(value) || value < low || value > high) {
            throw new Error(`${name} is a whole number from ${low} to ${high}.`);
        }
        return value;
    }

    function parseBox(text) {
        const host = text.trim();
        if (host && !/^(\d{1,3}\.){3}\d{1,3}$/.test(host)) throw new Error('Write the address of the box, like 192.168.1.60, or leave it empty.');
        return host;
    }

    function parseLevels(text, channel) {
        const levels = text.split(',').map((part) => parseWhole(part, 0, 255, 'A level'));
        if (channel + levels.length > 513) throw new Error(`There are 512 channels, so at most ${513 - channel} levels fit here.`);
        return levels;
    }

    function parseFade(text) {
        const seconds = Number(text.trim().replace(',', '.') || 0);
        if (!Number.isFinite(seconds) || seconds < 0 || seconds > 3600) throw new Error('A fade is a number of seconds, up to 3600.');
        return seconds;
    }

    function parseBrightness(text) {
        return parseWhole(text, 10, 100, 'Brightness');
    }

    /* ---------- Loading, saving, undo ---------- */

    function newId() {
        // Not randomUUID: browsers withhold it on plain http pages.
        const bytes = window.crypto.getRandomValues(new Uint8Array(5));
        return `c${Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')}`;
    }

    function adopt(response) {
        knowsLayers = Array.isArray(response.layers);
        schedule = response;
        schedule.layers = layers();
        schedule.cues = cues().map((cue) => ({ ...cue, id: cue.id || newId() }));
        Cues.sortIntoLayers(schedule.layers, schedule.cues);
        savedAs = fingerprint(schedule);
        dirty = false;
        dropSelection();
    }

    async function load(deviceId) {
        if (loading) return;
        loading = true;
        try {
            adopt(await postJson('/api/schedule/request', { device_id: deviceId }));
            undoSteps = [];
        } catch (error) {
            // A failed refresh must not throw away the timeline on screen.
            if (schedule?.status !== 'ok' || leaderId !== deviceId) {
                schedule = { status: 'error', message: error.message, layers: [], cues: [] };
            }
        } finally {
            leaderId = deviceId;
            loadedAt = Date.now();
            loading = false;
            builtKey = '';
        }
        if (route.name === 'schedule') render();
    }

    /* The same cue reads the same whatever order its parts were written in.
       Layers are in the order someone gave them, so theirs counts. */
    function fingerprint(contents) {
        const parts = (item) => JSON.stringify(Object.keys(item).sort().map((key) => [key, item[key]]));
        return JSON.stringify([knowsLayers ? contents.layers.map(parts) : [], contents.cues.map(parts).sort()]);
    }

    /* Everything undo has to bring back. */
    const snapshot = () => JSON.stringify({ layers: layers(), cues: cues() });

    /* The open form may belong to something that is gone. */
    function dropSelection() {
        if (!cueById(selectedId)) selectedId = null;
        if (!layerNamed(selectedLayer)) selectedLayer = null;
    }

    async function save() {
        if (!dirty || saving || !writable()) return;
        saving = true;
        refreshStatus();
        const sent = JSON.parse(snapshot());
        if (!knowsLayers) delete sent.layers;
        try {
            await postJson('/api/schedule/save', { device_id: leaderId, ...sent });
            // The leader fetches it by itself. Read it back before saying it is safe.
            let kept = false;
            for (let attempt = 0; attempt < 4 && !kept; attempt += 1) {
                await new Promise((resolve) => { window.setTimeout(resolve, 500); });
                const reply = await postJson('/api/schedule/request', { device_id: leaderId }).catch(() => null);
                kept = Boolean(reply?.cues) && fingerprint(reply) === fingerprint(sent);
            }
            if (!kept) throw new Error(`${screenName(deviceById(leaderId))} did not confirm it`);
            savedAs = fingerprint(sent);
            dirty = fingerprint(schedule) !== savedAs;
            note = showIsPlaying()
                ? 'Saved. The running show keeps its old cues until you stop it and play again.'
                : 'Saved';
        } catch (error) {
            toast(`Not saved: ${error.message}. Your changes are still here.`, 'error');
        } finally {
            saving = false;
            refreshStatus();
        }
    }

    /* Call before every change, so it can be taken back. */
    function remember() {
        undoSteps.push(snapshot());
        if (undoSteps.length > UNDO_STEPS) undoSteps.shift();
        dirty = true;
        note = '';
    }

    function undo() {
        const previous = undoSteps.pop();
        if (!previous) return;
        Object.assign(schedule, JSON.parse(previous));
        dirty = fingerprint(schedule) !== savedAs;
        note = '';
        dropSelection();
        renderSide();
        renderLine();
    }

    /* ---------- Changing cues ---------- */

    function select(id, focus = false) {
        selectedId = id && cueById(id) ? id : null;
        selectedLayer = null;
        renderSide();
        renderLine();
        const cue = cueById(selectedId);
        if (cue && focus) {
            following = false;
            previewing = false;
            playhead = cue.time;
            revealTime(cue.time);
        }
    }

    function addCue(time = playhead, name = null) {
        if (!writable()) return;
        const layer = layerNamed(name ?? cueById(selectedId)?.lane ?? selectedLayer) || layers()[0];
        if (!layer) {
            addLayer();
            return;
        }
        remember();
        const at = Number(clamp(time, 0, length).toFixed(3));
        const cue = { ...Cues.nextCommand(layer, cues(), at), id: newId(), label: '', time: at, lane: layer.name };
        cues().push(cue);
        freshId = cue.id;
        select(cue.id);
        find('[data-tl-field="label"]')?.focus({ preventScroll: true });
    }

    function deleteCue(id = selectedId) {
        const index = cues().findIndex((cue) => cue.id === id);
        if (index < 0 || !writable()) return;
        remember();
        cues().splice(index, 1);
        if (selectedId === id) selectedId = null;
        renderSide();
        renderLine();
        lineEl().focus({ preventScroll: true });
    }

    function moveToLayer(cue, name) {
        const layer = layerNamed(name);
        // A new cue has no command of its own yet. It gets one that fits its layer.
        if (cue.id === freshId) setCommand(cue, Cues.nextCommand(layer, cues(), cue.time));
        // On stays on and off stays off, said in the language of that layer.
        else if (layer.protocol !== Cues.protocolOf(cue)) setCommand(cue, Cues.switchCommand(layer, cues(), Cues.switches(cue) !== false));
        else Cues.connect(layer, cue);
        cue.lane = name;
    }

    /* Replace what a cue sends, and keep the rest of it. */
    function setCommand(cue, command) {
        const { id, time, label, description, lane } = cue;
        Object.keys(cue).forEach((key) => delete cue[key]);
        Object.assign(cue, { id, time, label: label || description || '', lane }, command);
    }

    const CUE_FIELDS = {
        label: (cue, text) => { cue.label = text.trim(); },
        time: (cue, text) => { cue.time = parseMoment(text); },
        lane: moveToLayer,
        address: (cue, text) => {
            const address = text.trim();
            if (!address.startsWith('/') || address.length > 255) throw new Error('An OSC message starts with a slash, like /lights/scene.');
            cue.address = address;
        },
        args: (cue, text) => { cue.args = parseValues(text); },
        command: (cue, type) => { setCommand(cue, Cues.connect(layerNamed(cue.lane), Cues.midi(type, cue.note ?? cue.control))); },
        note: (cue, text) => { cue.note = parseWhole(text, 0, 127, 'A note'); },
        velocity: (cue, text) => { cue.velocity = parseWhole(text, 1, 127, 'Strength'); },
        control: (cue, text) => { cue.control = parseWhole(text, 0, 127, 'A control'); },
        value: (cue, text) => { cue.value = parseWhole(text, 0, 127, 'A value'); },
        values: (cue, text) => { cue.values = parseLevels(text, cue.channel); },
        fade: (cue, text) => { cue.fade = parseFade(text); },
        light: (cue, kind) => {
            if (kind === 'off') {
                cue.brightness = 0;
                return;
            }
            // The cue keeps the look it has; another kind replaces it. Black is off, not a look.
            if (cue[kind] === undefined || (kind === 'color' && cue.color === '#000000')) {
                ['color', 'white', 'scene'].forEach((key) => { delete cue[key]; });
                cue[kind] = { color: '#ffffff', white: 2700, scene: 1 }[kind];
            }
            if (!cue.brightness) cue.brightness = 100;
        },
        color: (cue, text) => {
            if (!/^#[0-9a-f]{6}$/i.test(text.trim())) throw new Error('A colour is six digits after a hash, like #ff3300.');
            cue.color = text.trim().toLowerCase();
        },
        white: (cue, text) => { cue.white = parseWhole(text, 2200, 6500, 'A white'); },
        scene: (cue, text) => { cue.scene = parseWhole(text, 1, 32, 'A scene'); },
        brightness: (cue, text) => { cue.brightness = parseBrightness(text); },
    };

    /* ---------- Changing layers ---------- */

    function selectLayer(name) {
        selectedId = null;
        selectedLayer = layerNamed(name) ? name : null;
        renderSide();
        renderLine();
    }

    function addLayer() {
        if (!writable()) return;
        remember();
        const protocol = layers().at(-1)?.protocol || 'osc';
        const layer = { name: Cues.freeName(layers(), 'New layer'), protocol, ...Cues.newConnection(layers(), protocol) };
        layers().push(layer);
        selectLayer(layer.name);
        const title = find('[data-tl-field="name"]');
        title.scrollIntoView({ block: 'nearest' });
        title.focus({ preventScroll: true });
        title.select();
    }

    function deleteLayer() {
        const layer = layerNamed(selectedLayer);
        if (!layer || !writable()) return;
        remember();
        const count = cuesOn(layer.name).length;
        schedule.layers = layers().filter((other) => other !== layer);
        schedule.cues = cues().filter((cue) => cue.lane !== layer.name);
        selectLayer(null);
        lineEl().focus({ preventScroll: true });
        toast(`Deleted ${layer.name}${count ? ` and its ${count === 1 ? 'cue' : `${count} cues`}` : ''}. Undo brings it back.`);
    }

    function moveLayer(by) {
        const list = layers();
        const from = list.findIndex((layer) => layer.name === selectedLayer);
        if (from < 0 || !list[from + by] || !writable()) return;
        remember();
        list.splice(from + by, 0, ...list.splice(from, 1));
        renderLine();
    }

    function muteLayer() {
        const layer = layerNamed(selectedLayer);
        if (!layer || !writable()) return;
        remember();
        if (layer.muted) delete layer.muted;
        else layer.muted = true;
        renderLine();
    }

    /* Change a layer, and with it every cue on it. */
    function connectLayer(layer, changes) {
        Object.assign(layer, changes);
        cuesOn(layer.name).forEach((cue) => Cues.connect(layer, cue));
    }

    function setProtocol(layer, protocol) {
        if (protocol === layer.protocol) return;
        const own = cuesOn(layer.name);
        const { name, muted } = layer;
        const connection = Cues.newConnection(layers().filter((other) => other !== layer), protocol);
        Object.keys(layer).forEach((key) => delete layer[key]);
        Object.assign(layer, { name, protocol }, muted ? { muted } : {}, connection);
        own.forEach((cue) => setCommand(cue, Cues.command(layer, Cues.switches(cue) !== false)));
    }

    const LAYER_FIELDS = {
        name: (layer, text) => {
            const name = text.trim();
            if (!name) throw new Error('A layer needs a name.');
            if (layers().some((other) => other !== layer && other.name === name)) throw new Error(`There is already a layer called ${name}.`);
            cuesOn(layer.name).forEach((cue) => { cue.lane = name; });
            layer.name = name;
            selectedLayer = name;
        },
        protocol: setProtocol,
        target: (layer, text) => connectLayer(layer, parseTarget(text)),
        midi: (layer, text) => connectLayer(layer, { channel: parseWhole(text, 1, 16, 'A channel') }),
        dmx: (layer, text) => {
            const channel = parseWhole(text, 1, 512, 'A channel');
            const widest = Math.max(1, ...cuesOn(layer.name).map((cue) => cue.values.length));
            if (channel + widest > 513) throw new Error(`Its cues set ${widest} channels, so it can start at ${513 - widest} at most.`);
            connectLayer(layer, { channel });
        },
        universe: (layer, text) => connectLayer(layer, { universe: parseWhole(text, 0, 32767, 'A universe') }),
        box: (layer, text) => connectLayer(layer, { host: parseBox(text) }),
    };

    /* ---------- Forms ---------- */

    /* After a change: one undo step per visit to a field, and the page learns it. */
    function recordChange(before, visit) {
        if (editedField !== visit) {
            undoSteps.push(before);
            if (undoSteps.length > UNDO_STEPS) undoSteps.shift();
            editedField = visit;
        }
        dirty = true;
        note = '';
    }

    /* finished: the person has left the field, so a value that cannot be read is
       now worth mentioning. */
    function editField(input, finished) {
        const item = cueById(selectedId) || layerNamed(selectedLayer);
        const name = input.dataset.tlField;
        if (!item || !writable()) return;
        // Only names follow along letter by letter.
        if (!finished && !['label', 'name'].includes(name)) return;
        const error = find('[data-tl-error]');
        const before = snapshot();
        try {
            (selectedId ? CUE_FIELDS : LAYER_FIELDS)[name](item, input.value);
            error.textContent = '';
            input.removeAttribute('aria-invalid');
        } catch (problem) {
            if (!finished) return;
            error.textContent = problem.message;
            input.setAttribute('aria-invalid', 'true');
            return;
        }
        if (snapshot() !== before) {
            if (!['label', 'time', 'lane'].includes(name)) freshId = null;
            // One undo step per visit to a field, not one per letter.
            recordChange(before, `${selectedId}/${name}`);
            if (['command', 'lane', 'protocol', 'light'].includes(name)) {
                // Other choices, other fields.
                renderSide();
                find(`[data-tl-field="${name}"]${name === 'protocol' ? ':checked' : ''}`)?.focus({ preventScroll: true });
            }
            renderLine();
            refreshForm();
        }
        if (finished) editedField = null;
    }

    async function tryCue() {
        const cue = cueById(selectedId);
        const button = find('[data-tl="try"]');
        if (!cue) return;
        button.disabled = true;
        try {
            const reply = await postJson('/api/schedule/test', { device_id: leaderId, cue });
            toast(reply?.message || `Sent: ${Cues.message(cue)}`);
        } catch (error) {
            toast(`Not sent: ${error.message}`, 'error');
        } finally {
            button.disabled = false;
        }
    }

    /* ---------- Time and pixels ---------- */

    const lineEl = () => find('[data-tl-line]');
    const scrollEl = () => find('[data-tl-scroll]');

    function roomPx() {
        const scroll = scrollEl();
        if (!scroll) return 640;
        const style = window.getComputedStyle(scroll);
        return Math.max(160, scroll.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight));
    }

    const fitScale = () => roomPx() / Math.max(1, length);
    const maxZoom = () => Math.max(1, MAX_PX_PER_SECOND / fitScale());
    const scale = () => fitScale() * zoom;
    const xOf = (time) => clamp(Number(time) || 0, 0, length) * scale();

    function tickStep() {
        const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600];
        return steps.find((step) => step * scale() >= 72) || 7200;
    }

    /* A second when the whole video shows, finer when zoomed in. */
    const snapStep = () => Math.min(1, tickStep() / 10);

    function snap(time, exact) {
        const step = snapStep();
        const value = exact ? time : Math.round(time / step) * step;
        return Number(clamp(value, 0, length).toFixed(3));
    }

    const timeAt = (clientX) => clamp((clientX - lineEl().getBoundingClientRect().left) / scale(), 0, length);

    function scrollLine(px) {
        scrolledAt = performance.now();
        scrollEl().scrollLeft += px;
    }

    function setZoom(value, clientX = null) {
        const scroll = scrollEl();
        if (!scroll) return;
        // Keep the moment under the pointer, or in the middle, where it is.
        const middle = scroll.getBoundingClientRect();
        const x = clientX ?? middle.left + middle.width / 2;
        // Scroll positions are whole pixels, so one turn of the wheel keeps one
        // moment instead of measuring it again at every step.
        if (!zoomAnchor || zoomAnchor.x !== x || performance.now() - zoomAnchor.at > 400) zoomAnchor = { x, time: timeAt(x) };
        zoomAnchor.at = performance.now();
        const { time } = zoomAnchor;
        zoom = clamp(value, 1, maxZoom());
        place();
        scrollLine(lineEl().getBoundingClientRect().left + xOf(time) - x);
    }

    function revealTime(time) {
        const scroll = scrollEl();
        if (!scroll || zoom === 1) return;
        const x = lineEl().getBoundingClientRect().left + xOf(time);
        const box = scroll.getBoundingClientRect();
        if (x < box.left + 24 || x > box.right - 90) scrollLine(x - box.left - box.width * 0.2);
    }

    /* ---------- The page ---------- */

    const screenName = (device) => device?.label || device?.device_id || 'The screen';

    function sayInstead(title, text, button = '') {
        const key = `say:${title}:${text}`;
        if (builtKey === key && find('[data-tl-say]')) return;
        builtKey = key;
        view.innerHTML = `
            <section class="empty tl-say" data-tl-say>
                <h1 class="empty-title">${esc(title)}</h1>
                <p class="empty-text">${esc(text)}</p>
                ${button}
            </section>
        `;
    }

    /* The video of the chosen display, if this computer has a copy. */
    function pictureFile() {
        const file = activeDisplay()?.film;
        return (state.leader_media || []).find((item) => item.name === file) || null;
    }

    function measureLength() {
        const source = deviceById(leaderId);
        const video = videoLength(source);
        // The player and the file can disagree by a few milliseconds.
        if (video) length = Math.abs(video - length) < 0.1 ? length : video;
        else if (source) length = Math.max(60, ...cues().map((cue) => cue.time + 10));
        zoom = clamp(zoom, 1, maxZoom());
    }

    function render() {
        document.title = 'Timeline, kSync';
        const source = leader();
        if (!schedule || (source && source.device_id !== leaderId && !dirty)) {
            if (!source) {
                sayInstead('No show on this network yet',
                    'The timeline lives on the screen that keeps time. Plug it in, and it appears here within about 10 seconds.',
                    '<button class="btn" type="button" data-action="scan">Look again</button>');
            } else {
                sayInstead(`Fetching the timeline from ${screenName(source)}`, 'This takes a moment.');
                load(source.device_id);
            }
            return;
        }
        if (schedule.status !== 'ok') {
            sayInstead('The timeline did not arrive',
                schedule.message || `${screenName(source)} gave no reason.`,
                '<button class="btn" type="button" data-tl="reload">Try again</button>');
            return;
        }

        measureLength();
        const active = activeDisplay();
        const entries = displayEntries();
        const key = JSON.stringify([
            leaderId, active?.key || '', length, writable(), schedule.osc_enabled, active?.film || '', Boolean(pictureFile()),
            entries.map((item) => [item.key, item.name, screenName(item.device), item.film]),
        ]);
        if (!find('[data-tl-root]')) {
            builtKey = '';
            // Somebody may have edited it elsewhere since the last visit.
            if (!dirty && Date.now() - loadedAt > 3000) load(leaderId);
        }
        const typing = find('[data-tl-root]')?.contains(document.activeElement)
            && ['INPUT', 'SELECT'].includes(document.activeElement.tagName);
        if (key !== builtKey && !drag && !scrub && !typing) {
            builtKey = key;
            build();
        }
        collectDrift();
        refresh();
    }

    function build() {
        const file = pictureFile();
        const active = activeDisplay();
        const entries = displayEntries();
        previewing = false;
        view.innerHTML = `
            <section class="tl" data-tl-root>
                <h1 class="sr-only">Timeline</h1>
                <div class="tl-stage">
                    <div class="tl-clock" data-tl-clock aria-hidden="true"></div>
                    ${entries.length > 1 ? `
                        <nav class="tl-screens" aria-label="Displays">
                            ${entries.map((item) => `
                                <button type="button" data-tl="screen" data-key="${esc(item.key)}" data-device="${esc(item.deviceId)}"
                                        aria-pressed="${item.key === active?.key}">
                                    <span class="dot" aria-hidden="true"></span>
                                    <span><span>${esc(item.name)}</span>
                                    ${item.display ? `<small class="tl-screen-host">${esc(screenName(item.device))}</small>` : ''}
                                    <small data-tl-screen-note></small></span>
                                </button>
                            `).join('')}
                        </nav>
                    ` : ''}
                    <div class="tl-picture">
                        ${file ? `
                            <video data-tl-video muted loop playsinline preload="auto" tabindex="-1"
                                   poster="${esc(thumbnailUrl(active?.device, active?.film))}"
                                   src="/api/media/download?filename=${encodeURIComponent(file.name)}"></video>
                        ` : `<div class="tl-nopicture"><p>No picture: this computer has no copy of the video.</p>
                            ${copyOfferHtml(active?.film, active?.device)}</div>`}
                        <div class="tl-picture-controls">
                            <button class="btn" type="button" data-tl="preview" ${file ? '' : 'hidden'}></button>
                            <button class="btn" type="button" data-tl="follow" hidden>Back to the show</button>
                        </div>
                    </div>
                    <section class="tl-side" data-tl-side></section>
                </div>

                <div class="tl-tools">
                    <button class="btn btn-primary" type="button" data-tl="add" ${writable() ? '' : 'disabled'}></button>
                    <p class="tl-note" data-tl-note role="status"></p>
                    <button class="btn" type="button" data-tl="undo">Undo</button>
                    <button class="btn tl-save" type="button" data-tl="save">Save</button>
                </div>

                <div class="tl-transport">
                    <div class="tl-left">
                        <button class="tl-play" type="button" data-tl="play"></button>
                        <div data-tl-lane-names></div>
                    </div>
                    <div class="tl-scroll" data-tl-scroll>
                        <div class="tl-line" data-tl-line role="slider" tabindex="0" aria-label="Moment in the video"
                             aria-valuemin="0" aria-valuemax="${esc(length)}">
                            <span class="tl-done" data-tl-done></span>
                            <span class="tl-now" data-tl-now></span>
                            <span class="tl-head" data-tl-head><output data-tl-flag></output></span>
                            <div data-tl-cues></div>
                        </div>
                        <div class="tl-lanes" data-tl-lanes></div>
                        <div class="tl-ruler" data-tl-ruler aria-hidden="true"></div>
                    </div>
                </div>

                <div class="tl-foot">
                    <p class="tl-hint adv" data-tl-hint></p>
                    <div class="tl-zoom" role="group" aria-label="Zoom">
                        <button class="btn" type="button" data-tl="zoom-out" aria-label="Zoom out">−</button>
                        <input type="range" min="0" max="100" value="0" data-tl-zoom aria-label="Zoom">
                        <button class="btn" type="button" data-tl="zoom-in" aria-label="Zoom in">+</button>
                        <button class="btn" type="button" data-tl="zoom-fit">Whole video</button>
                    </div>
                </div>
            </section>
        `;
        bindPicture();
        bindLine();
        renderSide();
        renderLine();
    }

    /* Beside the picture: the chosen cue or layer, or else the chosen display. */
    function renderSide() {
        const side = find('[data-tl-side]');
        if (!side) return;
        editedField = null;
        const cue = cueById(selectedId);
        const layer = layerNamed(selectedLayer);
        const active = activeDisplay();
        if (layer && !cue && layer.protocol === 'wiz' && findState === 'not yet' && knowsBulbs()) window.setTimeout(findBulbs, 0);
        side.innerHTML = cue ? cueFormHtml(cue) : layer ? layerFormHtml(layer) : `
            <h2 class="tl-title">${esc(active?.name || screenName(active?.device))}</h2>
            <p class="tl-sentence" data-tl-sentence></p>
            <dl class="tl-facts adv" data-tl-facts></dl>
        `;
        refresh();
    }

    function field(name, label, value, { adv = false, extra = '' } = {}) {
        return `
            <div class="tl-field ${adv ? 'adv' : ''}">
                <label for="tl-${name}">${esc(label)}</label>
                <input id="tl-${name}" type="text" autocomplete="off" spellcheck="false" value="${esc(value)}"
                       data-tl-field="${name}" ${extra} ${writable() ? '' : 'disabled'}>
            </div>
        `;
    }

    const whole = { extra: 'inputmode="numeric"' };

    function choice(name, label, options, chosen) {
        return `
            <div class="tl-field">
                <label for="tl-${name}">${esc(label)}</label>
                <select id="tl-${name}" data-tl-field="${name}" ${writable() ? '' : 'disabled'}>
                    ${options.map(([value, text]) => `<option value="${esc(value)}" ${value === chosen ? 'selected' : ''}>${esc(text)}</option>`).join('')}
                </select>
            </div>
        `;
    }

    const titleField = (name, label, value, placeholder) => `
        <input class="tl-title" type="text" data-tl-field="${name}" aria-label="${label}" autocomplete="off" maxlength="${name === 'name' ? 56 : 80}"
               placeholder="${esc(placeholder)}" value="${esc(value)}" ${writable() ? '' : 'disabled'}>
    `;

    function bulbsCommandFields(cue) {
        const light = cue.brightness === 0 || String(cue.color || '').toLowerCase() === '#000000' ? 'off' : Cues.lightOf(cue);
        let look = '';
        if (light === 'color') {
            look = `
                <div class="tl-field">
                    <label for="tl-color">Colour</label>
                    <input id="tl-color" type="color" data-tl-field="color" value="${esc(/^#[0-9a-f]{6}$/i.test(cue.color || '') ? cue.color : '#ffffff')}" ${writable() ? '' : 'disabled'}>
                </div>`;
        } else if (light === 'white') {
            const whites = Cues.WHITES.map(([kelvin, word]) => [String(kelvin), `${word}, ${kelvin} K`]);
            if (!Cues.WHITES.some(([kelvin]) => kelvin === cue.white)) whites.push([String(cue.white), `${cue.white} K`]);
            look = choice('white', 'White', whites, String(cue.white));
        } else if (light === 'scene') {
            look = choice('scene', 'Scene', Cues.SCENES.map((name, at) => [String(at + 1), name]), String(cue.scene));
        }
        return choice('light', 'Light', [['color', 'Colour'], ['white', 'White'], ['scene', 'Scene'], ['off', 'Off']], light)
            + look
            + (light === 'off' ? '' : field('brightness', 'Brightness, 10 to 100', cue.brightness ?? 100, whole))
            + field('fade', 'Fade, in seconds', cue.fade || 0, { extra: 'inputmode="decimal"' });
    }

    /* Only the command. Where it goes belongs to the layer. */
    function commandFields(cue) {
        switch (Cues.protocolOf(cue)) {
            case 'osc': return field('address', 'Message', cue.address || '', { extra: 'placeholder="/lights/scene"' })
                + field('args', 'Values', Cues.formatValues(cue.args), { extra: 'placeholder="1"' });
            case 'dmx': return field('values', 'Level, 0 to 255', cue.values.join(', '), whole)
                + field('fade', 'Fade, in seconds', cue.fade || 0, { extra: 'inputmode="decimal"' });
            case 'wiz': return bulbsCommandFields(cue);
            default:
        }
        const command = Cues.midiCommand(cue);
        return choice('command', 'Command', Object.entries(Cues.MIDI_COMMANDS), command) + {
            note_on: () => field('note', 'Note', cue.note, whole) + field('velocity', 'Strength', cue.velocity ?? 127, whole),
            note_off: () => field('note', 'Note', cue.note, whole),
            control_change: () => field('control', 'Control', cue.control, whole) + field('value', 'Value', cue.value, whole),
        }[command]();
    }

    function cueFormHtml(cue) {
        const off = writable() ? '' : 'disabled';
        const protocol = Cues.protocolOf(cue);
        const canTry = protocol === 'osc' ? schedule.osc_enabled : protocol !== 'wiz' || knowsBulbs();
        return `
            <h2 class="sr-only">Cue</h2>
            ${titleField('label', 'Name of this cue', cue.label || cue.description || '', Cues.autoName(cue))}
            <div class="tl-form">
                ${field('time', 'Time', formatMoment(cue.time))}
                ${choice('lane', 'Layer', layers().map((layer) => [layer.name, layer.name]), cue.lane)}
                ${commandFields(cue)}
            </div>
            <p class="tl-help" data-tl-help></p>
            <p class="tl-error" data-tl-error role="alert"></p>
            <div class="tl-form-actions">
                <button class="btn" type="button" data-tl="try" ${canTry ? off : 'disabled'}>Try it now</button>
                <button class="btn btn-danger" type="button" data-tl="delete" ${off}>Delete</button>
                <button class="btn btn-ghost" type="button" data-tl="done">Done</button>
            </div>
        `;
    }

    const knowsBulbs = () => (schedule?.protocols || []).includes('wiz');
    const bulbName = (mac) => `Bulb ${mac.slice(-4).toUpperCase()}`;

    /* The rows of the bulbs group: the bulbs the layer names, and every bulb found. */
    function bulbsHtml(layer) {
        const own = layer.bulbs || [];
        const macs = [...new Set([...own, ...found.map((bulb) => bulb.mac)])].sort();
        const off = writable() ? '' : 'disabled';
        const rows = macs.map((mac) => {
            const bulb = found.find((item) => item.mac === mac);
            const lost = findState === 'done' && !bulb;
            return `
                <li>
                    <label>
                        <input type="checkbox" data-tl-bulb="${esc(mac)}" ${own.includes(mac) ? 'checked' : ''} ${off}>
                        <span>${esc(bulbName(mac))}</span>
                    </label>
                    <span class="tl-bulb-facts adv">${esc([bulb?.host, bulb?.model].filter(Boolean).join('  ') || mac)}</span>
                    ${lost ? '<span class="tl-bulb-lost">Not found</span>' : ''}
                    <button class="btn" type="button" data-tl="blink" data-mac="${esc(mac)}" ${blinking.has(mac) || !knowsBulbs() ? 'disabled' : ''}>Blink</button>
                </li>`;
        }).join('');
        let help = '';
        if (findState === 'looking') help = 'Looking for bulbs…';
        else if (findState === 'failed' && findMessage) help = findMessage;
        else if (findState === 'failed' || (findState === 'done' && !found.length)) {
            help = 'No bulb answered. Bulbs need to be switched on, on this network, with Allow all controls in the WiZ app\'s Security settings.';
        } else if (!own.length) help = 'None ticked: every bulb kSync finds.';
        return `
            <div class="tl-bulbs-head">
                <span class="tl-bulbs-title" id="tl-bulbs-title">Bulbs</span>
                <button class="btn" type="button" data-tl="find-bulbs" ${findState === 'looking' || !knowsBulbs() ? 'disabled' : ''}>${findState === 'done' || findState === 'failed' ? 'Find again' : 'Find bulbs'}</button>
            </div>
            ${rows ? `<ul class="tl-bulb-list" role="group" aria-labelledby="tl-bulbs-title">${rows}</ul>` : ''}
            ${help ? `<p class="tl-help" role="status">${esc(help)}</p>` : ''}`;
    }

    /* Only the group, so a find finishing never takes focus away from a field. */
    function renderBulbs() {
        const layer = layerNamed(selectedLayer);
        const holder = find('[data-tl-bulbs]');
        if (!layer || !holder || layer.protocol !== 'wiz') return;
        const focused = document.activeElement?.closest?.('[data-tl-bulbs]');
        const key = focused && (focused.dataset.tlBulb || focused.dataset.mac || focused.dataset.tl);
        holder.innerHTML = bulbsHtml(layer);
        if (key) holder.querySelector(`[data-tl-bulb="${CSS.escape(key)}"], [data-mac="${CSS.escape(key)}"], [data-tl="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
    }

    async function findBulbs() {
        if (findState === 'looking') return;
        findState = 'looking';
        renderBulbs();
        try {
            const reply = await postJson('/api/bulbs/find', { device_id: leaderId });
            if (reply.status === 'error') throw new Error(reply.message || '');
            found = Array.isArray(reply.bulbs) ? reply.bulbs : [];
            findState = 'done';
            findMessage = '';
        } catch (error) {
            findState = 'failed';
            findMessage = error.message || '';
        }
        renderBulbs();
    }

    async function blinkBulb(mac) {
        blinking.add(mac);
        renderBulbs();
        try {
            await postJson('/api/bulbs/blink', { device_id: leaderId, mac });
        } catch (error) {
            toast(error.message, 'error');
        } finally {
            blinking.delete(mac);
            renderBulbs();
        }
    }

    function tickBulb(mac, ticked) {
        const layer = layerNamed(selectedLayer);
        if (!layer || !writable()) return;
        const macs = [...new Set([...(layer.bulbs || []), ...found.map((bulb) => bulb.mac)])].sort();
        const bulbs = macs.filter((other) => (other === mac ? ticked : (layer.bulbs || []).includes(other)));
        const before = snapshot();
        connectLayer(layer, { bulbs });
        recordChange(before, `${layer.name}/bulbs`);
        renderLine();
        renderBulbs();
    }

    const connectionFields = {
        wiz: (layer) => `<div class="tl-field is-wide tl-bulbs" data-tl-bulbs>${bulbsHtml(layer)}</div>`,
        osc: (layer) => field('target', 'Send to', `${layer.host}:${layer.port}`),
        midi: (layer) => field('midi', 'MIDI channel', layer.channel, whole),
        dmx: (layer) => field('dmx', 'DMX channel', layer.channel, whole)
            + field('box', 'Address of the box', layer.host, { extra: 'placeholder="Every box"' })
            + field('universe', 'Universe', layer.universe, { adv: true, ...whole }),
    };

    function layerFormHtml(layer) {
        const off = writable() ? '' : 'disabled';
        return `
            <h2 class="sr-only">Layer</h2>
            ${titleField('name', 'Name of this layer', layer.name, 'Name this layer')}
            <fieldset class="tl-kinds">
                <legend>What it sends</legend>
                ${Object.entries(Cues.PROTOCOLS).map(([value, { name, help }]) => {
                    const missing = (value === 'dmx' && !knowsLayers) || (value === 'wiz' && !knowsBulbs());
                    return `
                        <label>
                            <input type="radio" name="tl-protocol" value="${value}" data-tl-field="protocol"
                                   ${value === layer.protocol ? 'checked' : ''} ${missing ? 'disabled' : off}>
                            <strong>${name}</strong>
                            <span>${missing ? 'Needs a kSync update on this screen.' : help}</span>
                        </label>
                    `;
                }).join('')}
            </fieldset>
            <div class="tl-form">${connectionFields[layer.protocol](layer)}</div>
            <p class="tl-help" data-tl-help></p>
            <p class="tl-error" data-tl-error role="alert"></p>
            <div class="tl-form-actions">
                <button class="btn" type="button" data-tl="mute" ${knowsLayers ? '' : 'hidden'} ${off}></button>
                <button class="btn btn-danger" type="button" data-tl="delete-layer" ${off}>Delete</button>
                <button class="btn btn-ghost" type="button" data-tl="done">Done</button>
                <span class="tl-order">
                    <button class="btn" type="button" data-tl="layer-up" aria-label="Move this layer up">${ARROW_UP}</button>
                    <button class="btn" type="button" data-tl="layer-down" aria-label="Move this layer down">${ARROW_DOWN}</button>
                </span>
            </div>
        `;
    }

    /* What follows from the other fields. */
    function refreshForm() {
        const cue = cueById(selectedId);
        const layer = layerNamed(selectedLayer);
        if (cue) {
            find('[data-tl-field="label"]')?.setAttribute('placeholder', Cues.autoName(cue));
            setText('[data-tl-help]', cue.protocol === 'wiz' ? (!Cues.switches(cue) ? 'Off keeps the colour, so the next cue can fade up from it.'
                    : Cues.lightOf(cue) === 'scene' ? 'A scene plays on the bulbs by itself until the next cue.' : '')
                : cue.protocol === 'dmx' ? '0 is off, 255 is full. For a lamp with colours, write one level per channel, like 255, 0, 0.'
                : cue.note >= 60 && cue.note <= 71 ? `Note ${cue.note} is output ${cue.note - 59} on the relay box.` : '');
            const time = find('[data-tl-field="time"]');
            if (time && document.activeElement !== time) time.value = formatMoment(cue.time);
        } else if (layer) {
            setText('[data-tl-help]', ['127.0.0.1', 'localhost'].includes(layer.host)
                ? '127.0.0.1 is the kSync box itself. For another computer or desk, write its address.' : '');
            setText('[data-tl="mute"]', layer.muted ? 'Unmute' : 'Mute');
            const at = layers().indexOf(layer);
            find('[data-tl="layer-up"]').disabled = !writable() || at === 0;
            find('[data-tl="layer-down"]').disabled = !writable() || at === layers().length - 1;
        }
    }

    /* Cues and lanes. Rebuilt after every change to them, never by a poll. */
    function renderLine() {
        const holder = find('[data-tl-cues]');
        if (!holder) return;
        const focused = document.activeElement?.closest?.('[data-tl-cue]');
        const focusKey = focused && [focused.dataset.tlCue, focused.classList.contains('tl-mark')];
        const focusedLayer = document.activeElement?.closest?.('[data-tl-lane-names] [data-name]')?.dataset.name;
        const shown = cues().filter((cue) => cue.time <= length).sort((a, b) => a.time - b.time);

        holder.innerHTML = shown.map((cue) => `
            <button type="button" class="tl-cue ${cue.id === selectedId ? 'is-selected' : ''} ${layerNamed(cue.lane)?.muted ? 'is-muted' : ''}" data-tl-cue="${esc(cue.id)}"
                    aria-label="${esc(`${Cues.name(cue)} at ${formatMoment(cue.time)}`)}" aria-pressed="${cue.id === selectedId}">
                <span class="tl-stop"></span>
                <span class="tl-label"><strong>${esc(Cues.name(cue))}</strong><small><time>${esc(formatMoment(cue.time))}</time>
                    ${cue.label ? `<span class="adv">${esc(Cues.message(cue))}</span>` : ''}</small></span>
            </button>
        `).join('');

        const list = layers();
        const off = writable() ? '' : 'disabled';
        find('[data-tl-lane-names]').innerHTML = list.map(({ name, muted }) => `
            <div class="tl-lane-name ${muted ? 'is-muted' : ''}" data-lane="${esc(name)}">
                <button type="button" class="tl-layer" data-tl="layer" data-name="${esc(name)}" aria-pressed="${name === selectedLayer}"
                        title="${esc(`Change ${name}`)}"><span>${esc(name)}</span>${muted ? '<small>Muted</small>' : ''}</button>
                <button type="button" class="tl-plus" data-tl="add-to" data-name="${esc(name)}" ${off}
                        aria-label="${esc(`Add a cue to ${name}`)}" title="${esc(`Add a cue to ${name}`)}">${PLUS}</button>
            </div>
        `).join('') + `
            <div class="tl-lane-name adv" data-tl-drift-name hidden><span>Drift</span></div>
            <button type="button" class="tl-new-layer" data-tl="add-layer" ${list.length ? off : 'hidden'}>${PLUS}Add a layer</button>
        `;
        find('[data-tl-lanes]').innerHTML = list.map(({ name, muted }) => `
            <div class="tl-lane ${muted ? 'is-muted' : ''} ${name === selectedLayer ? 'is-selected' : ''}" data-lane="${esc(name)}">
                <div data-tl-spans></div>
                ${shown.filter((cue) => cue.lane === name).map((cue) => `
                    <button type="button" class="tl-mark ${cue.id === selectedId ? 'is-selected' : ''}" data-tl-cue="${esc(cue.id)}" tabindex="-1"
                            title="${esc(`${formatMoment(cue.time)}  ${Cues.name(cue)}`)}" aria-label="${esc(`${name}: ${Cues.name(cue)} at ${formatMoment(cue.time)}`)}"></button>
                `).join('')}
            </div>
        `).join('') + `
            <div class="tl-lane tl-drift adv" data-tl-drift hidden>
                <svg role="img" aria-label="How far this screen was from the others" viewBox="0 0 1000 34" preserveAspectRatio="none"><path data-tl-drift-path></path></svg>
            </div>
            ${list.length ? '' : `<p class="tl-empty">Add a layer for each thing this video should control: a lamp, a motor, a fog machine,
                a sound, another computer. Then choose the moments.</p>`}
        `;
        setText('.tl-tools [data-tl="add"]', list.length ? 'Add a cue' : 'Add a layer');
        if (focusedLayer) find(`.tl-layer[data-name="${CSS.escape(focusedLayer)}"]`)?.focus({ preventScroll: true });
        if (focusKey) find(`[data-tl-cue="${CSS.escape(focusKey[0])}"]${focusKey[1] ? '.tl-mark' : '.tl-cue'}`)?.focus({ preventScroll: true });
        place();
        refresh();
    }

    /* Put everything at its place for the current zoom. Builds nothing. */
    function place() {
        const line = lineEl();
        if (!line) return;
        const width = `${length * scale()}px`;
        line.style.width = width;
        find('[data-tl-lanes]').style.width = width;
        const ruler = find('[data-tl-ruler]');
        ruler.style.width = width;
        const step = tickStep();
        ruler.innerHTML = Array.from({ length: Math.floor(length / step + 1e-6) + 1 }, (_, i) => i * step)
            .map((time) => `<span style="left:${xOf(time)}px">${step < 1 ? formatMoment(Number(time.toFixed(1))) : clock(time)}</span>`).join('');

        view.querySelectorAll('[data-tl-cue]').forEach((el) => {
            const cue = cueById(el.dataset.tlCue);
            if (cue) el.style.left = `${xOf(cue.time)}px`;
        });
        spans = findSpans();
        view.querySelectorAll('.tl-lane[data-lane]').forEach((lane) => {
            lane.querySelector('[data-tl-spans]').innerHTML = spans.filter((span) => span.lane === lane.dataset.lane)
                .map((span) => `<span class="tl-span" style="left:${xOf(span.from)}px;width:${xOf(span.to) - xOf(span.from)}px"></span>`).join('');
        });
        const slider = find('[data-tl-zoom]');
        if (slider) slider.value = String(maxZoom() > 1 ? Math.log(zoom) / Math.log(maxZoom()) * 100 : 0);
        find('[data-tl="zoom-fit"]')?.toggleAttribute('disabled', zoom === 1);
        setText('[data-tl-hint]', `Snaps to ${snapStep()} s. Hold Alt for exact.`);
        drawDrift();
        spreadLabels();
        paint();
    }

    /* Crowded labels hide instead of overlapping. The chosen cue goes first. */
    function spreadLabels() {
        const line = lineEl();
        const room = length * scale() + parseFloat(window.getComputedStyle(scrollEl()).paddingRight);
        const taken = [];
        [...line.querySelectorAll('.tl-cue')]
            .sort((a, b) => Number(b.classList.contains('is-selected')) - Number(a.classList.contains('is-selected')))
            .forEach((el) => {
                const label = el.querySelector('.tl-label');
                const start = parseFloat(el.style.left) - LABEL_INSET_PX;
                const width = label.offsetWidth;
                const shift = Math.max(0, start + width - room);
                label.style.transform = shift ? `translateX(${-shift}px)` : '';
                const box = [start - shift, start - shift + width + 14];
                const hidden = taken.some(([from, to]) => box[0] < to && box[1] > from);
                el.classList.toggle('is-crowded', hidden);
                if (!hidden) taken.push(box);
            });
    }

    /* ---------- What changes by itself ---------- */

    function refresh() {
        if (!find('[data-tl-root]')) return;
        const playing = playingNow();
        const source = deviceById(leaderId);
        const play = find('[data-tl="play"]');
        const label = playing ? 'Stop all screens' : 'Play all screens';
        if (play.getAttribute('aria-label') !== label) {
            play.setAttribute('aria-label', label);
            play.title = label;
            play.innerHTML = `<svg aria-hidden="true" width="18" height="18" viewBox="0 0 16 16" fill="currentColor"><path d="${playing ? 'M2 2h12v12H2z' : 'M4 1l11 7-11 7z'}"/></svg>`;
        }
        play.disabled = !source?.online || !connected;

        view.querySelectorAll('[data-tl="screen"]').forEach((button) => {
            const device = deviceById(button.dataset.device);
            if (!device) return;
            button.querySelector('.dot').className = `dot dot-${statusKey(device)}`;
            const text = roleKey(device.role) === 'collaborator' && device.online && document.documentElement.dataset.mode === 'advanced'
                ? `${statusLabel(device)}, ${fmtDeviation(device.sync_deviation)}` : statusLabel(device);
            const small = button.querySelector('[data-tl-screen-note]');
            if (small && small.textContent !== text) small.textContent = text;
        });

        const active = activeDisplay();
        const device = active?.device;
        if (device && find('[data-tl-sentence]')) {
            setText('[data-tl-sentence]', sentence(active));
            const facts = [
                ...(active.display ? [
                    ['Screen', screenName(device)],
                    ['Output', `${active.output}, ${Number(active.display.width)}×${Number(active.display.height)}`],
                ] : []),
                ['Role', roleKey(device.role)],
                ['Address', device.ip],
                ['Drift', roleKey(device.role) === 'collaborator' ? fmtDeviation(device.sync_deviation) : 'Keeps time'],
                ['Sync method', device.config?.values?.sync_mode || '—'],
                ['File', videoLabel(active.film)],
            ].map(([name, value]) => `<div><dt>${name}</dt><dd title="${esc(value)}">${esc(value)}</dd></div>`).join('');
            const list = find('[data-tl-facts]');
            if (list.innerHTML !== facts) list.innerHTML = facts;
        }
        refreshForm();
        refreshStatus();
        refreshCopyOffers(view);
        drawDrift();
    }

    function sentence(entry) {
        const device = entry?.device;
        if (!device) return '';
        if (!device.online) return 'Not answering. Check its power and network cable.';
        const count = cues().filter((cue) => cue.time <= length).length;
        const video = videoTitle(entry.film);
        const playing = showIsPlaying();
        const start = playing === null ? `${video}.` : playing ? `Playing ${video}.` : `Ready to play ${video}.`;
        if (roleKey(device.role) === 'leader') {
            return `${start} ${count === 0 ? 'No cues yet.' : `${count === 1 ? 'One cue runs' : `${count} cues run`} along with it.`}`;
        }
        return `${start} ${isDrifting(device) ? 'Catching up with the other screens.' : 'In sync with the other screens.'}`;
    }

    function refreshStatus() {
        const undoButton = find('[data-tl="undo"]');
        if (!undoButton) return;
        const source = deviceById(leaderId);
        const late = cues().filter((cue) => cue.time > length).length;
        const problems = [
            !source?.online && `${screenName(source)} is not answering.${dirty ? ' Your changes wait here until it is back.' : ''}`,
            !writable() && 'This timeline comes from the USB stick, so it can only be changed there.',
            !schedule.osc_enabled && cues().some((cue) => cue.protocol === 'osc') && `${screenName(source)} cannot send OSC messages. It needs a kSync update.`,
            late > 0 && `${late === 1 ? 'One cue comes' : `${late} cues come`} after the video has ended and never ${late === 1 ? 'plays' : 'play'}.`,
        ].filter(Boolean);
        setText('[data-tl-note]', [...problems, saving ? 'Saving' : dirty ? 'Not saved yet' : note].filter(Boolean).join(' '));
        undoButton.hidden = !undoSteps.length;
        const saveButton = find('[data-tl="save"]');
        saveButton.hidden = !dirty;
        saveButton.disabled = saving || !source?.online;
    }

    /* Runs every frame while this page is open. */
    function tick() {
        if (!find('[data-tl-root]') || drag) return;
        const video = find('[data-tl-video]');
        const live = livePosition();
        if (live !== null && following && !scrub) {
            playhead = live % length;
            if (zoom > 1 && riding) revealTime(playhead);
        } else if (previewing && video && pictureLinked && !scrub) {
            playhead = video.currentTime;
        }
        paint(live);
        steerPicture(video, live !== null && following && !scrub);
    }

    function paint(live = livePosition()) {
        const head = find('[data-tl-head]');
        if (!head) return;
        const onShow = live !== null && following && !scrub;
        const x = `${xOf(playhead)}px`;
        head.style.left = x;
        head.classList.toggle('is-live', onShow);
        find('[data-tl-done]').style.width = live === null ? '0' : `${xOf(live)}px`;
        const now = find('[data-tl-now]');
        now.hidden = live === null || onShow;
        now.style.left = live === null ? '0' : `${xOf(live)}px`;
        setText('[data-tl-clock]', clock(playhead));
        setText('[data-tl-flag]', onShow ? '' : formatMoment(Number(playhead.toFixed(2))));
        const line = lineEl();
        const second = String(Math.round(playhead));
        if (line.getAttribute('aria-valuenow') !== second) {
            line.setAttribute('aria-valuenow', second);
            line.setAttribute('aria-valuetext', clock(playhead));
        }
        view.querySelectorAll('.tl-cue').forEach((el) => {
            const cue = cueById(el.dataset.tlCue);
            el.classList.toggle('is-past', live !== null && Boolean(cue) && cue.time <= live);
        });
        view.querySelectorAll('.tl-lane-name[data-lane]').forEach((el) => {
            el.classList.toggle('is-on', spans.some((span) => span.lane === el.dataset.lane && span.from <= playhead && playhead < span.to));
        });
        const follow = find('[data-tl="follow"]');
        follow.hidden = live === null || following;
        setText('[data-tl="preview"]', previewing ? 'Pause' : 'Preview here');
    }

    function steerPicture(video, onShow) {
        if (!video || !pictureLinked) return;
        const active = activeDisplay();
        const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
        const together = active?.device?.displays?.mode === 'separate' && active?.device?.displays?.loop === 'together';
        const ended = onShow && together && !active.main && dur > 0 && playhead >= dur;
        const target = ended ? Math.max(0, dur - 0.05) : (dur > 0 ? playhead % dur : playhead);

        if (onShow && !ended) {
            const now = performance.now();
            if (video.paused && !pictureStarting && now - picturePlayAt >= 500) {
                pictureStarting = true;
                picturePlayAt = now;
                Promise.resolve(video.play()).catch(() => {}).finally(() => { pictureStarting = false; });
            }
            if (video.seeking || !dur) return;
            let err = target - (video.currentTime % dur);
            if (err > dur / 2) err -= dur;
            if (err < -dur / 2) err += dur;
            if (!pictureSynced || (Math.abs(err) > 2.0 && now - pictureSeekAt >= 3000)) {
                if (video.playbackRate !== 1) video.playbackRate = 1;
                pictureSynced = true;
                pictureSeekAt = now;
                video.currentTime = target;
                return;
            }
            const desiredRate = Math.abs(err) <= 0.12
                ? 1
                : Math.round(clamp(1 + err * 0.4, 0.85, 1.25) * 20) / 20;
            if (video.playbackRate !== desiredRate) video.playbackRate = desiredRate;
            return;
        }

        if (video.playbackRate !== 1) video.playbackRate = 1;
        pictureSynced = false;
        if (previewing && !onShow) {
            if (video.paused && !pictureStarting) {
                pictureStarting = true;
                Promise.resolve(video.play()).catch(() => {}).finally(() => { pictureStarting = false; });
            }
            return;
        }
        if (!video.paused) video.pause();
        const off = Math.abs(video.currentTime - target);
        const apart = dur ? Math.min(off, Math.abs(dur - off)) : off;
        if (!video.seeking && apart > (ended ? 0.1 : 0.02)) video.currentTime = target;
    }

    function bindPicture() {
        const video = find('[data-tl-video]');
        pictureLinked = false;
        pictureSynced = false;
        pictureSeekAt = 0;
        pictureStarting = false;
        picturePlayAt = 0;
        if (!video) return;
        video.addEventListener('loadedmetadata', () => {
            // A copy with another length is another video. Moving it would show
            // the wrong moment for every cue.
            const active = activeDisplay();
            const reported = Number(pictureFile()?.duration)
                || Number((active?.device?.media || []).find((item) => item.name === active?.film)?.duration)
                || 0;
            const expected = active?.main && active?.deviceId === leaderId ? length : (reported || length);
            pictureLinked = Math.abs(video.duration - expected) < 0.25;
            find('[data-tl="preview"]').hidden = !pictureLinked;
        });
        video.addEventListener('seeked', () => { pictureSeekAt = performance.now(); });
        video.addEventListener('error', () => {
            pictureLinked = false;
            find('[data-tl="preview"]').hidden = true;
        });
    }

    function follow() {
        following = true;
        riding = true;
        previewing = false;
    }

    function togglePreview() {
        previewing = !previewing;
        following = false;
        const video = find('[data-tl-video]');
        if (previewing && video) {
            video.playbackRate = 1;
            const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
            video.currentTime = dur ? playhead % dur : playhead;
        }
    }

    /* Drift is measured by the screen every two seconds. Keep one pass of the video. */
    function collectDrift() {
        const at = livePosition();
        if (at === null) return;
        screens().forEach((device) => {
            if (roleKey(device.role) !== 'collaborator' || !device.online) return;
            drift.push({ screen: device.device_id, at, value: Number(device.sync_deviation) || 0, taken: Date.now() });
        });
        drift = drift.filter((item) => Date.now() - item.taken < length * 1000);
    }

    function drawDrift() {
        const lane = find('[data-tl-drift]');
        if (!lane) return;
        const deviceId = activeDisplay()?.deviceId;
        const points = drift.filter((item) => item.screen === deviceId).sort((a, b) => a.at - b.at);
        lane.hidden = points.length < 2;
        find('[data-tl-drift-name]').hidden = lane.hidden;
        // Full height is one 25 fps frame either way.
        find('[data-tl-drift-path]').setAttribute('d', points.map((point, i) => (
            `${i ? 'L' : 'M'}${(point.at / length * 1000).toFixed(1)} ${(17 - clamp(point.value / IN_SYNC_SECONDS, -1, 1) * 15).toFixed(1)}`)).join(''));
    }

    /* ---------- Pointer and keyboard ---------- */

    function bindLine() {
        const scroll = scrollEl();
        const line = lineEl();

        scroll.addEventListener('wheel', (event) => {
            // Sideways movement and Shift pan. At the widest view, scrolling on scrolls the page.
            if (event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;
            if (zoom === 1 && event.deltaY > 0) return;
            event.preventDefault();
            const delta = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? event.deltaY * 16 : event.deltaY;
            setZoom(zoom * Math.exp(-delta * 0.002), event.clientX);
        }, { passive: false });

        // Someone who looks elsewhere on the line is not pulled back.
        scroll.addEventListener('scroll', () => {
            if (performance.now() - scrolledAt > 150) riding = false;
        }, { passive: true });

        const scrubTo = (event) => {
            // The line can stand anywhere. Snapping is for cues.
            following = false;
            previewing = false;
            playhead = timeAt(event.clientX);
            paint();
        };
        line.addEventListener('pointerdown', (event) => {
            if (event.button !== 0 || event.target.closest('.tl-cue')) return;
            scrub = event.pointerId;
            line.setPointerCapture(event.pointerId);
            line.focus({ preventScroll: true });
            scrubTo(event);
            event.preventDefault();
        });
        line.addEventListener('pointermove', (event) => { if (scrub === event.pointerId) scrubTo(event); });
        line.addEventListener('pointerup', () => { scrub = null; });
        line.addEventListener('pointercancel', () => { scrub = null; });
        line.addEventListener('keydown', (event) => {
            if (event.target !== line) return;
            const step = snapStep();
            const next = {
                ArrowLeft: playhead - step, ArrowDown: playhead - step,
                ArrowRight: playhead + step, ArrowUp: playhead + step,
                PageDown: playhead - step * 10, PageUp: playhead + step * 10,
                Home: 0, End: length,
            }[event.key];
            if (next === undefined) return;
            event.preventDefault();
            following = false;
            previewing = false;
            playhead = clamp(next, 0, length);
            revealTime(playhead);
            paint();
        });

        // Cues on the line and marks in the lanes behave the same.
        scroll.addEventListener('pointerdown', startDrag);
        scroll.addEventListener('pointermove', moveDrag);
        scroll.addEventListener('pointerup', endDrag);
        scroll.addEventListener('pointercancel', cancelDrag);
        scroll.addEventListener('keydown', nudge);
        scroll.addEventListener('dblclick', (event) => {
            if (event.target.closest('[data-tl-cue]')) return;
            const lane = event.target.closest('.tl-lane[data-lane]');
            if (lane || event.target.closest('[data-tl-line]')) addCue(snap(timeAt(event.clientX), event.altKey), lane?.dataset.lane);
        });
    }

    /* Touch areas of crowded cues overlap. The nearest one is meant. */
    function cueUnder(event) {
        const el = event.target.closest('[data-tl-cue]');
        if (!el || event.detail === 0 && event.type === 'click' || event.target.closest('.tl-label')) return el;
        const distance = (other) => {
            const box = other.getBoundingClientRect();
            return Math.abs(box.left + box.width / 2 - event.clientX);
        };
        return [...el.parentElement.querySelectorAll('[data-tl-cue]')]
            .reduce((nearest, other) => (distance(other) < distance(nearest) ? other : nearest), el);
    }

    function startDrag(event) {
        const el = cueUnder(event);
        if (!el || event.button !== 0) return;
        const cue = cueById(el.dataset.tlCue);
        if (!cue || !writable()) return;
        drag = { pointerId: event.pointerId, id: cue.id, el, startX: event.clientX, from: cue.time, moved: false };
        el.setPointerCapture(event.pointerId);
        el.focus({ preventScroll: true });
        event.preventDefault();
    }

    function moveDrag(event) {
        if (!drag || drag.pointerId !== event.pointerId) return;
        if (!drag.moved && Math.abs(event.clientX - drag.startX) < DRAG_THRESHOLD_PX) return;
        if (!drag.moved) view.querySelectorAll(`[data-tl-cue="${CSS.escape(drag.id)}"]`).forEach((el) => el.classList.add('is-dragging'));
        drag.moved = true;
        const cue = cueById(drag.id);
        cue.time = snap(timeAt(event.clientX), event.altKey);
        // The picture shows the moment the cue would land on.
        following = false;
        previewing = false;
        playhead = cue.time;
        place();
        setText('.tl-cue.is-dragging time', formatMoment(cue.time));
        steerPicture(find('[data-tl-video]'), false);
    }

    function endDrag(event) {
        if (!drag || drag.pointerId !== event.pointerId) return;
        const { id, from, moved } = drag;
        drag = null;
        if (!moved) return;
        suppressClick = true;
        window.setTimeout(() => { suppressClick = false; }, 0);
        const cue = cueById(id);
        const to = cue.time;
        if (to !== from) {
            cue.time = from;
            remember();
            cue.time = to;
        }
        select(id);
    }

    function cancelDrag() {
        if (!drag) return;
        cueById(drag.id).time = drag.from;
        drag = null;
        renderLine();
    }

    function nudge(event) {
        const el = event.target.closest('[data-tl-cue]');
        const cue = el && cueById(el.dataset.tlCue);
        if (!cue || !writable()) return;
        if (event.key === 'Delete' || event.key === 'Backspace') {
            event.preventDefault();
            deleteCue(cue.id);
            return;
        }
        const step = snapStep() * (event.shiftKey ? 10 : 1);
        const next = {
            ArrowLeft: cue.time - step, ArrowDown: cue.time - step,
            ArrowRight: cue.time + step, ArrowUp: cue.time + step,
            Home: 0, End: length,
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        // Holding an arrow down is one change, not fifty.
        if (editedField !== `${cue.id}/nudge`) {
            remember();
            editedField = `${cue.id}/nudge`;
        }
        dirty = true;
        cue.time = snap(next, event.altKey);
        following = false;
        previewing = false;
        playhead = cue.time;
        if (selectedId !== cue.id) {
            selectedId = cue.id;
            renderSide();
            editedField = `${cue.id}/nudge`;
        }
        renderLine();
    }

    document.addEventListener('click', (event) => {
        const cue = cueUnder(event);
        if (cue) {
            if (!suppressClick) select(cue.dataset.tlCue, true);
            return;
        }
        const button = event.target.closest('[data-tl]');
        if (!button) return;
        ({
            play: () => {
                sentPlaying = !playingNow();
                follow();
                sendTransport(sentPlaying).then(refresh);
            },
            screen: () => { displayKey = button.dataset.key; selectedId = null; selectedLayer = null; render(); },
            preview: togglePreview,
            follow,
            add: () => addCue(),
            'add-to': () => addCue(playhead, button.dataset.name),
            'add-layer': addLayer,
            layer: () => selectLayer(button.dataset.name === selectedLayer ? null : button.dataset.name),
            'layer-up': () => moveLayer(-1),
            'layer-down': () => moveLayer(1),
            mute: muteLayer,
            'delete-layer': deleteLayer,
            undo,
            save,
            try: tryCue,
            'find-bulbs': findBulbs,
            blink: () => blinkBulb(button.dataset.mac),
            delete: () => deleteCue(),
            done: () => select(null),
            reload: () => { schedule = null; builtKey = ''; render(); },
            'zoom-in': () => setZoom(zoom * 1.5),
            'zoom-out': () => setZoom(zoom / 1.5),
            'zoom-fit': () => setZoom(1),
        })[button.dataset.tl]?.();
    });

    document.addEventListener('input', (event) => {
        if (event.target.matches?.('[data-tl-zoom]')) setZoom(maxZoom() ** (Number(event.target.value) / 100));
        else if (event.target.matches?.('input[data-tl-field]')) editField(event.target, false);
    });
    document.addEventListener('change', (event) => {
        if (event.target.matches?.('[data-tl-bulb]')) {
            tickBulb(event.target.dataset.tlBulb, event.target.checked);
            return;
        }
        if (event.target.matches?.('[data-tl-field]')) editField(event.target, true);
    });

    document.addEventListener('keydown', (event) => {
        if (route.name !== 'schedule') return;
        const typing = ['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName);
        if (event.key === 'Escape') {
            if (drag) cancelDrag();
            else if (selectedId || selectedLayer) select(null);
        } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z' && !event.shiftKey && !typing) {
            event.preventDefault();
            undo();
        } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
            event.preventDefault();
            document.activeElement?.blur?.();
            save();
        }
    });

    window.addEventListener('resize', () => { if (route.name === 'schedule' && schedule?.status === 'ok') place(); });
    window.addEventListener('ksync:mode', () => {
        if (route.name !== 'schedule' || !find('[data-tl-root]')) return;
        refresh();
        place();
    });

    return { render, tick, isDirty: () => dirty };
})();
