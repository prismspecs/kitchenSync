'use strict';

const LOCAL_DEVICE_ID = 'remote-leader';
const REFRESH_MS = 1500;
const CONFIG_REQUEST_COOLDOWN_MS = 12000;
const MEDIA_REQUEST_COOLDOWN_MS = 20000;
const LOGS_CACHE_MS = 8000;
// Wording only: within one frame at 25 fps a screen reads as "In sync".
const IN_SYNC_SECONDS = 0.04;

const CRITICAL_KEYS = new Set([
    'role',
    'sync_mode',
    'sync_peer_ip',
    'cluster_name',
    'wifi_ssid',
    'wifi_password',
    'hotspot_password',
]);

const SECRET_KEYS = new Set(['wifi_password', 'hotspot_password']);

// Saved on their own, at once (see Subtitles): a screen restarts for any other key in the same update.
const SUBTITLE_KEYS = ['subtitles_on', 'subtitle_file', 'display_subtitles'];

/*
 * The settings page: what goes where, in the order someone meets it. Each tab
 * runs from everyday to specialist, and so does the page as a whole.
 * A device decides which fields exist; this only arranges them. A field that is
 * not listed here shows under "Other", so nothing can go missing.
 */
const SETTINGS_TABS = {
    config: [
        { title: 'Screen', keys: ['device_id', 'video_file', 'crop_mode', 'role'] },
        { title: 'Sound', keys: ['enable_audio', 'audio_output'] },
        { title: 'Subtitles', subtitles: true },
        { title: 'Lights, motors and more', cues: true },
        {
            title: 'WiFi at the venue',
            note: 'Leave the name empty and the screens use a network of their own.',
            keys: ['wifi_ssid', 'wifi_password'],
        },
    ],
    advanced: [
        { title: 'Files', keys: ['schedule_file', 'enable_caching', 'remote_sync_mode', 'midi_port', 'enable_midi', 'enable_osc'] },
        { title: 'Picture size', note: 'Leave both at 0 to use the size of the video.', keys: ['video_width', 'video_height'] },
        {
            title: 'kSync network',
            note: 'The private WiFi the screens make when the venue has none.',
            keys: ['cluster_name', 'hotspot_password', 'sync_peer_ip'],
        },
        { title: 'Finding faults', keys: ['overlay', 'enable_system_logging', 'enable_deviation_log'] },
        { title: 'Keeping in sync', keys: ['sync_mode', 'video_offset', 'enable_latency_compensation'] },
        {
            title: 'Sync tuning',
            note: 'The defaults suit almost every show.',
            keys: [
                'tick_interval', 'max_drift', 'min_drift', 'kp', 'min_rate', 'max_rate', 'max_samples',
                'position_poll_interval', 'emulated_render_lag',
            ],
        },
    ],
};

const ADVANCED_TABS = new Set(['advanced', 'logs']);

/* Plain words for a setting. Anything missing keeps the device's own wording. */
const SETTING_WORDS = {
    device_id: { label: 'Name', help: 'Letters, numbers and hyphens, like ks-lobby.' },
    video_file: { label: 'Video' },
    crop_mode: { label: 'Picture', options: { letterbox: 'Show the whole picture', 'crop-to-fill': 'Fill the screen' } },
    role: {
        label: 'What this screen does',
        options: {
            leader: 'Keeps time for the others',
            collaborator: 'Follows the one that keeps time',
            bystander: 'Waits to be set up',
        },
    },
    enable_audio: { label: 'Play sound' },
    audio_output: { label: 'Sound comes out of', options: { hdmi: 'The TV (HDMI)', headphone: 'The headphone jack' } },
    wifi_ssid: { label: 'Network name' },
    wifi_password: { label: 'Password' },
    schedule_file: { label: 'Timeline file', help: 'Where this screen keeps its cues.' },
    enable_caching: { label: 'Copy videos from USB', help: 'Plays from the internal drive instead of the stick.' },
    remote_sync_mode: {
        label: 'How videos are copied',
        help: 'rsync needs SSH between the devices.',
        options: { http: 'Over the web (standard)', rsync: 'rsync' },
    },
    midi_port: { label: 'MIDI port number', help: 'Only matters with more than one MIDI box.' },
    enable_midi: { label: 'Send MIDI', help: 'This screen runs an older kSync. After an update it is automatic.' },
    enable_osc: { label: 'Send OSC', help: 'This screen runs an older kSync. After an update it is automatic.' },
    video_width: { label: 'Width' },
    video_height: { label: 'Height' },
    cluster_name: {
        label: 'Installation name',
        help: 'Screens only join others with the same name. Change it when two shows run in one building.',
    },
    hotspot_password: { label: 'Network password', help: 'At least 8 characters, the same on every screen.' },
    sync_peer_ip: {
        label: 'Direct cable address',
        help: 'Only for two devices joined by one network cable. Enter the other device\'s address. Everyone else leaves it empty: filling it in stops sync to all other screens.',
    },
    overlay: { label: 'Show sync numbers on the TV' },
    enable_system_logging: { label: 'Write a detailed log' },
    enable_deviation_log: { label: 'Record drift', help: 'Saves how far off this screen was, for tracking down sync problems.' },
    sync_mode: {
        label: 'Sync method',
        help: 'Must be the same on every screen. Network clock is more exact but less proven.',
        options: { udp: 'Standard', netclock: 'Network clock' },
    },
    video_offset: {
        label: 'Screen delay (seconds)',
        help: 'For a TV that shows its picture later or earlier than the rest. Plus delays this screen, minus hurries it.',
    },
    enable_latency_compensation: { label: 'Allow for network delay' },
};

const view = document.getElementById('view');
const toastEl = document.getElementById('toast');

// Changes with every update of kSync on the computer that serves this page.
const PAGE_VERSION = document.querySelector('meta[name="ksync-version"]')?.content;

let state = null;
let route = readRoute();
let gridKey = '';
let detailKey = '';
let formDirty = false;
let toastTimer = null;
let connected = false;
// What the last press of Play or Stop should lead to, until the show confirms it.
let transportRequest = null;
let mediaPickerDeviceId = null;
let mediaPickerKey = '';
// When the last state arrived, to count the video on from it.
let stateReceivedAt = 0;

const activeTabs = new Map();
const configRequestedAt = new Map();
const mediaRequestedAt = new Map();
const logsCache = new Map();
const logsInFlight = new Set();
const pendingSaveUntil = new Map();
// Screens renamed from this page: old name -> { to, until }. The screen restarts
// for a few seconds, and this page follows it to its new name meanwhile.
const renamedHere = new Map();
const RENAME_MEMORY_MS = 60000;
const NAME_PREFIX = 'ks-';
const NAME_ENDING_MAX = 21;
const uploadJobs = new Map();
const uploadPollTimers = new Map();

/* ---------- Utilities ---------- */

function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[char]));
}

function readRoute() {
    const hash = window.location.hash || '#/';
    if (hash === '#/schedule') return { name: 'schedule' };
    if (hash === '#/password') return { name: 'password' };
    const match = hash.match(/^#\/device\/(.+)$/);
    if (match) {
        return { name: 'device', id: decodeURIComponent(match[1]) };
    }
    return { name: 'grid' };
}

function hrefFor(deviceId) {
    return `#/device/${encodeURIComponent(deviceId)}`;
}

function isLocal(device) {
    return device?.device_id === LOCAL_DEVICE_ID;
}

/* What a screen is called now, if it was renamed lately. Follows a chain of renames. */
function renamedTo(deviceId) {
    const now = Date.now();
    let name = deviceId;
    for (let step = 0; step < 4; step += 1) {
        const local = renamedHere.get(name);
        const next = state?.renamed?.[name] || (local && local.until > now ? local.to : null);
        if (!next || next === name) break;
        name = next;
    }
    return name === deviceId ? null : name;
}

/* The part of a screen's name that is typed: everything after ks-. */
function nameEnding(name) {
    const text = String(name ?? '');
    return text.startsWith(NAME_PREFIX) ? text.slice(NAME_PREFIX.length) : text;
}

function tidyNameEnding(text) {
    return String(text ?? '')
        .trim()
        .toLowerCase()
        .replace(/[\s_]+/g, '-')
        .replace(/^ks-/, '')
        .replace(/-{2,}/g, '-')
        .replace(/^-+|-+$/g, '');
}

function nameProblem(ending, ownId) {
    if (!ending) return 'Type a name.';
    if (!/^[a-z0-9-]+$/.test(ending)) return 'Use only letters, numbers and hyphens.';
    if (ending.length > NAME_ENDING_MAX) return `Up to ${NAME_ENDING_MAX} characters after ks-.`;
    const full = NAME_PREFIX + ending;
    if ((state?.devices || []).some((device) => device.device_id === full && device.device_id !== ownId)) {
        return `Another screen is called ${full}.`;
    }
    return '';
}

function deviceById(deviceId) {
    return state?.devices?.find((device) => device.device_id === deviceId) || null;
}

function roleKey(role) {
    const value = String(role || '').toLowerCase();
    return ['leader', 'collaborator', 'bystander'].includes(value) ? value : 'bystander';
}

function isDrifting(device) {
    return String(device.status || '').toLowerCase() === 'syncing'
        && Math.abs(Number(device.sync_deviation) || 0) > IN_SYNC_SECONDS;
}

function statusKey(device) {
    if (!device.online) return 'offline';
    if (isDrifting(device)) return 'drifting';
    const value = String(device.status || '').toLowerCase();
    const normalized = value === 'leader' ? 'leading' : value;
    if (normalized === 'leading' && device.is_playing === false) return 'ready';
    return ['ready', 'leading', 'syncing'].includes(normalized) ? normalized : 'unknown';
}

/* Plain words for everyone. The numbers behind them show in Advanced. */
function statusLabel(device) {
    if (!device.online) return 'Check its power';
    if (roleKey(device.role) === 'bystander') return 'Waiting to be set up';
    if (device.is_playing === true) return 'Playing';
    if (device.is_playing === false) return 'Stopped';
    switch (statusKey(device)) {
        case 'leading': return 'Keeps time';
        case 'syncing': return 'In sync';
        case 'drifting': return 'Catching up';
        case 'ready': return 'Ready';
        default: return 'Connected';
    }
}

/* "00100_teaser_v1_rough_h264.mp4" reads as "00100 teaser v1 rough". */
function videoTitle(file) {
    if (!file) return 'No video chosen';
    return videoLabel(file)
        .replace(/\.[^.]+$/, '')
        .replace(/(_pi[45])?_(h26[45]|hevc)$/i, '')
        .replace(/_+/g, ' ')
        .trim() || videoLabel(file);
}

function videoLabel(file) {
    if (!file) return 'No video';
    const parts = String(file).split('/');
    return parts[parts.length - 1] || file;
}

function mediaEntry(device, filename) {
    if (!filename) return null;
    const candidates = [
        ...(device?.media || []),
        ...(state?.leader_media || []),
    ];
    return candidates.find((item) => item.name === filename) || null;
}

function thumbnailUrl(device, filename = device?.video_file) {
    if (!filename) return '';
    const entry = mediaEntry(device, filename);
    const version = entry?.mtime || entry?.size || '';
    const suffix = version ? `&v=${encodeURIComponent(version)}` : '';
    return `/api/thumbnail?filename=${encodeURIComponent(filename)}${suffix}`;
}

/* Copying a video from a screen to this computer. The button asks the
   controller, the screen sends the file, and state.fetch_jobs says how far it is.
   Polls only touch the words, so a focused button is never replaced. */
const screenLabel = (device) => device?.label || device?.device_id || '';
const copyRefused = new Map();      // file name -> why the last try was refused

function hasLocalCopy(filename) {
    return (state?.leader_media || []).some((item) => item.name === filename);
}

/* The screen itself if it has the video and is on, else any screen that does. */
function copySource(filename, preferred) {
    const has = (device) => device?.online && !isLocal(device) && (device.media || []).some((item) => item.name === filename);
    return has(preferred) ? preferred : (state?.devices || []).find(has) || null;
}

function copyOffer(filename, preferred) {
    if (!filename || hasLocalCopy(filename)) return { sig: '', html: '' };
    const job = state?.fetch_jobs?.[filename];
    const from = (id) => esc(screenLabel(deviceById(id)) || id);
    if (job && (job.status === 'waiting' || job.status === 'copying')) {
        const percent = job.total > 0 ? Math.min(99, Math.floor(job.bytes / job.total * 100)) : 0;
        const text = `Copying from ${from(job.device_id)}: ${percent}%`;
        return { sig: text, html: `<span role="status">${text}</span>` };
    }
    if (job?.status === 'done') return { sig: 'done', html: '<span role="status">Copied</span>' };
    const source = copySource(filename, preferred);
    if (!source) return { sig: '', html: '' };
    const size = (source.media || []).find((item) => item.name === filename)?.size;
    const why = copyRefused.get(filename) || (job?.status === 'error' ? job.error : '');
    const sig = `${source.device_id}|${size}|${why}`;
    return {
        sig,
        html: `${why ? `<span role="alert">${esc(why)}</span>` : ''}
            <button class="btn" type="button" data-copy-start data-device="${esc(source.device_id)}"
                    data-file="${esc(filename)}">Copy it from ${esc(screenLabel(source))}${size
                    ? ` <span class="adv">${Math.round(size / 1e6)} MB</span>` : ''}</button>`,
    };
}

function copyOfferHtml(filename, preferred) {
    const offer = copyOffer(filename, preferred);
    return `<span class="copy-offer" data-copy-file="${esc(filename || '')}"
        data-copy-from="${esc(preferred?.device_id || '')}" data-sig="${esc(offer.sig)}">${offer.html}</span>`;
}

function refreshCopyOffers(root) {
    root.querySelectorAll('[data-copy-file]').forEach((el) => {
        const offer = copyOffer(el.dataset.copyFile, deviceById(el.dataset.copyFrom));
        if (el.dataset.sig === offer.sig) return;
        el.dataset.sig = offer.sig;
        el.innerHTML = offer.html;
    });
}

async function startCopy(button) {
    const { device, file } = button.dataset;
    button.disabled = true;
    copyRefused.delete(file);
    try {
        await postJson('/api/media/fetch', { device_id: device, filename: file });
        state.fetch_jobs = { ...state.fetch_jobs, [file]: { device_id: device, status: 'waiting', bytes: 0, total: 0 } };
    } catch (error) {
        copyRefused.set(file, error.message);
    }
    refreshCopyOffers(document);
}

function targetCodecLabel(device) {
    if (isLocal(device)) return 'No conversion';
    return String(device?.pi_model || '').includes('Raspberry Pi 4') ? 'H.264' : 'H.265';
}

function fmtLatency(ms) {
    if (ms == null || !Number.isFinite(Number(ms))) return '—';
    return `${Number(ms).toFixed(1)} ms`;
}

function fmtDeviation(value) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    const ms = Number(value) * 1000;
    return `${ms > 0 ? '+' : ''}${ms.toFixed(1)} ms`;
}

function fmtRate(value) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return `${Number(value).toFixed(4)}×`;
}

function fmtSize(bytes) {
    if (!Number.isFinite(Number(bytes)) || Number(bytes) <= 0) return '—';
    return `${(Number(bytes) / (1024 * 1024)).toFixed(1)} MB`;
}

/* 75 reads as "1:15". */
function fmtMinutes(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function fmtTime(seconds) {
    if (!seconds) return 'just now';
    const delta = Math.max(0, Date.now() / 1000 - Number(seconds));
    if (delta < 3) return 'just now';
    if (delta < 60) return `${Math.floor(delta)}s ago`;
    if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
    return `${Math.floor(delta / 3600)}h ago`;
}

function fmtValue(value) {
    if (typeof value === 'boolean') return value ? 'on' : 'off';
    if (value === '' || value == null) return 'empty';
    return String(value);
}

async function postJson(path, payload) {
    const response = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload || {}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(data.error || data.message || `HTTP ${response.status}`);
    }
    return data;
}

function toast(message, kind = 'info') {
    toastEl.textContent = message;
    toastEl.className = kind === 'error' ? 'toast toast-error' : 'toast';
    toastEl.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { toastEl.hidden = true; }, kind === 'error' ? 9000 : 4200);
}

function isEditingConfig() {
    const active = document.activeElement;
    if (!active || !active.closest) return false;
    if (!['INPUT', 'SELECT', 'TEXTAREA'].includes(active.tagName)) return false;
    return Boolean(active.closest('.config-form')) && !active.closest('[data-subtitles]');
}

/* ---------- Data requests ---------- */

function requestConfig(deviceId, quiet = false) {
    configRequestedAt.set(deviceId, Date.now());
    postJson('/api/config/request', { device_id: deviceId }).catch((error) => {
        if (!quiet) toast(`Config request failed: ${error.message}`, 'error');
    });
}

function requestMedia(deviceId, quiet = false) {
    mediaRequestedAt.set(deviceId, Date.now());
    postJson('/api/media/request', { device_id: deviceId }).catch((error) => {
        if (!quiet) toast(`Media request failed: ${error.message}`, 'error');
    });
}

function autoRequestSnapshots() {
    if (!state?.devices) return;
    const now = Date.now();
    state.devices.forEach((device) => {
        if (isLocal(device) || !device.online) return;

        if (!device.config && now - (configRequestedAt.get(device.device_id) || 0) > CONFIG_REQUEST_COOLDOWN_MS) {
            requestConfig(device.device_id, true);
        }

        if (device.media == null && now - (mediaRequestedAt.get(device.device_id) || 0) > MEDIA_REQUEST_COOLDOWN_MS) {
            requestMedia(device.device_id, true);
        }
    });
}

async function refresh() {
    if (isEditingConfig()) return;

    try {
        const response = await fetch('/api/state', { cache: 'no-store' });
        if (response.status === 401) {
            loggedOut();
            return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        state = await response.json();
        stateReceivedAt = performance.now();
        Displays.settle(state.devices || []);
        Subtitles.settle(state.devices || []);
        setConnection(true);
        autoRequestSnapshots();
        restoreActiveUploadsFromState();
        syncUploadFromState();
        if (reloadedForUpdate()) return;
        render();
    } catch (error) {
        setConnection(false);
        if (!state) {
            view.innerHTML = `
                <div class="empty" style="margin-top: 56px;">
                    <div class="empty-title">Controller unreachable</div>
                    <p class="empty-text">
                        The browser could not reach the kSync controller at
                        <code>${esc(window.location.host)}</code>. Check that the controller
                        process is running and that this computer is on the same network.
                    </p>
                    <button class="btn" type="button" data-action="reload">Try again</button>
                </div>
            `;
        }
    }
}

/* A page that was open during an update still runs the old scripts. Load the new
   ones by itself, but not at the cost of unsaved work or an upload. Once per
   version, so that nothing can make it reload forever. */
function reloadedForUpdate() {
    const version = state.page_version;
    if (!version || version === PAGE_VERSION) return false;
    const busy = formDirty || Timeline.isDirty() || document.activeElement?.matches('input, select, textarea')
        || [...uploadJobs.values()].some((job) => job.status === 'uploading');
    if (busy || window.sessionStorage.getItem('ksync.loaded') === version) return false;
    window.sessionStorage.setItem('ksync.loaded', version);
    window.location.reload();
    return true;
}

/* The login ran out or the password changed. Reloading shows the login, but not
   at the cost of unsaved work. */
function loggedOut() {
    if (!formDirty && !Timeline.isDirty()) {
        window.location.reload();
    } else if (toastEl.hidden) {
        toast('You were logged out. Log in to kSync in a new tab, then save here.', 'error');
    }
}

function setConnection(ok) {
    connected = ok;
    if (!ok) renderTopbar();
}

/* ---------- Rendering: shell ---------- */

function render() {
    if (!state) return;
    route = readRoute();
    document.body.dataset.route = route.name;
    renderTopbar();
    renderDock();
    populateDatalists();

    if (route.name === 'device') {
        renderDetail();
    } else if (route.name === 'schedule') {
        Timeline.render();
    } else if (route.name === 'password') {
        Password.render();
    } else {
        renderGrid();
    }
    renderMediaSidebar();
    refreshSubtitleRows(document);
}

function screens() {
    return (state?.devices || []).filter((device) => !isLocal(device));
}

/* The screen that keeps time, or this computer when no leader is around. */
function timekeeper() {
    const leader = screens().find((device) => roleKey(device.role) === 'leader');
    return leader || (state?.devices || []).find(isLocal) || null;
}

function renderTopbar() {
    const text = document.getElementById('clusterText');
    const dot = document.querySelector('#clusterPill .dot');
    if (!text || !dot) return;

    const all = screens();
    const online = all.filter((device) => device.online).length;
    const noun = all.length === 1 ? 'screen' : 'screens';
    let label = 'Looking for screens';
    let key = 'ready';
    if (!connected) {
        label = 'Lost contact with kSync. Retrying';
        key = 'offline';
    } else if (all.length) {
        label = online === all.length ? `${online} ${noun} online` : `${online} of ${all.length} ${noun} online`;
        key = online === all.length ? 'syncing' : 'offline';
    }
    // This is a live region: only touch it when the words change.
    if (text.textContent !== label) text.textContent = label;
    dot.className = `dot dot-${key}`;
}

/* true or false when the show says so, null when its device runs a version of
   kSync that does not report it. */
function showIsPlaying() {
    const source = timekeeper();
    if (!source) return false;
    if (isLocal(source)) return Boolean(state.is_playing);
    return typeof source.is_playing === 'boolean' ? source.is_playing : null;
}

function videoLength(device) {
    return Number(device?.duration) || Number(mediaEntry(device, device?.video_file)?.duration) || 0;
}

/* Seconds into the video right now, counted on from the last report. null when
   nothing plays, or when the show does not say where it is. */
function livePosition() {
    const source = timekeeper();
    const length = videoLength(source);
    if (!connected || !length || showIsPlaying() !== true) return null;
    const reported = isLocal(source) ? state.video_pos : source.position;
    if (typeof reported !== 'number') return null;
    return (reported + (performance.now() - stateReceivedAt) / 1000) % length;
}

function settleTransportRequest() {
    if (!transportRequest) return;
    const playing = showIsPlaying();
    if (playing === null || playing === transportRequest.playing) {
        transportRequest = null;
    } else if (Date.now() > transportRequest.deadline) {
        toast(transportRequest.playing
            ? 'The video did not start. Turn on Advanced and look in the Logs tab of the screen that keeps time.'
            : 'The video did not stop. Check that the screen is still on the network.', 'error');
        transportRequest = null;
    }
}

function renderDock() {
    const dock = document.getElementById('dock');
    if (!dock) return;
    dock.hidden = route.name !== 'grid';

    const source = timekeeper();
    const file = source?.video_file || '';
    const ready = connected && screens().some((device) => device.online);

    settleTransportRequest();
    // One button when the show tells us what it is doing, both when it cannot.
    const playing = transportRequest ? transportRequest.playing : showIsPlaying();
    const play = dock.querySelector('.dock-play');
    const stop = dock.querySelector('.dock-stop');
    const focused = document.activeElement === play || document.activeElement === stop;
    play.disabled = !ready || !file;
    stop.disabled = !ready;
    play.hidden = playing === true;
    stop.hidden = playing === false;
    if (focused) (play.hidden ? stop : play).focus();

    const subtitles = dock.querySelector('.dock-subtitles');
    const capable = connected && screens().some((device) => device.online && Subtitles.supported(device));
    subtitles.hidden = !capable;
    subtitles.setAttribute('aria-checked', String(capable && Subtitles.allOn(screens())));

    paintDock();
    Look.setVideo(thumbnailUrl(source));
}

/* Without a position the stop waits at the start rather than showing a guess. */
function paintDock() {
    const position = livePosition();
    const length = videoLength(timekeeper());
    const line = document.getElementById('dockLine');
    line.classList.toggle('is-live', position !== null);
    line.style.setProperty('--at', position === null ? 0 : position / length);
    const words = {
        dockNow: position === null ? '' : fmtMinutes(position),
        dockLength: length ? fmtMinutes(length) : '',
    };
    Object.entries(words).forEach(([id, text]) => {
        const el = document.getElementById(id);
        if (el.textContent !== text) el.textContent = text;
    });
}

async function sendTransport(playing) {
    try {
        await postJson(playing ? '/api/play' : '/api/stop', {});
        // The button and the tiles change by themselves. Say it only when an
        // older device leaves them unchanged.
        if (showIsPlaying() === null) toast(playing ? 'Play sent to every screen.' : 'Stop sent to every screen.', 'ok');
        transportRequest = { playing, deadline: Date.now() + 15000 };
        renderDock();
        // Ask the show what it did instead of waiting for its next report.
        window.setTimeout(() => postJson('/api/discover', {}).catch(() => {}), 1200);
        window.setTimeout(refresh, 400);
    } catch (error) {
        toast(`That did not reach kSync: ${error.message}`, 'error');
    }
}

function populateDatalists() {
    const videoList = document.getElementById('videoOptions');
    if (videoList) {
        const html = (state.available_videos || [])
            .map((name) => `<option value="${esc(name)}"></option>`)
            .join('');
        if (videoList.innerHTML !== html) videoList.innerHTML = html;
    }

    const scheduleList = document.getElementById('scheduleOptions');
    if (scheduleList) {
        const html = (state.available_schedules || [])
            .map((name) => `<option value="${esc(name)}"></option>`)
            .join('');
        if (scheduleList.innerHTML !== html) scheduleList.innerHTML = html;
    }
}

/* ---------- Rendering: grid ---------- */

function renderGrid() {
    document.title = 'kSync';
    const nodes = (state.devices || [])
        .filter((device) => !isLocal(device))
        .sort((a, b) => {
            const onlineDelta = Number(b.online) - Number(a.online);
            if (onlineDelta !== 0) return onlineDelta;
            const roleRank = { leader: 0, collaborator: 1, bystander: 2 };
            const roleDelta = (roleRank[a.role] ?? 3) - (roleRank[b.role] ?? 3);
            if (roleDelta !== 0) return roleDelta;
            return String(a.label || a.device_id).localeCompare(String(b.label || b.device_id));
        });

    const key = JSON.stringify(nodes.map((device) => [
        device.device_id,
        device.label,
        device.online,
        device.role,
        device.ip,
        device.pi_model,
        device.video_file,
        mediaEntry(device, device.video_file)?.mtime || '',
        hasLocalCopy(device.video_file),
        Displays.videos(device),
        device.video_driver,
        device.is_optimized,
        Subtitles.supported(device),
    ]));
    const hasLeader = nodes.some((device) => roleKey(device.role) === 'leader');

    if (key !== gridKey || !view.querySelector('[data-view="grid"]')) {
        gridKey = key;
        const controller = (state.devices || []).find(isLocal);
        view.innerHTML = `
            <section class="page" data-view="grid">
                <h1 class="sr-only">Screens</h1>
                ${nodes.length ? '' : emptyGridHtml()}
                <div class="device-grid" id="deviceGrid">
                    ${nodes.map((device) => deviceCardHtml(device)).join('')}
                    ${controller ? deviceCardHtml(controller, true, hasLeader) : ''}
                </div>
            </section>
        `;
    }

    document.querySelectorAll('[data-card-id]').forEach((card) => {
        const device = deviceById(card.dataset.cardId);
        if (device) updateCardLive(card, device);
    });
}

function emptyGridHtml() {
    return `
        <div class="empty">
            <div class="empty-title">Looking for screens</div>
            <p class="empty-text">
                Plug in a kSync box on the same network as this computer and its
                screen appears here within about 10 seconds. Guest WiFi often keeps
                devices apart, so use a cable or the main network.
            </p>
            <button class="btn" type="button" data-action="scan">Look again</button>
        </div>
    `;
}

/* Values that change on every poll; updateCardLive refreshes these in place. */
function liveFacts(device) {
    return {
        drift: roleKey(device.role) === 'collaborator' ? fmtDeviation(device.sync_deviation) : '—',
        latency: fmtLatency(device.latency_ms),
        seen: device.online ? 'now' : fmtTime(device.last_seen || 0),
        sync: device.config?.values?.sync_mode || '—',
    };
}

function deviceCardHtml(device, isController = false, hasLeader = true) {
    const name = esc(device.label || device.device_id);
    const id = esc(device.device_id);
    const live = liveFacts(device);
    const facts = [
        ['Role', esc(isController ? 'controller' : roleKey(device.role))],
        ['Address', esc(device.ip || 'unknown')],
        ['Drift', esc(live.drift), 'drift'],
        ['Latency', esc(live.latency), 'latency'],
        ['Sync method', esc(live.sync), 'sync'],
        ['Last seen', esc(live.seen), 'seen'],
        ['Hardware', esc(device.pi_model || '—')],
        ['Player', esc(`${device.video_driver || '—'}${device.is_optimized ? ', HEVC' : ''}`)],
        ['File', esc(videoLabel(device.video_file))],
    ];

    // This computer matters to everyone only while it is the one keeping time.
    return `
        <article class="device-card ${isController && hasLeader ? 'adv' : ''}" data-card-id="${id}">
            <button class="card-select" type="button" data-action="select-media"
                    data-device="${id}" aria-label="Choose a video for ${name}"></button>
            ${renderThumbnail(device)}
            <div class="card-body">
                <h2 class="device-name">${name}</h2>
                <div class="card-status">
                    <span class="dot" data-card-dot aria-hidden="true"></span>
                    <span data-card-status></span>
                </div>
                <a class="card-settings" href="${hrefFor(device.device_id)}" aria-label="Settings for ${name}">
                    <svg aria-hidden="true" width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M3 6h7M15 6h2M3 14h2M10 14h7"/><circle cx="12.5" cy="6" r="2.2"/><circle cx="7.5" cy="14" r="2.2"/></svg>
                </a>
            </div>
            ${Subtitles.supported(device) ? `
                <button class="card-subtitles" type="button" role="switch" aria-checked="false" data-action="subtitles-screen"
                        data-device="${id}">Subtitles<span class="switch" aria-hidden="true"></span></button>` : ''}
            <dl class="card-facts adv">
                ${facts.map(([label, value, key]) => `
                    <dt>${label}</dt><dd ${key ? `data-fact="${key}"` : ''} title="${value}">${value}</dd>
                `).join('')}
            </dl>
        </article>
    `;
}

function renderThumbnail(device) {
    // One picture per display, side by side as the visitor sees them.
    if (Displays.hasOwnVideos(device)) {
        return `<div class="card-thumb split-picture">${Displays.pictures(device, Displays.videos(device), true)}</div>`;
    }
    const url = thumbnailUrl(device);
    const empty = url ? '' : 'is-empty';
    return `
        <div class="card-thumb ${empty}">
            ${url ? `<img src="${esc(url)}" alt="" loading="lazy"
                 onerror="this.parentElement.classList.add('is-empty'); this.remove();">` : ''}
            <canvas data-live="${esc(device.device_id)}" data-index="0" hidden></canvas>
            <span class="thumb-fallback">
                ${device.video_file ? 'No preview: this computer has no copy of the video' : 'No video yet'}
                ${copyOfferHtml(device.video_file, device)}
            </span>
        </div>
    `;
}

function updateCardLive(card, device) {
    card.classList.toggle('is-offline', !device.online);
    card.classList.toggle('is-open', mediaPickerDeviceId === device.device_id);

    refreshCopyOffers(card);
    card.querySelector('[data-card-dot]').className = `dot dot-${statusKey(device)}`;
    card.querySelector('[data-card-status]').textContent = statusLabel(device);
    const subtitles = card.querySelector('.card-subtitles');
    if (subtitles) {
        subtitles.setAttribute('aria-checked', String(Subtitles.isOn(device)));
        subtitles.disabled = !device.online;
    }

    Object.entries(liveFacts(device)).forEach(([key, value]) => {
        const el = card.querySelector(`[data-fact="${key}"]`);
        if (!el || el.textContent === value) return;
        el.textContent = value;
        el.title = value;
    });
}

/* ---------- Rendering: detail ---------- */

function renderDetail() {
    const device = deviceById(route.id);

    if (!device) {
        const newName = renamedTo(route.id);
        if (newName) {
            if (deviceById(newName)) {
                if (activeTabs.has(route.id)) activeTabs.set(newName, activeTabs.get(route.id));
                if (pendingSaveUntil.has(route.id)) pendingSaveUntil.set(newName, pendingSaveUntil.get(route.id));
                window.location.replace(hrefFor(newName));
                return;
            }
            document.title = 'Renaming - kSync';
            view.innerHTML = `
                <div class="empty" style="margin-top: 56px;">
                    <div class="empty-title">Renaming to ${esc(newName)}</div>
                    <p class="empty-text">The screen is restarting.</p>
                </div>
            `;
            return;
        }
        document.title = 'Device not found - kSync';
        view.innerHTML = `
            <div class="empty" style="margin-top: 56px;">
                <div class="empty-title">Device not found</div>
                <p class="empty-text">
                    <code>${esc(route.id)}</code> is not in the current device list. It may
                    have left the network or been renamed.
                </p>
                <a class="btn" href="#/">Back to devices</a>
            </div>
        `;
        return;
    }

    document.title = `${device.label || device.device_id} - kSync`;
    const tab = activeTab(device.device_id);
    const mediaSignature = (isLocal(device) ? (state.leader_media || []) : (device.media || []))
        .map((item) => `${item.name}:${item.size}`)
        .join(',');
    const key = [
        device.device_id,
        device.config?.updated_at || 0,
        mediaSignature,
        JSON.stringify(device.displays || null),
        device.online ? 1 : 0,
        device.video_file || '',
        device.video_driver || '',
        device.label || '',
        JSON.stringify(state.subtitle_files || []),
        JSON.stringify(SUBTITLE_KEYS.map((key) => device.config?.values?.[key] ?? null)),
        JSON.stringify(device.displays?.subtitles || null),
    ].join('|');

    if (document.querySelector('.detail') && (key === detailKey || (formDirty && document.querySelector('.config-form')))) {
        updateDetailLive(device);
        applyTab(device.device_id);
        return;
    }

    detailKey = key;
    formDirty = false;
    const role = roleKey(device.role);

    view.innerHTML = `
        <section class="detail" data-detail-id="${esc(device.device_id)}">
            <a class="back" href="#/">← All screens</a>
            <div class="detail-head">
                <div>
                    <span class="state" data-live="header-state">
                        <span class="dot dot-${statusKey(device)}"></span>${esc(statusLabel(device))}
                    </span>
                    <h1 class="detail-title">${esc(device.label || device.device_id)}</h1>
                    <p class="detail-sub adv">
                        <span>${isLocal(device) ? 'controller' : role}</span>
                        ${device.label && device.label !== device.device_id ? `<span>${esc(device.device_id)}</span>` : ''}
                        <span>${esc(device.ip || 'address unknown')}</span>
                        ${device.pi_model ? `<span>${esc(device.pi_model)}</span>` : ''}
                    </p>
                </div>
                <div class="detail-actions">
                    <a class="btn btn-ghost adv" href="/classic">Classic controls</a>
                    <button class="btn adv" type="button" data-action="config-refresh" data-device="${esc(device.device_id)}">Refresh config</button>
                    <button class="btn adv" type="button" data-action="media-refresh" data-device="${esc(device.device_id)}">Refresh media</button>
                </div>
            </div>

            ${device.online ? '' : `
                <div class="banner">
                    <strong>Offline.</strong> Showing the last status we saw
                    ${device.last_seen ? `(${esc(fmtTime(device.last_seen))})` : ''}.
                    Commands may not reach this device until it reconnects.
                </div>
            `}

            ${renderStats(device)}

            <nav class="tabs" role="tablist" aria-label="Device sections">
                ${tabButton('config', 'Settings', tab)}
                ${tabButton('media', 'Videos', tab)}
                ${tabButton('advanced', 'Advanced', tab)}
                ${tabButton('logs', 'Logs', tab)}
            </nav>

            ${renderConfig(device, tab)}
            <section class="panel" data-panel="media" ${tab === 'media' ? '' : 'hidden'} role="tabpanel">
                <div data-videos-of="${esc(device.device_id)}">${renderMedia(device)}</div>
                ${renderUpload(device)}
            </section>
            <section class="panel" data-panel="logs" ${tab === 'logs' ? '' : 'hidden'} role="tabpanel">
                ${renderLogs(device)}
            </section>
        </section>
    `;

    if (tab === 'logs') loadLogs(device.device_id);
}

function tabButton(tab, label, activeTab) {
    const active = tab === activeTab;
    return `
        <button class="tab ${active ? 'active' : ''} ${ADVANCED_TABS.has(tab) ? 'adv' : ''}" type="button" role="tab"
                data-tab="${tab}" aria-selected="${active ? 'true' : 'false'}">${label}</button>
    `;
}

function renderStats(device) {
    const tiles = [
        ['Status', `<span data-live="status">${esc(statusLabel(device))}</span>`],
        ['Latency', `<span data-live="latency">${esc(fmtLatency(device.latency_ms))}</span>`],
        ['Video', `<span data-live="video" title="${esc(device.video_file || '')}">${esc(videoLabel(device.video_file))}</span>`],
        ['Driver', esc(device.video_driver || '—')],
    ];

    const syncMode = device.config?.values?.sync_mode;
    if (syncMode) tiles.push(['Sync mode', esc(syncMode)]);

    if (!isLocal(device) && roleKey(device.role) === 'collaborator') {
        tiles.push(['Deviation', `<span data-live="deviation">${esc(fmtDeviation(device.sync_deviation))}</span>`]);
        tiles.push(['Rate', `<span data-live="rate">${esc(fmtRate(device.playback_rate))}</span>`]);
        tiles.push(['Hard seeks', `<span data-live="seeks">${esc(String(device.hard_seeks || 0))}</span>`]);
    }

    if (!device.online && device.last_seen) {
        tiles.push(['Last seen', esc(fmtTime(device.last_seen))]);
    }

    return `
        <dl class="stats adv">
            ${tiles.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}
        </dl>
    `;
}

function updateDetailLive(device) {
    const setText = (name, value) => {
        const el = document.querySelector(`[data-live="${name}"]`);
        if (el) el.textContent = value;
    };

    const stateEl = document.querySelector('.detail-head [data-live="header-state"]');
    if (stateEl) {
        stateEl.innerHTML = `<span class="dot dot-${statusKey(device)}"></span>${esc(statusLabel(device))}`;
    }

    setText('status', statusLabel(device));
    setText('latency', fmtLatency(device.latency_ms));
    setText('video', videoLabel(device.video_file));
    setText('deviation', fmtDeviation(device.sync_deviation));
    setText('rate', fmtRate(device.playback_rate));
    setText('seeks', String(device.hard_seeks || 0));
}

/* ---------- Rendering: upload ---------- */

function renderUpload(device) {
    const isController = isLocal(device);
    const subtitle = isController
        ? 'Kept on this computer, ready to send to any screen.'
        : `Prepared here, then sent to ${device.label || device.device_id}.`;

    return `
        <section class="upload-panel" data-upload-panel="${esc(device.device_id)}">
            <div class="upload-head">
                <h2 class="upload-title">Add a video</h2>
                <p class="upload-sub">
                    ${esc(subtitle)}
                    <span class="adv">${isController ? 'It is not converted.' : `It is converted to ${esc(targetCodecLabel(device))}.`}</span>
                </p>
            </div>
            <div data-upload-body>${uploadBodyHtml(device, uploadJobs.get(device.device_id))}</div>
        </section>
    `;
}

function uploadBodyHtml(device, job) {
    const deviceId = device.device_id;
    const disabled = !device.online && !isLocal(device);

    if (!job) {
        return `
            <label class="upload-zone ${disabled ? 'is-disabled' : ''}"
                   data-upload-zone="${esc(deviceId)}"
                   for="upload-input-${esc(deviceId)}">
                <input class="upload-file"
                       id="upload-input-${esc(deviceId)}"
                       data-upload-input
                       data-device="${esc(deviceId)}"
                       type="file"
                       accept="video/*,.mkv,.mov,.mp4,.m4v,.hevc,.srt"
                       ${disabled ? 'disabled' : ''}>
                <span class="upload-icon" aria-hidden="true">↑</span>
                <span class="upload-zone-text">
                    <strong>${disabled ? 'This screen is not answering' : 'Drop a video or subtitles here'}</strong>
                    <span>${disabled
                        ? 'You can add videos once it is back.'
                        : 'or choose a file'}</span>
                </span>
            </label>
        `;
    }

    if (['uploading', 'converting', 'transferring'].includes(job.status)) {
        const percent = Math.max(0, Math.min(100, Number(job.percent) || 0));
        return `
            <div class="upload-job">
                <div class="upload-job-head">
                    <span class="upload-stage">${esc(job.stage)}</span>
                    <span class="upload-percent">${Math.round(percent)}%</span>
                </div>
                <div class="progress" role="progressbar"
                     aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(percent)}">
                    <div class="progress-fill" style="width: ${percent}%"></div>
                </div>
                <div class="upload-job-foot">
                    <span>${esc(job.detail || '')}</span>
                    <span class="upload-file-name">${esc(job.filename || '')}</span>
                </div>
            </div>
        `;
    }

    if (job.status === 'complete') {
        const filename = job.outputFilename || job.filename;
        return `
            <div class="upload-result">
                <div class="upload-result-text">
                    <strong>Upload complete</strong>
                    <span>${esc(filename)} is ready on
                        ${esc(isLocal(device) ? 'this controller' : (device.label || device.device_id))}.</span>
                </div>
                <div class="upload-result-actions">
                    <button class="btn btn-primary" type="button"
                            data-action="upload-load"
                            data-device="${esc(deviceId)}"
                            data-file="${esc(filename)}">
                        ${isLocal(device) ? 'Use in cluster' : 'Load on device'}
                    </button>
                    <button class="btn" type="button"
                            data-action="upload-reset"
                            data-device="${esc(deviceId)}">Upload another</button>
                </div>
            </div>
        `;
    }

    return `
        <div class="upload-result">
            <div class="upload-result-text">
                <strong>Upload failed</strong>
                <span>${esc(job.error || 'The upload could not be completed.')}</span>
            </div>
            <div class="upload-result-actions">
                <button class="btn btn-primary" type="button"
                        data-action="upload-reset"
                        data-device="${esc(deviceId)}">Try again</button>
            </div>
        </div>
    `;
}

function findUploadPanel(deviceId) {
    return Array.from(document.querySelectorAll('[data-upload-panel]'))
        .find((panel) => panel.dataset.uploadPanel === deviceId) || null;
}

function updateUploadUI(deviceId) {
    const panel = findUploadPanel(deviceId);
    const device = deviceById(deviceId);
    if (!panel || !device) return;
    const body = panel.querySelector('[data-upload-body]');
    if (body) body.innerHTML = uploadBodyHtml(device, uploadJobs.get(deviceId));
}

function setUpload(deviceId, patch) {
    const job = uploadJobs.get(deviceId);
    if (!job) return;
    Object.assign(job, patch);
    updateUploadUI(deviceId);
}

function transferDetail(transfer) {
    if (transfer.total > 0) {
        return `${fmtSize(transfer.bytes)} of ${fmtSize(transfer.total)} sent`;
    }
    return `${Math.round(Number(transfer.percent) || 0)}% sent`;
}

function startUpload(deviceId, file) {
    const device = deviceById(deviceId);
    if (!device || !file) return;

    if (!device.online && !isLocal(device)) {
        toast('This device is offline. Try again when it reconnects.', 'error');
        return;
    }

    const active = uploadJobs.get(deviceId);
    if (active && ['uploading', 'converting', 'transferring'].includes(active.status)) {
        toast('An upload is already in progress for this device.', 'info');
        return;
    }

    if (/\.srt$/i.test(file.name)) {
        uploadSubtitles(file);
        return;
    }

    const looksLikeVideo = file.type.startsWith('video/')
        || /\.(mp4|mov|mkv|m4v|hevc|avi|webm)$/i.test(file.name);
    if (!looksLikeVideo) {
        toast('Choose a video file to upload.', 'error');
        return;
    }

    uploadJobs.set(deviceId, {
        status: 'uploading',
        stage: 'Uploading source video',
        percent: 0,
        detail: `${fmtSize(file.size)} source`,
        filename: file.name,
        outputFilename: '',
        error: '',
    });
    updateUploadUI(deviceId);

    if (isLocal(device)) {
        uploadLocalFile(device, file);
    } else {
        uploadToDevice(device, file);
    }
}

/* A subtitle file is small: kept on this computer and sent to every screen, whichever
   screen's panel it was added in. */
function uploadSubtitles(file) {
    const formData = new FormData();
    formData.append('file', file);
    fetch('/api/media/upload', { method: 'POST', body: formData })
        .then(async (response) => {
            const result = await response.json().catch(() => ({}));
            if (!response.ok || result.status !== 'ok') throw new Error(result.message || `HTTP ${response.status}`);
            toast(`Subtitles added: ${file.name}`, 'ok');
            refresh();
        })
        .catch((error) => toast(`The subtitles were not added: ${error.message}`, 'error'));
}

function uploadLocalFile(device, file) {
    const deviceId = device.device_id;
    const formData = new FormData();
    formData.append('file', file);

    const xhr = new XMLHttpRequest();
    xhr.upload.addEventListener('progress', (event) => {
        if (!event.lengthComputable) return;
        setUpload(deviceId, {
            percent: (event.loaded / event.total) * 100,
            detail: `${fmtSize(event.loaded)} of ${fmtSize(event.total)} uploaded`,
        });
    });
    xhr.addEventListener('load', () => {
        let result = {};
        try { result = JSON.parse(xhr.responseText || '{}'); } catch (_) { result = {}; }
        if (xhr.status >= 200 && xhr.status < 300 && result.status === 'ok') {
            completeUpload(deviceId, result.filename);
        } else {
            failUpload(deviceId, result.message || `Upload failed (${xhr.status})`);
        }
    });
    xhr.addEventListener('error', () => failUpload(deviceId, 'Network error during upload'));
    xhr.open('POST', '/api/media/upload');
    xhr.send(formData);
}

function uploadToDevice(device, file) {
    const deviceId = device.device_id;
    const formData = new FormData();
    formData.append('file', file);

    const xhr = new XMLHttpRequest();
    xhr.upload.addEventListener('progress', (event) => {
        if (!event.lengthComputable) return;
        setUpload(deviceId, {
            percent: (event.loaded / event.total) * 100,
            detail: `${fmtSize(event.loaded)} of ${fmtSize(event.total)} uploaded to the controller`,
        });
    });
    xhr.addEventListener('load', () => {
        let result = {};
        try { result = JSON.parse(xhr.responseText || '{}'); } catch (_) { result = {}; }
        if (xhr.status >= 200 && xhr.status < 300 && result.status === 'started') {
            setUpload(deviceId, {
                status: 'converting',
                stage: `Converting to ${targetCodecLabel(device)}`,
                percent: 0,
                detail: 'Building a device-ready file',
                outputFilename: result.job?.output_filename || '',
            });
            pollUpload(deviceId);
        } else {
            failUpload(deviceId, result.message || `Upload failed (${xhr.status})`);
        }
    });
    xhr.addEventListener('error', () => failUpload(deviceId, 'Network error during upload'));
    xhr.open('POST', `/api/media/convert-and-upload?target_device_id=${encodeURIComponent(deviceId)}`);
    xhr.send(formData);
}

function pollUpload(deviceId) {
    const existing = uploadPollTimers.get(deviceId);
    if (existing) {
        window.clearTimeout(existing);
        uploadPollTimers.delete(deviceId);
    }

    const tick = async () => {
        const job = uploadJobs.get(deviceId);
        if (!job || !['converting', 'transferring'].includes(job.status)) {
            uploadPollTimers.delete(deviceId);
            return;
        }

        try {
            const response = await fetch(
                `/api/media/convert-status?device_id=${encodeURIComponent(deviceId)}`,
                { cache: 'no-store' }
            );
            const data = await response.json().catch(() => ({}));

            if (data.status === 'error') {
                failUpload(deviceId, data.error || 'Conversion failed');
                return;
            }
            if (data.status === 'complete') {
                completeUpload(deviceId, data.output_filename || job.outputFilename);
                return;
            }
            if (data.status === 'uploading') {
                setUpload(deviceId, {
                    status: 'transferring',
                    stage: 'Sending to device',
                    percent: Number(data.upload_progress) || 0,
                    detail: 'Streaming the converted file to the device',
                });
            } else if (data.status === 'queued' || data.status === 'converting') {
                setUpload(deviceId, {
                    status: 'converting',
                    stage: `Converting to ${targetCodecLabel(deviceById(deviceId))}`,
                    percent: Number(data.convert_progress) || 0,
                    detail: 'Building a device-ready file',
                });
            }
        } catch (_) {
            // Transient failure; keep polling until the job reaches a final state.
        }

        const current = uploadJobs.get(deviceId);
        if (current && ['converting', 'transferring'].includes(current.status)) {
            uploadPollTimers.set(deviceId, window.setTimeout(tick, 1200));
        } else {
            uploadPollTimers.delete(deviceId);
        }
    };

    tick();
}

function restoreActiveUploadsFromState() {
    if (!state?.devices) return;

    state.devices.forEach((device) => {
        const serverJob = device.conversion_job;
        if (!serverJob || !['queued', 'converting', 'uploading'].includes(serverJob.status)) return;

        const current = uploadJobs.get(device.device_id);
        if (current && ['uploading', 'converting', 'transferring'].includes(current.status)) return;

        const isTransferring = serverJob.status === 'uploading';
        uploadJobs.set(device.device_id, {
            status: isTransferring ? 'transferring' : 'converting',
            stage: isTransferring ? 'Sending to device' : `Converting to ${targetCodecLabel(device)}`,
            percent: Number(isTransferring ? serverJob.upload_progress : serverJob.convert_progress) || 0,
            detail: isTransferring ? 'Streaming the converted file to the device' : 'Resumed after page refresh',
            filename: serverJob.source_filename || '',
            outputFilename: serverJob.output_filename || '',
            error: '',
        });
        pollUpload(device.device_id);
    });
}

function syncUploadFromState() {
    if (!state?.devices) return;

    uploadJobs.forEach((job, deviceId) => {
        if (!['converting', 'transferring'].includes(job.status)) return;

        const transfer = deviceById(deviceId)?.transfer_job;
        if (!transfer) return;
        if (job.outputFilename && transfer.filename && transfer.filename !== job.outputFilename) return;

        if (transfer.status === 'error') {
            failUpload(deviceId, transfer.error || 'Transfer failed');
        } else if (transfer.status === 'complete') {
            completeUpload(deviceId, transfer.filename || job.outputFilename);
        } else if (job.status === 'transferring') {
            setUpload(deviceId, {
                percent: Number(transfer.percent) || 0,
                detail: transferDetail(transfer),
            });
        }
    });
}

function completeUpload(deviceId, filename) {
    const job = uploadJobs.get(deviceId);
    if (!job || job.status === 'complete') return;

    const timer = uploadPollTimers.get(deviceId);
    if (timer) {
        window.clearTimeout(timer);
        uploadPollTimers.delete(deviceId);
    }

    const finalName = filename || job.outputFilename || job.filename;
    Object.assign(job, {
        status: 'complete',
        stage: 'Upload complete',
        percent: 100,
        outputFilename: finalName,
        detail: '',
        error: '',
    });
    updateUploadUI(deviceId);

    mediaRequestedAt.delete(deviceId);
    requestMedia(deviceId, true);
    const device = deviceById(deviceId);
    toast(`${finalName} is ready on ${device?.label || deviceId}.`, 'ok');
}

function failUpload(deviceId, error) {
    const job = uploadJobs.get(deviceId);
    if (!job || job.status === 'error') return;

    const timer = uploadPollTimers.get(deviceId);
    if (timer) {
        window.clearTimeout(timer);
        uploadPollTimers.delete(deviceId);
    }

    Object.assign(job, {
        status: 'error',
        stage: 'Upload failed',
        error: String(error || 'Upload failed'),
    });
    updateUploadUI(deviceId);
    toast(`Upload failed: ${error}`, 'error');
}

function resetUpload(deviceId) {
    const timer = uploadPollTimers.get(deviceId);
    if (timer) {
        window.clearTimeout(timer);
        uploadPollTimers.delete(deviceId);
    }
    uploadJobs.delete(deviceId);
    updateUploadUI(deviceId);
}

/* ---------- Rendering: config ---------- */

function renderConfig(device, tab) {
    const config = device.config;

    if (!config) {
        return `
            <section class="panel" data-panel="config" ${tab === 'config' ? '' : 'hidden'} role="tabpanel">
                <div class="pending">
                    Asking <strong>${esc(device.device_id)}</strong> for its settings.
                    ${device.online ? '' : ' It is not answering right now.'}
                    <br>
                    <button class="btn" type="button" data-action="config-refresh" data-device="${esc(device.device_id)}">
                        Ask again
                    </button>
                </div>
            </section>
        `;
    }

    const values = config.values || {};
    const fields = new Map((config.fields || []).map((field) => [field.key, field]));
    // Subtitles are placed by renderSubtitleChoices, not as plain fields.
    const known = new Set([...Object.values(SETTINGS_TABS).flat().flatMap((group) => group.keys || []), ...SUBTITLE_KEYS]);
    const other = [...fields.keys()].filter((key) => !known.has(key));
    const panels = Object.entries(SETTINGS_TABS).map(([name, groups]) => {
        const all = name === 'advanced' && other.length ? [...groups, { title: 'Other', keys: other }] : groups;
        return `
            <section class="panel" data-panel="${name}" ${tab === name ? '' : 'hidden'} role="tabpanel">
                ${all.map((group) => renderSettingsGroup(group, fields, values, device)).join('')}
            </section>
        `;
    });

    // One form around both tabs, so one Save keeps the edits made in either.
    // Its own validation is off: a browser cannot point at a field on a hidden tab.
    return `
        <form class="config-form" data-device="${esc(device.device_id)}" data-role="${esc(config.role || device.role)}"
              autocomplete="off" novalidate ${tab in SETTINGS_TABS ? '' : 'hidden'}>
            ${panels.join('')}
            <p class="form-path adv">Saved in <code>${esc(config.config_path || 'ksync.ini')}</code> on this device.</p>
            ${renderMessage(shouldShowMessage(device) ? device.message : null)}
            <div class="form-actions">
                <button class="btn btn-primary" type="submit">Save changes</button>
                <p class="form-note">${isLocal(device)
                    ? 'Changes apply right away.'
                    : 'The video stops for a few seconds while kSync restarts itself with the new settings.'}</p>
                <button class="btn btn-danger adv" type="button" data-action="config-defaults" data-device="${esc(device.device_id)}">
                    Reset to defaults
                </button>
            </div>
        </form>
    `;
}

function renderSettingsGroup(group, fields, values, device) {
    const body = group.cues
        ? renderCueOutputs(device)
        : group.subtitles
        ? renderSubtitleChoices(device)
        : group.keys.filter((key) => fields.has(key) && !(key === 'video_file' && Displays.isOffered(device))).map((key) => renderField(fields.get(key), values[key])).join('');
    if (!body) return '';
    return `
        <div class="settings-group">
            <div class="settings-head">
                <h2>${esc(group.title)}</h2>
                ${group.note ? `<p>${esc(group.note)}</p>` : ''}
            </div>
            <div class="${group.cues ? 'cue-outputs' : 'form-grid'}">${body}</div>
        </div>
    `;
}

/* Cue outputs have no switches: the timeline and what is plugged in decide. So
   this reports, and links to the place where cues are made. */
function renderCueOutputs(device) {
    if (isLocal(device) || roleKey(device.role) !== 'leader') return '';
    const outputs = device.config?.cue_outputs;
    const count = (number) => `${number} ${number === 1 ? 'cue' : 'cues'}`;
    let rows;
    if (!outputs) {
        rows = [['OSC and MIDI', 'Automatic once this screen is updated. Until then they are switched on under Advanced, Files.']];
    } else {
        const { osc, midi, dmx, wiz } = outputs;
        let oscText = 'No cues yet.';
        if (!osc.available) oscText = 'Cannot be sent: the OSC software is missing on this device.';
        else if (osc.cues) oscText = `${count(osc.cues)}, sent over the network as the video plays.`;
        let midiText = midi.device ? 'Box plugged in. No cues yet.' : 'No cues yet, and no box plugged in.';
        if (midi.cues) {
            midiText = midi.device
                ? `${count(midi.cues)}, sent to the plugged-in box as the video plays.`
                : `${count(midi.cues)} waiting. Plug in the MIDI box, then press Stop and Play.`;
        }
        rows = [['OSC', oscText], ['MIDI', midiText]];
        if (dmx) {
            let dmxText = dmx.device ? 'USB box plugged in. No cues yet.' : 'No cues yet.';
            if (dmx.cues) {
                dmxText = dmx.device
                    ? `${count(dmx.cues)}, sent to the plugged-in USB box and any Art-Net box as the video plays.`
                    : `${count(dmx.cues)}, sent to the Art-Net box on the network as the video plays.`;
            }
            rows.push(['DMX', dmxText]);
        }
        if (wiz) rows.push(['Bulbs', wiz.cues ? `${count(wiz.cues)}, sent to the bulbs on the network as the video plays.` : 'No cues yet.']);
    }
    return `
        <dl>${rows.map(([name, text]) => `<dt>${esc(name)}</dt><dd>${esc(text)}</dd>`).join('')}</dl>
        <a class="btn" href="#/schedule">Edit timeline</a>
    `;
}

function renderField(field, value) {
    const id = esc(`field-${field.key}`);
    const key = esc(field.key);
    const words = SETTING_WORDS[field.key];
    const label = esc(words?.label || field.label);
    const help = words ? words.help : field.tooltip;
    const helpId = help ? `${id}-help` : '';
    const describedBy = help ? `aria-describedby="${helpId}"` : '';
    const helpHtml = help ? `<p class="field-help" id="${helpId}">${esc(help)}</p>` : '';
    const safeValue = value ?? '';

    if (field.type === 'bool') {
        return `
            <div class="field bool-field">
                <label class="field-label" for="${id}">
                    <input id="${id}" data-key="${key}" type="checkbox" ${safeValue ? 'checked' : ''} ${describedBy}>
                    <span>${label}</span>
                </label>
                ${helpHtml}
            </div>
        `;
    }

    let control;
    if (field.type === 'choice') {
        const options = (field.options || []).map((option) => `
            <option value="${esc(option)}" ${option === safeValue ? 'selected' : ''}>${esc(words?.options?.[option] || option)}</option>
        `).join('');
        control = `<select id="${id}" data-key="${key}" ${describedBy}>${options}</select>`;
    } else if (field.key === 'device_id') {
        const current = String(safeValue);
        control = `<span class="name-input">
                <span class="name-prefix" aria-hidden="true">${NAME_PREFIX}</span>
                <input id="${id}" data-key="${key}" data-name="${esc(current)}" type="text" value="${esc(nameEnding(current))}"
                       maxlength="${NAME_ENDING_MAX}" spellcheck="false" autocapitalize="off" autocomplete="off" ${describedBy}>
            </span>`;
    } else {
        const number = field.type === 'int' || field.type === 'float';
        const type = SECRET_KEYS.has(field.key) ? 'password' : (number ? 'number' : 'text');
        const list = { video_file: 'videoOptions', schedule_file: 'scheduleOptions' }[field.key];
        const limits = number ? [
            `step="${field.step ?? (field.type === 'int' ? 1 : 'any')}"`,
            field.min != null ? `min="${field.min}"` : '',
            field.max != null ? `max="${field.max}"` : '',
        ].join(' ') : '';
        control = `<input id="${id}" data-key="${key}" type="${type}" value="${esc(safeValue)}" ${limits}
                          ${type === 'password' ? 'autocomplete="new-password"' : ''}
                          ${list ? `list="${list}"` : ''} ${describedBy}>`;
    }

    return `
        <div class="field">
            <label class="field-label" for="${id}">${label}</label>
            ${control}
            ${helpHtml}
        </div>
    `;
}

/* How a value reads in a question to the visitor. Never prints a password. */
function settingInWords(key, value) {
    const text = SETTING_WORDS[key]?.options?.[value] || fmtValue(value);
    return SECRET_KEYS.has(key) ? 'new password' : text;
}

function shouldShowMessage(device) {
    const message = device.message;
    if (!message) return false;
    if (message.error || message.status === 'error' || message.requires_restart) return true;
    const until = pendingSaveUntil.get(device.device_id) || 0;
    return Date.now() < until;
}

function renderMessage(message) {
    if (!message) return '';
    const when = message.updated_at ? ` (${fmtTime(message.updated_at)})` : '';
    if (message.error) {
        return `<div class="msg msg-error">${esc(message.error)}${esc(when)}</div>`;
    }
    if (message.status === 'error') {
        return `<div class="msg msg-error">Device reported an error${esc(when)}.</div>`;
    }
    if (message.requires_restart) {
        return `<div class="msg msg-ok">Saved${esc(when)}. kSync is restarting on this screen.</div>`;
    }
    return `<div class="msg msg-ok">Saved${esc(when)}.</div>`;
}

function readFormValues(form) {
    const updates = {};
    form.querySelectorAll('[data-key]').forEach((input) => {
        if (input.type === 'checkbox') {
            updates[input.dataset.key] = input.checked;
        } else if (input.dataset.name !== undefined) {
            updates[input.dataset.key] = input.value === nameEnding(input.dataset.name)
                ? input.dataset.name
                : NAME_PREFIX + tidyNameEnding(input.value);
        } else if (input.type === 'number') {
            updates[input.dataset.key] = input.value === '' ? '' : Number(input.value);
        } else {
            updates[input.dataset.key] = input.value;
        }
    });
    return updates;
}

async function saveConfig(form) {
    const nameInput = form.querySelector('[data-name]');
    if (nameInput) {
        nameInput.setCustomValidity('');
        if (nameInput.value !== nameEnding(nameInput.dataset.name)) {
            const ending = tidyNameEnding(nameInput.value);
            nameInput.value = ending;
            nameInput.setCustomValidity(nameProblem(ending, form.dataset.device));
        }
    }
    const invalid = form.querySelector('[data-key]:invalid');
    if (invalid) {
        switchTab(invalid.closest('[data-panel]').dataset.panel);
        invalid.reportValidity();
        return;
    }

    const deviceId = form.dataset.device;
    const role = form.dataset.role;
    const device = deviceById(deviceId);
    const entered = readFormValues(form);
    const base = device?.config?.values || {};

    const changed = Object.keys(entered).filter((key) => !SUBTITLE_KEYS.includes(key)).filter((key) => {
        const before = base[key];
        const after = entered[key];
        if (typeof after === 'boolean' || typeof before === 'boolean') {
            return Boolean(before) !== Boolean(after);
        }
        return String(before ?? '') !== String(after ?? '');
    });

    if (!changed.length) {
        toast('No changes to save.', 'info');
        return;
    }

    const updates = Object.fromEntries(changed.map((key) => [key, entered[key]]));
    const fields = device?.config?.fields || [];
    const details = changed.map((key) => {
        const label = SETTING_WORDS[key]?.label || fields.find((field) => field.key === key)?.label || key;
        return SECRET_KEYS.has(key)
            ? `  ${label}: ${settingInWords(key, updates[key])}`
            : `  ${label}: ${settingInWords(key, base[key])} → ${settingInWords(key, updates[key])}`;
    }).join('\n');
    const renamed = changed.includes('device_id');
    const warning = changed.some((key) => CRITICAL_KEYS.has(key))
        ? '\n\nThis can change how the screen joins the show or the network.'
        : '';

    if (!window.confirm(`Save to ${deviceId}?\n\n${details}${warning}`)) return;

    const submit = form.querySelector('button[type="submit"]');
    if (submit) {
        submit.disabled = true;
        submit.textContent = 'Saving…';
    }

    try {
        await postJson('/api/config/save', { device_id: deviceId, role, updates });
        formDirty = false;
        pendingSaveUntil.set(deviceId, Date.now() + 30000);
        if (renamed) {
            renamedHere.set(deviceId, { to: updates.device_id, until: Date.now() + RENAME_MEMORY_MS });
            pendingSaveUntil.set(updates.device_id, Date.now() + 30000);
            if (activeTabs.has(deviceId)) activeTabs.set(updates.device_id, activeTabs.get(deviceId));
        }
        toast('Save requested. The device will apply it now.', 'ok');
        configRequestedAt.delete(deviceId);
        window.setTimeout(() => requestConfig(deviceId, true), 3500);
        window.setTimeout(() => requestConfig(deviceId, true), 8000);
        window.setTimeout(refresh, 500);
    } catch (error) {
        toast(`Save failed: ${error.message}`, 'error');
    } finally {
        if (submit) {
            submit.disabled = false;
            submit.textContent = 'Save changes';
        }
    }
}

async function resetConfig(deviceId) {
    const ok = window.confirm(
        `Reset every setting on ${deviceId} to its defaults?\n\n` +
        'The device will restart. This cannot be undone from the web UI.'
    );
    if (!ok) return;

    try {
        await postJson('/api/config/reset', { device_id: deviceId });
        pendingSaveUntil.set(deviceId, Date.now() + 30000);
        toast('Reset requested. The device will restart.', 'ok');
        configRequestedAt.delete(deviceId);
        window.setTimeout(() => requestConfig(deviceId, true), 3500);
        window.setTimeout(() => requestConfig(deviceId, true), 8000);
    } catch (error) {
        toast(`Reset failed: ${error.message}`, 'error');
    }
}

/* ---------- Rendering: media ---------- */

/* The panel takes room from the grid. The tiles move up, but stay the size they
   are: only the border says which one is chosen. */
function holdTileSize(hold) {
    const tile = hold && view.querySelector('.device-card');
    if (tile) view.style.setProperty('--tile-width', `${tile.getBoundingClientRect().width}px`);
    else if (!hold) view.style.removeProperty('--tile-width');
}

function openMediaPicker(deviceId) {
    const device = deviceById(deviceId);
    if (!device) return;
    if (!mediaPickerDeviceId) holdTileSize(true);
    mediaPickerDeviceId = deviceId;
    mediaPickerKey = '';
    renderMediaSidebar();
    markOpenCard();
    if (!isLocal(device) && device.online) requestMedia(deviceId, true);
}

function closeMediaPicker() {
    holdTileSize(false);
    mediaPickerDeviceId = null;
    mediaPickerKey = '';
    view.querySelector('#mediaSidebar')?.remove();
    view.classList.remove('has-media-sidebar');
    markOpenCard();
}

function markOpenCard() {
    document.querySelectorAll('[data-card-id]').forEach((card) => {
        card.classList.toggle('is-open', card.dataset.cardId === mediaPickerDeviceId);
    });
}

function renderMediaSidebar() {
    const existing = view.querySelector('#mediaSidebar');
    if (route.name !== 'grid' || !mediaPickerDeviceId) {
        existing?.remove();
        view.classList.remove('has-media-sidebar');
        return;
    }

    const device = deviceById(mediaPickerDeviceId);
    if (!device) {
        closeMediaPicker();
        return;
    }

    view.classList.add('has-media-sidebar');
    let sidebar = existing;
    if (!sidebar) {
        // A grid re-render removes the previous sidebar DOM. Refill the new
        // panel even when the selected device's media has not changed.
        mediaPickerKey = '';
        view.insertAdjacentHTML('beforeend', `
            <aside id="mediaSidebar" class="media-sidebar" aria-label="Videos">
                <div class="media-sidebar-head">
                    <div>
                        <h2 class="media-sidebar-title" data-picker-title>Videos</h2>
                        <p class="media-sidebar-current" data-picker-current></p>
                    </div>
                    <button class="btn btn-ghost" type="button" data-action="close-media-picker">Close</button>
                </div>
                <div class="media-sidebar-body" data-picker-media data-videos-of="${esc(device.device_id)}"></div>
                <div class="media-sidebar-upload" data-picker-upload></div>
            </aside>
        `);
        sidebar = view.querySelector('#mediaSidebar');
    }

    const media = isLocal(device) ? state.leader_media : device.media;
    const key = JSON.stringify([device.device_id, device.online, device.video_file, device.displays, media]);
    if (key !== mediaPickerKey) {
        mediaPickerKey = key;
        sidebar.querySelector('[data-picker-title]').textContent = `Videos for ${device.label || device.device_id}`;
        sidebar.querySelector('[data-picker-current]').textContent = device.online
            ? Displays.chosenInWords(device)
            : 'This screen is not answering, so its video cannot be changed.';
        const videos = sidebar.querySelector('[data-picker-media]');
        videos.dataset.videosOf = device.device_id;
        videos.innerHTML = renderMedia(device);
    }
    const upload = sidebar.querySelector('[data-picker-upload]');
    const panel = upload.querySelector('[data-upload-panel]');
    if (!panel || panel.dataset.uploadPanel !== device.device_id) {
        upload.innerHTML = renderUpload(device);
    } else {
        updateUploadUI(device.device_id);
    }
}

function renderMedia(device) {
    const isController = isLocal(device);
    const media = isController ? (state.leader_media || []) : device.media;
    const countLabel = media == null
        ? 'Loading file list…'
        : `${media.length} file${media.length === 1 ? '' : 's'} on ${isController ? 'this controller' : device.device_id}`;

    const toolbar = `
        <div class="media-toolbar adv">
            <span>${esc(countLabel)}</span>
            <button class="btn btn-small" type="button" data-action="media-refresh" data-device="${esc(device.device_id)}">
                Refresh
            </button>
        </div>
    `;

    const picker = Displays.pickerHtml(device);
    if (media == null) {
        return `${picker}${toolbar}<div class="pending">Requesting file list…</div>`;
    }

    if (!media.length) {
        return `${picker}${toolbar}<div class="media-empty">No videos here yet. Add one below.</div>`;
    }

    const chosen = Displays.currentVideo(device);
    const rows = media.map((item) => {
        const current = item.name === chosen;
        const details = [
            item.name,
            fmtSize(item.size),
            item.video_codec || '?',
            item.width && item.height ? `${item.width}×${item.height}` : '',
            item.location === 'usb' ? 'USB stick' : 'disk',
        ].filter(Boolean).join(', ');

        return `
            <div class="video-row ${current ? 'is-current' : ''}">
                <div class="video-thumb"><img src="${esc(thumbnailUrl(device, item.name))}" alt="" loading="lazy" onerror="this.remove()"></div>
                <div class="video-text">
                    <div class="video-title" title="${esc(item.name)}">${esc(videoTitle(item.name))}</div>
                    <div class="video-length">${item.duration ? esc(fmtMinutes(item.duration)) : 'Length unknown'}</div>
                </div>
                ${current ? '<span class="video-now">Chosen</span>' : `
                    <button class="btn" type="button"
                            data-action="load-video"
                            data-device="${esc(device.device_id)}"
                            data-file="${esc(item.name)}"
                            aria-label="Choose ${esc(videoTitle(item.name))}"
                            ${device.online ? '' : 'disabled'}>Choose</button>
                `}
                ${hasLocalCopy(item.name) ? subtitleRowHtml(item.name) : ''}
                <div class="video-details adv">${esc(details)}${current ? `
                    <button class="btn btn-small" type="button" data-action="load-video"
                            data-device="${esc(device.device_id)}" data-file="${esc(item.name)}"
                            ${device.online ? '' : 'disabled'}>Load again</button>` : ''}</div>
            </div>
        `;
    }).join('');

    return `${picker}${toolbar}<div class="media-list">${rows}</div>`;
}

/* In the panel beside the screens and in the Videos tab, wherever it is open. */
function redrawVideos(deviceId) {
    const device = deviceById(deviceId);
    document.querySelectorAll('[data-videos-of]').forEach((el) => {
        if (device && el.dataset.videosOf === deviceId) el.innerHTML = renderMedia(device);
    });
}

function pickDisplay(deviceId, output) {
    Displays.pick(deviceId, output);
    redrawVideos(deviceId);
    view.querySelector('.display-option[aria-pressed="true"]')?.focus();
}

async function chooseForDisplay(device, filename) {
    try {
        if (!await Displays.choose(device, filename)) return;
        toast('The video starts in a few seconds.', 'ok');
        render();
        redrawVideos(device.device_id);
    } catch (error) {
        toast(`The video could not be chosen: ${error.message}`, 'error');
    }
}

async function setDisplayRule(select) {
    const device = deviceById(select.dataset.device);
    try {
        if (await Displays.setRule(device, select.dataset.displayRule, select.value)) {
            toast('The displays start again in a few seconds.', 'ok');
            render();
        }
    } catch (error) {
        toast(`That was not changed: ${error.message}`, 'error');
    }
    redrawVideos(device.device_id);
}

async function loadVideo(deviceId, filename) {
    const device = deviceById(deviceId);
    if (device && Displays.isOffered(device)) {
        await chooseForDisplay(device, filename);
        return;
    }
    const isController = deviceId === LOCAL_DEVICE_ID;
    const prompt = isController
        ? `Use "${filename}" for the cluster and save it as this controller's video?`
        : `Set "${filename}" on ${deviceId} and restart playback?`;
    if (!window.confirm(prompt)) return;

    try {
        await postJson('/api/media/load', { device_id: deviceId, filename });
        toast(isController ? 'Cluster video updated.' : 'Load requested.', 'ok');
        if (mediaPickerDeviceId === deviceId) closeMediaPicker();
        configRequestedAt.delete(deviceId);
        window.setTimeout(() => requestConfig(deviceId, true), 3500);
        window.setTimeout(refresh, 800);
    } catch (error) {
        toast(`Load failed: ${error.message}`, 'error');
    }
}

/* ---------- Subtitles ---------- */

const transcribeRefused = new Map();    // video name -> why the last try was refused

async function switchAllSubtitles() {
    const on = !Subtitles.allOn(screens());
    try {
        await Subtitles.setAll(screens(), on);
        renderDock();
        render();
        window.setTimeout(() => screens().forEach((device) => requestConfig(device.device_id, true)), 1500);
    } catch (error) {
        toast(`The subtitles were not changed: ${error.message}`, 'error');
    }
}

async function switchScreenSubtitles(deviceId) {
    const device = deviceById(deviceId);
    if (!device) return;
    try {
        await Subtitles.save(device, { subtitles_on: !Subtitles.isOn(device) });
        render();
        window.setTimeout(() => requestConfig(deviceId, true), 1500);
    } catch (error) {
        toast(`The subtitles were not changed: ${error.message}`, 'error');
    }
}

/* One choice for each display, in the settings of the screen. */
function renderSubtitleChoices(device) {
    if (!Subtitles.supported(device)) return '';
    const files = state.subtitle_files || [];
    const rows = Subtitles.rows(device);
    const id = esc(device.device_id);
    const choices = rows.map((row, index) => {
        const current = Subtitles.fileOf(device, row);
        const known = files.some((file) => file.name === current);
        const options = Subtitles.groups(files).map((group) => `
            <optgroup label="${esc(group.video ? videoTitle(group.video) : 'Other subtitles')}">
                ${group.files.map((file) => `<option value="${esc(file.name)}" ${file.name === current ? 'selected' : ''}>${esc(file.language)}</option>`).join('')}
            </optgroup>`).join('');
        return `
            <div class="field">
                <label class="field-label" for="subtitle-${index}">${esc(row.name || 'Language')}</label>
                <select id="subtitle-${index}" data-subtitle-choice data-device="${id}" data-output="${esc(row.output)}"
                        data-main="${row.main}" ${device.online ? '' : 'disabled'}>
                    <option value="">None</option>
                    ${current && !known ? `<option value="${esc(current)}" selected>${esc(current)}</option>` : ''}
                    ${options}
                </select>
                <p class="field-help adv" data-subtitle-name>${current ? esc(current) : 'No file'}</p>
            </div>`;
    }).join('');
    const note = files.length ? '' : '<p class="field-help">This computer has no subtitle files yet. Add one in the Videos tab.</p>';
    return `<div data-subtitles class="subtitle-choices">${choices}${note}</div>`;
}

async function chooseSubtitles(select) {
    const device = deviceById(select.dataset.device);
    if (!device) return;
    const row = Subtitles.rows(device).find((item) => item.output === select.dataset.output);
    if (!row) return;
    const name = select.closest('.field')?.querySelector('[data-subtitle-name]');
    if (name) name.textContent = select.value || 'No file';
    try {
        // Chosen means shown: with no file, nothing could be shown.
        await Subtitles.save(device, Subtitles.updatesFor(device, row, select.value));
        if (select.value && !Subtitles.isOn(device)) await Subtitles.save(device, { subtitles_on: true });
        window.setTimeout(() => requestConfig(device.device_id, true), 1500);
    } catch (error) {
        toast(`The subtitles were not changed: ${error.message}`, 'error');
    }
}

/* The subtitles of a video of this computer, and the button that makes them.
   Polls only touch the words, like the copy offers. */
function subtitleRow(video) {
    const files = state?.subtitle_files || [];
    const jobs = state?.transcribe_jobs || {};
    const job = jobs[video];
    const busy = Object.values(jobs).some((item) => item.status === 'running');
    const known = Subtitles.languagesOf(files, video);
    const words = known ? `Subtitles: ${known}` : 'No subtitles';
    if (job?.status === 'running') {
        const text = `Transcribing: ${Math.floor((job.progress || 0) * 100)}%`;
        return { sig: text, html: `<span role="status">${esc(text)}</span>` };
    }
    const why = transcribeRefused.get(video) || (job?.status === 'error' ? job.error : '');
    const label = Subtitles.hasSpoken(files, video) ? 'Transcribe again' : 'Transcribe';
    return {
        sig: [words, label, why, busy].join('|'),
        html: `<span>${esc(words)}</span>
            ${why ? `<span role="alert">${esc(why)}</span>` : ''}
            <button class="btn btn-small" type="button" data-transcribe data-file="${esc(video)}" ${busy ? 'disabled' : ''}>${label}</button>`,
    };
}

function subtitleRowHtml(video) {
    const row = subtitleRow(video);
    return `<div class="video-subtitles adv" data-subtitles-of="${esc(video)}" data-sig="${esc(row.sig)}">${row.html}</div>`;
}

function refreshSubtitleRows(root) {
    root.querySelectorAll('[data-subtitles-of]').forEach((el) => {
        const row = subtitleRow(el.dataset.subtitlesOf);
        if (el.dataset.sig === row.sig) return;
        el.dataset.sig = row.sig;
        el.innerHTML = row.html;
    });
}

async function startTranscribing(button) {
    const video = button.dataset.file;
    button.disabled = true;
    transcribeRefused.delete(video);
    try {
        await postJson('/api/subtitles/transcribe', { filename: video });
        state.transcribe_jobs = { ...state.transcribe_jobs, [video]: { status: 'running', progress: 0, error: '' } };
    } catch (error) {
        transcribeRefused.set(video, error.message);
    }
    refreshSubtitleRows(document);
}

/* ---------- Rendering: logs ---------- */

function renderLogs(device) {
    const cached = logsCache.get(device.device_id);
    const content = cached?.content || '';
    return `
        <div class="logs-toolbar">
            <span data-logs-meta>${cached ? `Fetched ${esc(fmtTime(cached.at / 1000))}` : 'Not loaded yet'}</span>
            <span class="toolbar-actions">
                <button class="btn btn-small" type="button" data-action="logs-copy" data-device="${esc(device.device_id)}">Copy</button>
                <button class="btn btn-small" type="button" data-action="logs-refresh" data-device="${esc(device.device_id)}">Refresh</button>
            </span>
        </div>
        <pre class="logs" id="logsBody">${content
            ? esc(content)
            : '<span class="logs-empty">Press Refresh to load logs for this device.</span>'}</pre>
    `;
}

async function loadLogs(deviceId, force = false) {
    const cached = logsCache.get(deviceId);
    if (!force && cached && Date.now() - cached.at < LOGS_CACHE_MS) {
        return;
    }
    if (logsInFlight.has(deviceId)) return;
    logsInFlight.add(deviceId);

    const body = document.getElementById('logsBody');
    if (body && route.id === deviceId) body.textContent = 'Loading logs…';

    try {
        const response = await fetch(`/api/logs?device_id=${encodeURIComponent(deviceId)}`, { cache: 'no-store' });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.message || `HTTP ${response.status}`);
        logsCache.set(deviceId, { content: data.logs || 'No log output.', at: Date.now() });
    } catch (error) {
        logsCache.set(deviceId, { content: `Error loading logs: ${error.message}`, at: Date.now() });
    } finally {
        logsInFlight.delete(deviceId);
    }

    if (route.id === deviceId && activeTabs.get(deviceId) === 'logs') {
        const currentBody = document.getElementById('logsBody');
        const entry = logsCache.get(deviceId);
        if (currentBody && entry) {
            currentBody.textContent = entry.content;
            currentBody.scrollTop = currentBody.scrollHeight;
        }
        const meta = document.querySelector('[data-logs-meta]');
        if (meta) meta.textContent = `Fetched ${fmtTime(Date.now() / 1000)}`;
    }
}

async function copyLogs() {
    const body = document.getElementById('logsBody');
    if (!body) return;
    const text = body.textContent || '';

    try {
        if (!navigator.clipboard?.writeText) throw new Error('Clipboard API unavailable');
        await navigator.clipboard.writeText(text);
        toast('Logs copied.', 'ok');
    } catch (error) {
        const area = document.createElement('textarea');
        area.value = text;
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        let copied = false;
        try {
            copied = document.execCommand('copy');
        } catch (_) {
            copied = false;
        }
        area.remove();
        toast(
            copied ? 'Logs copied.' : 'That did not copy. Select the text and copy it yourself.',
            copied ? 'ok' : 'error'
        );
    }
}

/* ---------- Tabs ---------- */

function activeTab(deviceId) {
    return activeTabs.get(deviceId) || 'config';
}

function applyTab(deviceId) {
    const tab = activeTab(deviceId);
    document.querySelectorAll('[data-tab]').forEach((button) => {
        const active = button.dataset.tab === tab;
        button.classList.toggle('active', active);
        button.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('[data-panel]').forEach((panel) => {
        panel.hidden = panel.dataset.panel !== tab;
    });
    const form = document.querySelector('.config-form');
    if (form) form.hidden = !(tab in SETTINGS_TABS);
}

function switchTab(tab) {
    if (route.name !== 'device') return;
    activeTabs.set(route.id, tab);
    applyTab(route.id);
    if (tab === 'logs') loadLogs(route.id);
}

/* ---------- Actions ---------- */

async function scanNetwork() {
    try {
        await postJson('/api/discover', {});
        toast('Looking for screens on this network.', 'info');
    } catch (error) {
        toast(`Scan failed: ${error.message}`, 'error');
    }
}

document.addEventListener('click', (event) => {
    const transcribe = event.target.closest('[data-transcribe]');
    if (transcribe) {
        event.stopPropagation();
        startTranscribing(transcribe);
        return;
    }
    const copy = event.target.closest('[data-copy-start]');
    if (copy) {
        event.stopPropagation();
        startCopy(copy);
        return;
    }
    const tab = event.target.closest('[data-tab]');
    if (tab) {
        switchTab(tab.dataset.tab);
        return;
    }

    const actionEl = event.target.closest('[data-action]');
    if (!actionEl) return;
    const action = actionEl.dataset.action;
    const deviceId = actionEl.dataset.device || route.id;

    switch (action) {
        case 'select-media':
            openMediaPicker(deviceId);
            break;
        case 'close-media-picker':
            closeMediaPicker();
            break;
        case 'scan':
            scanNetwork();
            break;
        case 'subtitles-all':
            switchAllSubtitles();
            break;
        case 'subtitles-screen':
            switchScreenSubtitles(deviceId);
            break;
        case 'play-all':
            sendTransport(true);
            break;
        case 'stop-all':
            sendTransport(false);
            break;
        case 'reload':
            window.location.reload();
            break;
        case 'config-refresh':
            requestConfig(deviceId);
            toast('Config refresh requested.', 'info');
            break;
        case 'media-refresh':
            requestMedia(deviceId);
            toast('Media refresh requested.', 'info');
            break;
        case 'config-defaults':
            resetConfig(deviceId);
            break;
        case 'pick-display':
            pickDisplay(deviceId, actionEl.dataset.output);
            break;
        case 'load-video':
            loadVideo(deviceId, actionEl.dataset.file);
            break;
        case 'upload-load':
            loadVideo(deviceId, actionEl.dataset.file);
            break;
        case 'upload-reset':
            resetUpload(deviceId);
            break;
        case 'logs-refresh':
            loadLogs(deviceId, true);
            break;
        case 'logs-copy':
            copyLogs();
            break;
        default:
            break;
    }
});

document.addEventListener('submit', (event) => {
    const form = event.target.closest('.config-form');
    if (!form) return;
    event.preventDefault();
    saveConfig(form);
});

['input', 'change'].forEach((eventName) => {
    document.addEventListener(eventName, (event) => {
        if (event.target.closest && event.target.closest('.config-form') && !event.target.closest('[data-subtitles]')) {
            formDirty = true;
        }
    });
});

document.addEventListener('input', (event) => {
    if (event.target.matches?.('[data-name]')) event.target.setCustomValidity('');
});

document.addEventListener('change', (event) => {
    if (event.target.matches?.('[data-display-rule]')) setDisplayRule(event.target);
    if (event.target.matches?.('[data-subtitle-choice]')) chooseSubtitles(event.target);
    const input = event.target.closest?.('[data-upload-input]');
    if (!input) return;
    const deviceId = input.dataset.device;
    const file = input.files?.[0];
    input.value = '';
    if (file) startUpload(deviceId, file);
});

['dragenter', 'dragover'].forEach((eventName) => {
    document.addEventListener(eventName, (event) => {
        const zone = event.target.closest?.('[data-upload-zone]');
        if (!zone) return;
        event.preventDefault();
        if (!zone.classList.contains('is-disabled')) {
            zone.classList.add('is-dragging');
        }
    });
});

document.addEventListener('dragleave', (event) => {
    const zone = event.target.closest?.('[data-upload-zone]');
    if (!zone) return;
    if (!zone.contains(event.relatedTarget)) {
        zone.classList.remove('is-dragging');
    }
});

document.addEventListener('drop', (event) => {
    const zone = event.target.closest?.('[data-upload-zone]');
    if (!zone) return;
    event.preventDefault();
    zone.classList.remove('is-dragging');
    if (zone.classList.contains('is-disabled')) return;
    const file = event.dataTransfer?.files?.[0];
    if (file) startUpload(zone.dataset.uploadZone, file);
});

// Do not leave an Advanced tab open once its button is gone.
window.addEventListener('ksync:mode', () => {
    const simple = document.documentElement.dataset.mode === 'simple';
    if (simple && route.name === 'device' && ADVANCED_TABS.has(activeTab(route.id))) switchTab('config');
});

window.addEventListener('hashchange', () => {
    closeMediaPicker();
    const next = readRoute();
    const deviceChanged = next.name !== route.name || next.id !== route.id;
    route = next;
    if (deviceChanged) {
        formDirty = false;
        detailKey = '';
        gridKey = '';
        window.scrollTo(0, 0);
    }
    render();
});

window.addEventListener('beforeunload', (event) => {
    if (!formDirty && !Timeline.isDirty()) return;
    event.preventDefault();
    event.returnValue = '';
});

/* Whatever moves with the video. Browsers pause this while the page is hidden. */
function animate() {
    if (state) {
        if (route.name === 'grid') paintDock();
        else if (route.name === 'schedule') Timeline.tick();
        Live.tick(route.name === 'grid');
    }
    window.requestAnimationFrame(animate);
}

refresh();
window.setInterval(refresh, REFRESH_MS);
animate();
