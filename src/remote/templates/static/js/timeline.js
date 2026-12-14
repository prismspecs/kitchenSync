/* The timeline editor: one line, the cues on it, and what they drive.
   Design: .agents/skills/ksync-interface-design, "The editor".

   Uses the state, requests and wording helpers of app.js. State polls only
   refresh words and dots; they never rebuild what someone is editing. */

const Timeline = (() => {
    const DRAG_THRESHOLD_PX = 4;
    const MAX_PX_PER_SECOND = 320;
    const LABEL_INSET_PX = 11;      // a cue's label starts this far left of its moment
    const PICTURE_SLACK_SECONDS = 0.25;
    const UNDO_STEPS = 60;
    const KINDS = {
        osc: 'OSC message',
        note_on: 'MIDI: turn on',
        note_off: 'MIDI: turn off',
        control_change: 'MIDI: set a value',
    };

    let schedule = null;            // what the leader sent: status, cues, editable, osc_enabled
    let leaderId = null;
    let loading = false;
    let loadedAt = 0;
    let savedAs = '';               // fingerprint of what the leader has
    let dirty = false;
    let saving = false;
    let note = '';                  // what saving led to
    let undoSteps = [];

    let screenId = null;            // whose picture is shown
    let selectedId = null;
    let length = 60;                // seconds the line covers
    let zoom = 1;                   // 1 shows the whole film
    let playhead = 0;
    let following = true;           // the playhead rides along with the running show
    let previewing = false;         // the picture plays on this computer only

    let builtKey = '';
    let drag = null;
    let scrub = null;
    let editedField = null;
    let suppressClick = false;
    let pictureLinked = false;
    let riding = true;              // a zoomed-in line scrolls along with the show
    let scrolledAt = 0;             // when this code, not a person, last scrolled
    let zoomAnchor = null;          // { x, time, at } during one turn of the wheel
    let sentPlaying = false;        // for devices that do not report what they do
    let spans = [];                 // { lane, from, to } while something is switched on
    let drift = [];                 // { screen, at, value } over the last pass of the film

    const find = (selector) => view.querySelector(selector);
    const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
    const cues = () => (Array.isArray(schedule?.cues) ? schedule.cues : []);
    const cueById = (id) => cues().find((cue) => cue.id === id) || null;
    const writable = () => schedule?.editable !== false;
    const leader = () => screens().find((device) => roleKey(device.role) === 'leader') || null;
    const screen = () => deviceById(screenId) || deviceById(leaderId);
    const playingNow = () => (transportRequest ? transportRequest.playing : showIsPlaying() ?? sentPlaying);

    function setText(selector, text) {
        const el = find(selector);
        if (el && el.textContent !== text) el.textContent = text;
    }

    /* ---------- What a cue is, in words ---------- */

    function kindOf(cue) {
        if (cue.protocol === 'osc') return 'osc';
        // The oldest MIDI cues say only how hard: 0 is off.
        return cue.type || (Number(cue.velocity) > 0 ? 'note_on' : 'note_off');
    }

    function messageText(cue) {
        switch (kindOf(cue)) {
            case 'osc': return `${cue.address || ''} ${formatValues(cue.args)}`.trim();
            case 'note_on': return `Note ${cue.note} on`;
            case 'note_off': return `Note ${cue.note} off`;
            case 'control_change': return `Control ${cue.control} to ${cue.value}`;
            default: return String(cue.type);
        }
    }

    const cueName = (cue) => cue.label || cue.description || messageText(cue) || 'Cue';

    /* Where a cue belongs when nobody has said: /lights/scene is Lights. */
    function guessLane(cue) {
        switch (kindOf(cue)) {
            case 'osc': {
                const first = String(cue.address || '').split('/').find(Boolean) || 'Messages';
                const words = first.replace(/[_-]+/g, ' ');
                return words.charAt(0).toUpperCase() + words.slice(1);
            }
            case 'control_change': return `Control ${cue.control}`;
            // Notes 60 to 71 are the twelve outputs of the relay box.
            default: return cue.note >= 60 && cue.note <= 71 ? `Output ${cue.note - 59}` : `Note ${cue.note}`;
        }
    }

    const laneOf = (cue) => (typeof cue.lane === 'string' && cue.lane.trim()) || guessLane(cue);

    function laneNames() {
        return [...new Set(cues().map(laneOf))]
            .sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' }));
    }

    /* true: switches something on. false: off. null: neither, a plain event. */
    function switches(cue) {
        const kind = kindOf(cue);
        if (kind === 'note_off') return false;
        if (kind === 'note_on') return Number(cue.velocity ?? 127) > 0;
        const value = kind === 'control_change' ? cue.value : (cue.args?.length === 1 ? cue.args[0] : null);
        if (typeof value === 'boolean') return value;
        return typeof value === 'number' ? value > 0 : null;
    }

    function switchTarget(cue) {
        return cue.protocol === 'osc'
            ? `${cue.host}:${cue.port}${cue.address}`
            : `${cue.channel ?? 1}/${kindOf(cue) === 'control_change' ? `c${cue.control}` : `n${cue.note}`}`;
    }

    /* From the moment something is turned on until it is turned off. Things that
       are never turned off (a scene number, a single message) get no span. */
    function findSpans() {
        const targets = new Map();
        [...cues()].sort((a, b) => a.time - b.time).forEach((cue) => {
            const key = `${laneOf(cue)}\n${switchTarget(cue)}`;
            if (!targets.has(key)) targets.set(key, []);
            targets.get(key).push(cue);
        });
        const found = [];
        targets.forEach((list) => {
            let from = null;
            list.forEach((cue) => {
                const on = switches(cue);
                if (on && from === null) from = cue.time;
                if (on === false && from !== null) {
                    found.push({ lane: laneOf(cue), from, to: cue.time });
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

    const isPlainWord = (text) => /^[^\s,"'[\]{}][^,"[\]{}]*$/.test(text) && readValue(text) === text;

    function readValue(text) {
        if (text === 'true') return true;
        if (text === 'false') return false;
        if (text === 'null') return null;
        return text !== '' && Number.isFinite(Number(text)) ? Number(text) : text;
    }

    function formatValues(args) {
        return (args || [])
            .map((value) => (typeof value === 'string' && isPlainWord(value.trim()) && value === value.trim() ? value : JSON.stringify(value)))
            .join(', ');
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
                    .map((piece) => (/^["[{]/.test(piece) ? JSON.parse(piece) : readValue(piece)));
            } catch {
                throw new Error('Those values cannot be read. Separate them with commas, like 1, gallery-a.');
            }
        }
        return trimmed.split(',').map((piece) => readValue(piece.trim()));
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

    /* ---------- Loading, saving, undo ---------- */

    function newId() {
        // Not randomUUID: browsers withhold it on plain http pages.
        const bytes = window.crypto.getRandomValues(new Uint8Array(5));
        return `c${Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')}`;
    }

    function adopt(response) {
        schedule = response;
        schedule.cues = cues().map((cue) => ({ ...cue, id: cue.id || newId() }));
        savedAs = fingerprint(cues());
        dirty = false;
        if (!cueById(selectedId)) selectedId = null;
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
                schedule = { status: 'error', message: error.message, cues: [] };
            }
        } finally {
            leaderId = deviceId;
            loadedAt = Date.now();
            loading = false;
            builtKey = '';
        }
        if (route.name === 'schedule') render();
    }

    /* The same cue reads the same whatever order its parts were written in. */
    function fingerprint(list) {
        return JSON.stringify(list
            .map((cue) => Object.keys(cue).sort().map((key) => [key, cue[key]]))
            .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b))));
    }

    async function save() {
        if (!dirty || saving || !writable()) return;
        saving = true;
        refreshStatus();
        const sent = JSON.parse(JSON.stringify(cues()));
        try {
            await postJson('/api/schedule/save', { device_id: leaderId, cues: sent });
            // The leader fetches it by itself. Read it back before saying it is safe.
            let kept = false;
            for (let attempt = 0; attempt < 4 && !kept; attempt += 1) {
                await new Promise((resolve) => { window.setTimeout(resolve, 500); });
                const reply = await postJson('/api/schedule/request', { device_id: leaderId }).catch(() => null);
                kept = Boolean(reply?.cues) && fingerprint(reply.cues) === fingerprint(sent);
            }
            if (!kept) throw new Error(`${screenName(deviceById(leaderId))} did not confirm it`);
            savedAs = fingerprint(sent);
            dirty = fingerprint(cues()) !== savedAs;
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
        undoSteps.push(JSON.stringify(cues()));
        if (undoSteps.length > UNDO_STEPS) undoSteps.shift();
        dirty = true;
        note = '';
    }

    function undo() {
        const previous = undoSteps.pop();
        if (!previous) return;
        schedule.cues = JSON.parse(previous);
        dirty = fingerprint(cues()) !== savedAs;
        note = '';
        if (!cueById(selectedId)) selectedId = null;
        renderSide();
        renderLine();
    }

    /* ---------- Changing cues ---------- */

    function select(id, focus = false) {
        selectedId = id && cueById(id) ? id : null;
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

    function addCue(time = playhead, lane = null) {
        if (!writable()) return;
        remember();
        const list = cues();
        const likeThis = lane
            ? list.filter((cue) => laneOf(cue) === lane).sort((a, b) => Math.abs(a.time - time) - Math.abs(b.time - time))[0]
            : cueById(selectedId) || list[list.length - 1];
        const { description, ...message } = likeThis
            || { protocol: 'osc', host: '127.0.0.1', port: 9000, address: '/lights/scene', args: [1] };
        const cue = { ...message, id: newId(), label: '', time: Number(clamp(time, 0, length).toFixed(3)) };
        list.push(cue);
        selectedId = cue.id;
        renderSide();
        renderLine();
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

    function setKind(cue, kind) {
        const { id, time, label, lane } = cue;
        Object.keys(cue).forEach((key) => delete cue[key]);
        const note = { channel: 1, note: 60 };
        Object.assign(cue, { id, time, label: label || '' }, lane ? { lane } : {}, {
            osc: { protocol: 'osc', host: '127.0.0.1', port: 9000, address: '/lights/scene', args: [1] },
            note_on: { type: 'note_on', ...note, velocity: 127 },
            note_off: { type: 'note_off', ...note, velocity: 0 },
            control_change: { type: 'control_change', channel: 1, control: 20, value: 127 },
        }[kind]);
    }

    const FIELDS = {
        label: (cue, text) => { cue.label = text.trim(); },
        time: (cue, text) => { cue.time = parseMoment(text); },
        lane: (cue, text) => {
            const name = text.trim().slice(0, 60);
            if (name && name !== guessLane(cue)) cue.lane = name;
            else delete cue.lane;
        },
        address: (cue, text) => {
            const address = text.trim();
            if (!address.startsWith('/') || address.length > 255) throw new Error('An OSC message starts with a slash, like /lights/scene.');
            cue.address = address;
        },
        args: (cue, text) => { cue.args = parseValues(text); },
        target: (cue, text) => { Object.assign(cue, parseTarget(text)); },
        note: (cue, text) => { cue.note = parseWhole(text, 0, 127, 'A note'); },
        velocity: (cue, text) => { cue.velocity = parseWhole(text, 1, 127, 'Strength'); },
        control: (cue, text) => { cue.control = parseWhole(text, 0, 127, 'A control'); },
        value: (cue, text) => { cue.value = parseWhole(text, 0, 127, 'A value'); },
        channel: (cue, text) => { cue.channel = parseWhole(text, 1, 16, 'A channel'); },
    };

    /* finished: the person has left the field, so a value that cannot be read is
       now worth mentioning. */
    function editField(input, finished) {
        const cue = cueById(selectedId);
        const name = input.dataset.tlField;
        if (!cue || !writable()) return;
        const error = find('[data-tl-error]');
        const before = JSON.stringify(cues());
        // Only the name follows along letter by letter.
        if (!finished && name !== 'label') return;
        try {
            if (name === 'kind') setKind(cue, input.value);
            else FIELDS[name](cue, input.value);
            error.textContent = '';
            input.removeAttribute('aria-invalid');
        } catch (problem) {
            error.textContent = problem.message;
            input.setAttribute('aria-invalid', 'true');
            return;
        }
        if (JSON.stringify(cues()) !== before) {
            // One undo step per visit to a field, not one per letter.
            if (editedField !== `${cue.id}/${name}`) {
                undoSteps.push(before);
                editedField = `${cue.id}/${name}`;
            }
            dirty = true;
            note = '';
            if (name === 'kind') {
                renderSide();
                find('[data-tl-field="kind"]')?.focus();
            }
            renderLine();
            refreshForm();
        }
        if (finished) editedField = null;
    }

    async function tryCue() {
        const cue = cueById(selectedId);
        if (!cue) return;
        try {
            await postJson('/api/schedule/test', { device_id: leaderId, cue });
            toast(`Sent to ${cue.host}.`);
        } catch (error) {
            toast(`Not sent: ${error.message}`, 'error');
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

    /* A second when the whole film shows, finer when zoomed in. */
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

    /* The film of the chosen screen, if this computer has a copy. */
    function pictureFile() {
        const file = screen()?.video_file;
        return (state.leader_media || []).find((item) => item.name === file) || null;
    }

    function measureLength() {
        const source = deviceById(leaderId);
        const film = filmLength(source);
        // The player and the file can disagree by a few milliseconds.
        if (film) length = Math.abs(film - length) < 0.1 ? length : film;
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
        const key = JSON.stringify([
            leaderId, screenId, length, writable(), schedule.osc_enabled, screen()?.video_file, Boolean(pictureFile()),
            screens().map((device) => [device.device_id, device.label]),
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
        const list = screens();
        const film = deviceById(leaderId)?.video_file;
        previewing = false;
        view.innerHTML = `
            <section class="tl" data-tl-root>
                <h1 class="sr-only">Timeline</h1>
                <div class="tl-stage">
                    <div class="tl-clock" data-tl-clock aria-hidden="true"></div>
                    ${list.length > 1 ? `
                        <nav class="tl-screens" aria-label="Screens">
                            ${list.map((device) => `
                                <button type="button" data-tl="screen" data-id="${esc(device.device_id)}"
                                        aria-pressed="${device.device_id === screen()?.device_id}">
                                    <span class="dot" aria-hidden="true"></span>
                                    <span><span>${esc(screenName(device))}</span>
                                    <small data-tl-screen-note></small></span>
                                </button>
                            `).join('')}
                        </nav>
                    ` : ''}
                    <div class="tl-picture">
                        ${file ? `
                            <video data-tl-video muted loop playsinline preload="auto" tabindex="-1"
                                   poster="${esc(thumbnailUrl(screen()))}"
                                   src="/api/media/download?filename=${encodeURIComponent(file.name)}"></video>
                        ` : '<p>No picture: this computer has no copy of the film.</p>'}
                        <div class="tl-picture-controls">
                            <button class="btn" type="button" data-tl="preview" ${file ? '' : 'hidden'}></button>
                            <button class="btn" type="button" data-tl="follow" hidden>Back to the show</button>
                        </div>
                    </div>
                    <section class="tl-side" data-tl-side></section>
                </div>

                <div class="tl-tools">
                    <button class="btn btn-primary" type="button" data-tl="add" ${writable() ? '' : 'disabled'}>Add a cue</button>
                    <p class="tl-note" data-tl-note role="status"></p>
                    <button class="btn" type="button" data-tl="undo">Undo</button>
                    <button class="btn tl-save" type="button" data-tl="save">Save</button>
                </div>

                <div class="tl-transport">
                    <div class="tl-left">
                        <button class="tl-play" type="button" data-tl="play"></button>
                        <div class="tl-lane-names" data-tl-lane-names></div>
                    </div>
                    <div class="tl-scroll" data-tl-scroll>
                        <div class="tl-line" data-tl-line role="slider" tabindex="0" aria-label="Moment in the film"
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
                    <p class="tl-film"><strong>${esc(filmTitle(film))}</strong><span>${filmLength(deviceById(leaderId)) ? esc(clock(length)) : 'Length unknown'}</span>
                        <button class="tl-link" type="button" data-tl="films">Change film</button></p>
                    <p class="tl-hint adv" data-tl-hint></p>
                    <div class="tl-zoom" role="group" aria-label="Zoom">
                        <button class="btn" type="button" data-tl="zoom-out" aria-label="Zoom out">−</button>
                        <input type="range" min="0" max="100" value="0" data-tl-zoom aria-label="Zoom">
                        <button class="btn" type="button" data-tl="zoom-in" aria-label="Zoom in">+</button>
                        <button class="btn" type="button" data-tl="zoom-fit">Whole film</button>
                    </div>
                </div>
            </section>
        `;
        bindPicture();
        bindLine();
        renderSide();
        renderLine();
    }

    /* Beside the picture: the chosen cue, or else the chosen screen. */
    function renderSide() {
        const side = find('[data-tl-side]');
        if (!side) return;
        editedField = null;
        const cue = cueById(selectedId);
        side.innerHTML = cue ? cueFormHtml(cue) : `
            <h2 class="tl-title">${esc(screenName(screen()))}</h2>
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

    function cueFormHtml(cue) {
        const kind = kindOf(cue);
        const number = 'inputmode="numeric"';
        const fields = {
            osc: () => field('target', 'Send to', `${cue.host}:${cue.port}`)
                + field('address', 'Message', cue.address || '', { extra: 'placeholder="/lights/scene"' })
                + field('args', 'Values', formatValues(cue.args), { extra: 'placeholder="1"' }),
            note_on: () => field('note', 'Note', cue.note, { extra: number })
                + field('velocity', 'Strength', cue.velocity ?? 127, { extra: number })
                + field('channel', 'Channel', cue.channel ?? 1, { adv: true, extra: number }),
            note_off: () => field('note', 'Note', cue.note, { extra: number })
                + field('channel', 'Channel', cue.channel ?? 1, { adv: true, extra: number }),
            control_change: () => field('control', 'Control', cue.control, { extra: number })
                + field('value', 'Value', cue.value, { extra: number })
                + field('channel', 'Channel', cue.channel ?? 1, { adv: true, extra: number }),
        }[kind];
        const off = writable() ? '' : 'disabled';
        return `
            <h2 class="sr-only">Cue</h2>
            <input class="tl-title" type="text" data-tl-field="label" aria-label="Name of this cue" autocomplete="off"
                   maxlength="80" placeholder="Name this cue" value="${esc(cue.label || cue.description || '')}" ${off}>
            <div class="tl-form">
                ${field('time', 'Time', formatMoment(cue.time))}
                ${field('lane', 'What it controls', cue.lane || '', { extra: `list="tl-lanes-known" placeholder="${esc(guessLane(cue))}"` })}
                <datalist id="tl-lanes-known">${laneNames().map((name) => `<option value="${esc(name)}"></option>`).join('')}</datalist>
                <div class="tl-field ${kind === 'osc' ? '' : 'is-wide'}">
                    <label for="tl-kind">What it sends</label>
                    <select id="tl-kind" data-tl-field="kind" ${off}>
                        ${Object.entries(KINDS).map(([value, label]) => `<option value="${value}" ${value === kind ? 'selected' : ''}>${label}</option>`).join('')}
                    </select>
                </div>
                ${fields ? fields() : ''}
            </div>
            <p class="tl-help" data-tl-help></p>
            <p class="tl-error" data-tl-error role="alert"></p>
            <div class="tl-form-actions">
                <button class="btn" type="button" data-tl="try" ${kind === 'osc' ? '' : 'hidden'} ${schedule.osc_enabled ? off : 'disabled'}>Try it now</button>
                <button class="btn btn-danger" type="button" data-tl="delete" ${off}>Delete</button>
                <button class="btn btn-ghost" type="button" data-tl="done">Done</button>
            </div>
        `;
    }

    /* What follows from the other fields: hints, and the guessed lane. */
    function refreshForm() {
        const cue = cueById(selectedId);
        if (!cue) return;
        find('[data-tl-field="lane"]')?.setAttribute('placeholder', guessLane(cue));
        setText('[data-tl-help]', ['127.0.0.1', 'localhost'].includes(cue.host)
            ? '127.0.0.1 is the kSync box itself. For a light desk or another computer, write its address.'
            : cue.note >= 60 && cue.note <= 71 ? `Note ${cue.note} is output ${cue.note - 59} on the relay box.` : '');
        const time = find('[data-tl-field="time"]');
        if (time && document.activeElement !== time) time.value = formatMoment(cue.time);
    }

    /* Cues and lanes. Rebuilt after every change to them, never by a poll. */
    function renderLine() {
        const holder = find('[data-tl-cues]');
        if (!holder) return;
        const focused = document.activeElement?.closest?.('[data-tl-cue]');
        const focusKey = focused && [focused.dataset.tlCue, focused.classList.contains('tl-mark')];
        const shown = cues().filter((cue) => cue.time <= length).sort((a, b) => a.time - b.time);

        holder.innerHTML = shown.map((cue) => `
            <button type="button" class="tl-cue ${cue.id === selectedId ? 'is-selected' : ''}" data-tl-cue="${esc(cue.id)}"
                    aria-label="${esc(`${cueName(cue)} at ${formatMoment(cue.time)}`)}" aria-pressed="${cue.id === selectedId}">
                <span class="tl-stop"></span>
                <span class="tl-label"><strong>${esc(cueName(cue))}</strong><small><time>${esc(formatMoment(cue.time))}</time>
                    ${cue.label ? `<span class="adv">${esc(messageText(cue))}</span>` : ''}</small></span>
            </button>
        `).join('');

        const names = laneNames();
        find('[data-tl-lane-names]').innerHTML = names
            .map((name) => `<div class="tl-lane-name" data-lane="${esc(name)}" title="${esc(name)}"><span>${esc(name)}</span></div>`).join('')
            + '<div class="tl-lane-name adv" data-tl-drift-name hidden><span>Drift</span></div>';
        find('[data-tl-lanes]').innerHTML = names.map((name) => `
            <div class="tl-lane" data-lane="${esc(name)}">
                <div data-tl-spans></div>
                ${shown.filter((cue) => laneOf(cue) === name).map((cue) => `
                    <button type="button" class="tl-mark ${cue.id === selectedId ? 'is-selected' : ''}" data-tl-cue="${esc(cue.id)}" tabindex="-1"
                            title="${esc(`${formatMoment(cue.time)}  ${cueName(cue)}`)}" aria-label="${esc(`${name}: ${cueName(cue)} at ${formatMoment(cue.time)}`)}"></button>
                `).join('')}
            </div>
        `).join('') + `
            <div class="tl-lane tl-drift adv" data-tl-drift hidden>
                <svg role="img" aria-label="How far this screen was from the others" viewBox="0 0 1000 34" preserveAspectRatio="none"><path data-tl-drift-path></path></svg>
            </div>
            ${names.length ? '' : '<p class="tl-empty">Everything the film switches on and off appears here. Move the line to a moment and add a cue.</p>'}
        `;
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
            const device = deviceById(button.dataset.id);
            if (!device) return;
            button.querySelector('.dot').className = `dot dot-${statusKey(device)}`;
            const text = roleKey(device.role) === 'collaborator' && device.online && document.documentElement.dataset.mode === 'advanced'
                ? `${statusLabel(device)}, ${fmtDeviation(device.sync_deviation)}` : statusLabel(device);
            const small = button.querySelector('small');
            if (small.textContent !== text) small.textContent = text;
        });

        const device = screen();
        if (device && find('[data-tl-sentence]')) {
            setText('[data-tl-sentence]', sentence(device));
            const facts = [
                ['Role', roleKey(device.role)],
                ['Address', device.ip],
                ['Drift', roleKey(device.role) === 'collaborator' ? fmtDeviation(device.sync_deviation) : 'Keeps time'],
                ['Sync method', device.config?.values?.sync_mode || '—'],
                ['File', videoLabel(device.video_file)],
            ].map(([name, value]) => `<div><dt>${name}</dt><dd title="${esc(value)}">${esc(value)}</dd></div>`).join('');
            const list = find('[data-tl-facts]');
            if (list.innerHTML !== facts) list.innerHTML = facts;
        }
        refreshForm();
        refreshStatus();
        drawDrift();
    }

    function sentence(device) {
        if (!device.online) return 'Not answering. Check its power and network cable.';
        const count = cues().filter((cue) => cue.time <= length).length;
        const film = filmTitle(device.video_file);
        const playing = showIsPlaying();
        const start = playing === null ? `${film}.` : playing ? `Playing ${film}.` : `Ready to play ${film}.`;
        if (roleKey(device.role) === 'leader') {
            return `${start} ${count === 0 ? 'Nothing is switched on or off yet.' : `${count === 1 ? 'One cue runs' : `${count} cues run`} along with it.`}`;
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
            late > 0 && `${late === 1 ? 'One cue comes' : `${late} cues come`} after the film has ended and never ${late === 1 ? 'plays' : 'play'}.`,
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
        if (onShow || previewing) {
            if (video.paused) video.play().catch(() => {});
        } else if (!video.paused) {
            video.pause();
        }
        if (previewing && !onShow) return;
        const off = Math.abs(video.currentTime - playhead);
        const apart = Math.min(off, Math.abs(video.duration - off));
        if (!video.seeking && apart > (onShow ? PICTURE_SLACK_SECONDS : 0.02)) video.currentTime = playhead;
    }

    function bindPicture() {
        const video = find('[data-tl-video]');
        pictureLinked = false;
        if (!video) return;
        video.addEventListener('loadedmetadata', () => {
            // A copy with another length is another film. Moving it would show
            // the wrong moment for every cue.
            pictureLinked = Math.abs(video.duration - length) < 0.25;
            find('[data-tl="preview"]').hidden = !pictureLinked;
        });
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
        if (previewing && video) video.currentTime = playhead;
    }

    /* Drift is measured by the screen every two seconds. Keep one pass of the film. */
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
        const points = drift.filter((item) => item.screen === screen()?.device_id).sort((a, b) => a.at - b.at);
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
            screen: () => { screenId = button.dataset.id; selectedId = null; render(); },
            preview: togglePreview,
            follow,
            add: () => addCue(),
            undo,
            save,
            try: tryCue,
            delete: () => deleteCue(),
            done: () => select(null),
            reload: () => { schedule = null; builtKey = ''; render(); },
            films: () => {
                window.addEventListener('hashchange', () => openMediaPicker(leaderId), { once: true });
                window.location.hash = '#/';
            },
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
        if (event.target.matches?.('[data-tl-field]')) editField(event.target, true);
    });

    document.addEventListener('keydown', (event) => {
        if (route.name !== 'schedule') return;
        const typing = ['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName);
        if (event.key === 'Escape') {
            if (drag) cancelDrag();
            else if (selectedId) select(null);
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
