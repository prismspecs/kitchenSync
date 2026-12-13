'use strict';

const LOCAL_DEVICE_ID = 'remote-leader';
const REFRESH_MS = 1500;
const CONFIG_REQUEST_COOLDOWN_MS = 12000;
const MEDIA_REQUEST_COOLDOWN_MS = 20000;
const LOGS_CACHE_MS = 8000;

const CRITICAL_KEYS = new Set([
    'role',
    'device_id',
    'video_file',
    'sync_mode',
    'remote_sync_mode',
    'sync_peer_ip',
    'cluster_name',
    'wifi_ssid',
    'wifi_password',
    'hotspot_password',
]);

const ADVANCED_KEYS = new Set([
    'tick_interval',
    'latency_factor',
    'max_drift',
    'min_drift',
    'kp',
    'max_samples',
    'min_rate',
    'max_rate',
    'enable_caching',
    'enable_latency_compensation',
    'enable_deviation_log',
    'video_offset',
    'midi_port',
    'video_width',
    'video_height',
    'position_poll_interval',
    'remote_sync_mode',
    'netclock_max_drift',
    'netclock_port',
    'sync_port',
]);

const view = document.getElementById('view');
const toastEl = document.getElementById('toast');

let state = null;
let route = readRoute();
let gridKey = '';
let detailKey = '';
let formDirty = false;
let toastTimer = null;
let lastFetchAt = 0;
let lastScanAt = 0;
let mediaPickerDeviceId = null;
let mediaPickerKey = '';

const activeTabs = new Map();
const configRequestedAt = new Map();
const mediaRequestedAt = new Map();
const logsCache = new Map();
const logsInFlight = new Set();
const pendingSaveUntil = new Map();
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

function deviceById(deviceId) {
    return state?.devices?.find((device) => device.device_id === deviceId) || null;
}

function roleKey(role) {
    const value = String(role || '').toLowerCase();
    return ['leader', 'collaborator', 'bystander'].includes(value) ? value : 'bystander';
}

function statusKey(device) {
    if (!device.online) return 'offline';
    const value = String(device.status || '').toLowerCase();
    const normalized = value === 'leader' ? 'leading' : value;
    return ['ready', 'leading', 'syncing'].includes(normalized) ? normalized : 'unknown';
}

function statusLabel(device) {
    if (!device.online) return 'offline';
    return String(device.status || 'unknown');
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

function thumbnailUrl(device) {
    const filename = device?.video_file;
    if (!filename) return '';
    const entry = mediaEntry(device, filename);
    const version = entry?.mtime || entry?.size || '';
    const suffix = version ? `&v=${encodeURIComponent(version)}` : '';
    return `/api/thumbnail?filename=${encodeURIComponent(filename)}${suffix}`;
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
    const number = Number(value);
    return `${number > 0 ? '+' : ''}${number.toFixed(3)} s`;
}

function fmtRate(value) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return `${Number(value).toFixed(4)}×`;
}

function fmtSize(bytes) {
    if (!Number.isFinite(Number(bytes)) || Number(bytes) <= 0) return '—';
    return `${(Number(bytes) / (1024 * 1024)).toFixed(1)} MB`;
}

function fmtClock(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const minutes = Math.floor(total / 60);
    const secs = total % 60;
    return `${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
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
    toastEl.className = `toast toast-${kind} show`;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
        toastEl.classList.remove('show');
    }, 4200);
}

function isEditingConfig() {
    const active = document.activeElement;
    if (!active || !active.closest) return false;
    if (!['INPUT', 'SELECT', 'TEXTAREA'].includes(active.tagName)) return false;
    return Boolean(active.closest('.config-form'));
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
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        state = await response.json();
        lastFetchAt = Date.now();
        setConnection(true);
        autoRequestSnapshots();
        restoreActiveUploadsFromState();
        syncUploadFromState();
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

function setConnection(ok) {
    const el = document.getElementById('connection');
    const text = document.getElementById('connectionText');
    if (!el || !text) return;
    el.className = `connection ${ok ? 'connection-live' : 'connection-down'}`;
    text.textContent = ok ? 'Live' : 'Offline';
}

/* ---------- Rendering: shell ---------- */

function render() {
    if (!state) return;
    route = readRoute();
    renderTopbar();
    populateDatalists();

    if (route.name === 'device') {
        renderDetail();
    } else {
        renderGrid();
    }
    renderMediaSidebar();
}

function renderTopbar() {
    const nodes = (state.devices || []).filter((device) => !isLocal(device));
    const online = nodes.filter((device) => device.online).length;
    const pill = document.getElementById('clusterPill');
    const text = document.getElementById('clusterText');
    const meta = document.getElementById('clusterMeta');

    if (pill && text) {
        const dot = pill.querySelector('.dot');
        if (dot) {
            dot.className = `dot ${state.is_playing ? (state.is_master ? 'dot-syncing' : 'dot-leading') : 'dot-ready'}`;
        }
        text.textContent = `${state.status || 'Unknown'} · ${online}/${nodes.length} online`;
    }

    if (meta) {
        const video = state.current_video ? videoLabel(state.current_video) : 'No video loaded';
        const latency = state.latency?.avg_rtt_ms != null ? ` · RTT ${state.latency.avg_rtt_ms} ms` : '';
        meta.textContent = `${video} · ${fmtClock(state.video_pos)}${latency}`;
    }

    const footer = document.getElementById('footerMeta');
    if (footer) {
        footer.textContent = lastFetchAt
            ? `State updated ${fmtTime(lastFetchAt / 1000)} · polling every ${REFRESH_MS / 1000}s`
            : 'Waiting for state…';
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

    const onlineCount = nodes.filter((device) => device.online).length;
    const summary = nodes.length
        ? `${onlineCount} of ${nodes.length} online · controller broadcast every 10s`
        : 'Looking for kSync nodes on the local network.';

    const key = JSON.stringify(nodes.map((device) => [
        device.device_id,
        device.label,
        device.online,
        device.role,
        device.ip,
        device.pi_model,
        device.video_file,
        mediaEntry(device, device.video_file)?.mtime || '',
        device.video_driver,
        device.is_optimized,
    ]));

    if (key !== gridKey || !view.querySelector('[data-view="grid"]')) {
        gridKey = key;
        const controller = (state.devices || []).find(isLocal);
        view.innerHTML = `
            <section class="page" data-view="grid">
                <div class="page-head">
                    <div>
                        <p class="eyebrow">Network</p>
                        <h1 class="page-title">Devices</h1>
                        <p class="page-sub" id="deviceSummary">${esc(summary)}</p>
                    </div>
                    <div class="page-actions">
                        <span class="scan-note" id="scanNote">${lastScanAt ? `Scan requested ${fmtTime(lastScanAt / 1000)}` : 'Auto-scanning'}</span>
                    </div>
                </div>
                ${nodes.length
                    ? `<div class="device-grid" id="deviceGrid">${nodes.map((device) => deviceCardHtml(device)).join('')}</div>`
                    : emptyGridHtml()}
                ${controller ? `
                    <p class="section-label">This controller</p>
                    <div class="device-grid">${deviceCardHtml(controller, true)}</div>
                ` : ''}
            </section>
        `;
    } else {
        const summaryEl = document.getElementById('deviceSummary');
        if (summaryEl) summaryEl.textContent = summary;
        const scanEl = document.getElementById('scanNote');
        if (scanEl) scanEl.textContent = lastScanAt ? `Scan requested ${fmtTime(lastScanAt / 1000)}` : 'Auto-scanning';
    }

    document.querySelectorAll('[data-card-id]').forEach((card) => {
        const device = deviceById(card.dataset.cardId);
        if (device) updateCardLive(card, device);
    });
}

function emptyGridHtml() {
    return `
        <div class="empty">
            <div class="empty-title">No kSync devices yet</div>
            <p class="empty-text">
                This is normal for the first few seconds. Make sure this computer is on the
                same network as the devices (wired, or WiFi without client isolation).
                The controller broadcasts a discovery packet every 10 seconds.
            </p>
            <button class="btn" type="button" data-action="scan">Scan now</button>
        </div>
    `;
}

function deviceCardHtml(device, isController = false) {
    const role = roleKey(device.role);
    const facts = [
        ['IP', esc(device.ip || 'unknown'), 'ip'],
        ['Model', esc(device.pi_model || '—'), 'model'],
        ['Latency', esc(fmtLatency(device.latency_ms)), 'latency'],
    ];

    if (isController) {
        facts.push(['Scope', 'This app', 'scope']);
    } else if (device.online && role === 'collaborator') {
        facts.push(['Deviation', esc(fmtDeviation(device.sync_deviation)), 'deviation']);
    } else if (!device.online && device.last_seen) {
        facts.push(['Last seen', esc(fmtTime(device.last_seen)), 'lastseen']);
    } else {
        facts.push(['Sync mode', esc(device.config?.values?.sync_mode || '—'), 'mode']);
    }

    return `
        <article class="device-card ${device.online ? '' : 'is-offline'} ${isController ? 'is-controller' : ''}"
                 data-card-id="${esc(device.device_id)}">
            <button class="card-select" type="button" data-action="select-media"
                    data-device="${esc(device.device_id)}"
                    aria-label="Choose media for ${esc(device.label || device.device_id)}"></button>
            ${renderThumbnail(device)}
            <div class="device-card-top">
                <span class="role-badge role-${role}">${isController ? 'controller' : role}</span>
                <span class="state"><span class="dot dot-${statusKey(device)}"></span>${esc(statusLabel(device))}</span>
            </div>
            <div>
                <div class="device-name">${esc(device.label || device.device_id)}</div>
                <div class="device-key">${esc(device.device_id)}</div>
            </div>
            <div class="card-facts">
                ${facts.map(([label, value, live]) => `
                    <div class="fact">
                        <span class="fact-label">${label}</span>
                        <span class="fact-value" data-fact="${live}">${value}</span>
                    </div>
                `).join('')}
            </div>
            <div class="card-media">
                <span class="driver-badge ${device.video_driver === 'mock' ? 'is-warn' : ''}">
                    ${esc(device.video_driver || 'no driver')}
                </span>
                <span class="video-name" title="${esc(device.video_file || '')}">${esc(videoLabel(device.video_file))}</span>
            </div>
            <div class="card-foot">
                <span>${device.video_file
                    ? (device.is_optimized ? '<span class="optimized-badge">HEVC</span>' : 'Non-HEVC')
                    : 'Idle'}</span>
                <span class="card-hint">Choose media</span>
                <a class="card-settings" href="${hrefFor(device.device_id)}"
                   aria-label="Settings for ${esc(device.label || device.device_id)}">Settings →</a>
            </div>
        </article>
    `;
}

function renderThumbnail(device) {
    const url = thumbnailUrl(device);
    const empty = url ? '' : 'is-empty';
    return `
        <div class="card-thumb ${empty}">
            ${url ? `<img src="${esc(url)}" alt="" loading="lazy"
                 onerror="this.parentElement.classList.add('is-empty'); this.remove();">` : ''}
            <span class="thumb-fallback">${device.video_file ? 'Preview unavailable' : 'No media'}</span>
        </div>
    `;
}

function updateCardLive(card, device) {
    card.classList.toggle('is-offline', !device.online);

    const stateEl = card.querySelector('.state');
    if (stateEl) {
        stateEl.innerHTML = `<span class="dot dot-${statusKey(device)}"></span>${esc(statusLabel(device))}`;
    }

    const latency = card.querySelector('[data-fact="latency"]');
    if (latency) latency.textContent = fmtLatency(device.latency_ms);

    const deviation = card.querySelector('[data-fact="deviation"]');
    if (deviation) deviation.textContent = fmtDeviation(device.sync_deviation);

    const lastSeen = card.querySelector('[data-fact="lastseen"]');
    if (lastSeen) lastSeen.textContent = fmtTime(device.last_seen || 0);

    const mode = card.querySelector('[data-fact="mode"]');
    if (mode) mode.textContent = device.config?.values?.sync_mode || '—';
}

/* ---------- Rendering: detail ---------- */

function renderDetail() {
    const device = deviceById(route.id);

    if (!device) {
        document.title = 'Device not found · kSync';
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

    document.title = `${device.label || device.device_id} · kSync`;
    const tab = activeTabs.get(device.device_id) || 'config';
    const mediaSignature = (isLocal(device) ? (state.leader_media || []) : (device.media || []))
        .map((item) => `${item.name}:${item.size}`)
        .join(',');
    const key = [
        device.device_id,
        device.config?.updated_at || 0,
        mediaSignature,
        device.online ? 1 : 0,
        device.video_file || '',
        device.video_driver || '',
        device.label || '',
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
            <a class="back" href="#/">← All devices</a>
            <div class="detail-head">
                <div>
                    <div class="device-card-top" style="justify-content: flex-start; gap: 10px;">
                        <span class="role-badge role-${role}">${isLocal(device) ? 'controller' : role}</span>
                        <span class="state" data-live="header-state">
                            <span class="dot dot-${statusKey(device)}"></span>${esc(statusLabel(device))}
                        </span>
                    </div>
                    <h1 class="detail-title">${esc(device.label || device.device_id)}</h1>
                    <p class="detail-sub">
                        ${esc(device.device_id)} · ${esc(device.ip || 'unknown')}
                        ${device.pi_model ? ` · ${esc(device.pi_model)}` : ''}
                    </p>
                </div>
                <div class="detail-actions">
                    <a class="btn btn-ghost" href="/classic">Classic controls</a>
                    <button class="btn" type="button" data-action="config-refresh" data-device="${esc(device.device_id)}">Refresh config</button>
                    <button class="btn" type="button" data-action="media-refresh" data-device="${esc(device.device_id)}">Refresh media</button>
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
            ${renderUpload(device)}

            <nav class="tabs" role="tablist" aria-label="Device sections">
                ${tabButton('config', 'Configuration', tab)}
                ${tabButton('media', 'Media', tab)}
                ${tabButton('logs', 'Logs', tab)}
            </nav>

            <section class="panel" data-panel="config" ${tab === 'config' ? '' : 'hidden'} role="tabpanel">
                ${renderConfig(device)}
            </section>
            <section class="panel" data-panel="media" ${tab === 'media' ? '' : 'hidden'} role="tabpanel">
                ${renderMedia(device)}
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
        <button class="tab ${active ? 'active' : ''}" type="button" role="tab"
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
        <div class="stat-grid">
            ${tiles.map(([label, value]) => `
                <div class="stat-tile">
                    <span class="stat-label">${label}</span>
                    <span class="stat-value">${value}</span>
                </div>
            `).join('')}
        </div>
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
        ? 'Add a video to this controller’s media folder. It can then be used for the cluster.'
        : `Upload a video to ${device.label || device.device_id}. The controller converts it to ${targetCodecLabel(device)} and transfers it.`;

    return `
        <section class="upload-panel" data-upload-panel="${esc(device.device_id)}">
            <div class="upload-head">
                <div>
                    <p class="eyebrow">Add media</p>
                    <h2 class="upload-title">Upload a video</h2>
                    <p class="upload-sub">${esc(subtitle)}</p>
                </div>
                <span class="upload-codec">
                    ${isController ? 'Controller source' : `${esc(targetCodecLabel(device))} target`}
                </span>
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
                       accept="video/*,.mkv,.mov,.mp4,.m4v,.hevc"
                       ${disabled ? 'disabled' : ''}>
                <span class="upload-icon" aria-hidden="true">↑</span>
                <span class="upload-zone-text">
                    <strong>${disabled ? 'Device is offline' : 'Drop a video here'}</strong>
                    <span>${disabled
                        ? 'Uploads become available when it reconnects.'
                        : 'or click to choose a file'}</span>
                </span>
                <span class="upload-hint">${isLocal(device)
                    ? 'Stored on this controller'
                    : `Converted to ${esc(targetCodecLabel(device))} and sent to the device`}</span>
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
            <div class="upload-result is-ok">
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
        <div class="upload-result is-error">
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

function renderConfig(device) {
    const config = device.config;

    if (!config) {
        return `
            <div class="pending">
                Requesting configuration from <strong>${esc(device.device_id)}</strong>…
                ${device.online ? '' : ' The device is offline, so this may time out.'}
                <br>
                <button class="btn" type="button" data-action="config-refresh" data-device="${esc(device.device_id)}">
                    Request again
                </button>
            </div>
        `;
    }

    const values = config.values || {};
    const fields = config.fields || [];
    const standard = [];
    const advanced = [];

    fields.forEach((field) => {
        const html = renderField(field, values[field.key]);
        if (ADVANCED_KEYS.has(field.key)) advanced.push(html);
        else standard.push(html);
    });

    return `
        <div class="config-note">
            <span>
                Saving restarts collaborator nodes.
                <strong>Role, ID, video, sync mode and network changes</strong>
                restart or disconnect the device.
            </span>
            <code>${esc(config.config_path || '')}</code>
        </div>
        <form class="config-form" data-device="${esc(device.device_id)}" data-role="${esc(config.role || device.role)}" autocomplete="off">
            <div class="form-grid">${standard.join('')}</div>
            ${advanced.length ? `
                <details class="advanced">
                    <summary>Advanced settings (${advanced.length})</summary>
                    <div class="form-grid">${advanced.join('')}</div>
                </details>
            ` : ''}
            <div class="form-actions">
                <button class="btn btn-primary" type="submit">Save changes</button>
                <button class="btn btn-danger" type="button" data-action="config-defaults" data-device="${esc(device.device_id)}">
                    Reset to defaults
                </button>
                <span class="spacer"></span>
                <span class="form-note" style="margin: 0;">${device.online ? 'Device online' : 'Device offline'}</span>
            </div>
            ${renderMessage(shouldShowMessage(device) ? device.message : null)}
            <p class="form-note">
                Changes are written to the device's <code>ksync.ini</code>.
                Fleet update and cluster transport remain in the
                <a href="/classic" style="text-decoration: underline;">classic UI</a> for now.
            </p>
        </form>
    `;
}

function renderField(field, value) {
    const fieldId = `field-${field.key}`;
    const hint = field.tooltip
        ? `<span class="hint" tabindex="0" aria-label="${esc(field.label)} help">?<span class="hint-bubble">${esc(field.tooltip)}</span></span>`
        : '';
    const safeValue = value ?? '';

    if (field.type === 'bool') {
        return `
            <div class="field bool-field">
                <label class="field-label" for="${esc(fieldId)}">
                    <input id="${esc(fieldId)}" data-key="${esc(field.key)}" type="checkbox" ${safeValue ? 'checked' : ''}>
                    <span>${esc(field.label)}${hint}</span>
                </label>
            </div>
        `;
    }

    if (field.type === 'choice') {
        const options = (field.options || []).map((option) => `
            <option value="${esc(option)}" ${option === safeValue ? 'selected' : ''}>${esc(option)}</option>
        `).join('');
        return `
            <div class="field">
                <label class="field-label" for="${esc(fieldId)}">${esc(field.label)}${hint}</label>
                <select id="${esc(fieldId)}" data-key="${esc(field.key)}">${options}</select>
            </div>
        `;
    }

    const type = field.type === 'int' || field.type === 'float' ? 'number' : 'text';
    const step = field.step != null
        ? `step="${field.step}"`
        : (field.type === 'int' ? 'step="1"' : (field.type === 'float' ? 'step="any"' : ''));
    const min = field.min != null ? `min="${field.min}"` : '';
    const max = field.max != null ? `max="${field.max}"` : '';
    let list = '';
    if (field.key === 'video_file') list = 'list="videoOptions"';
    else if (field.key === 'schedule_file') list = 'list="scheduleOptions"';

    return `
        <div class="field">
            <label class="field-label" for="${esc(fieldId)}">${esc(field.label)}${hint}</label>
            <input id="${esc(fieldId)}" data-key="${esc(field.key)}" type="${type}"
                   value="${esc(safeValue)}" ${step} ${min} ${max} ${list}>
        </div>
    `;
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
    const when = message.updated_at ? ` · ${fmtTime(message.updated_at)}` : '';
    if (message.error) {
        return `<div class="msg msg-error">${esc(message.error)}${esc(when)}</div>`;
    }
    if (message.status === 'error') {
        return `<div class="msg msg-error">Device reported an error${esc(when)}.</div>`;
    }
    if (message.requires_restart) {
        return `<div class="msg msg-ok">Saved. Restart required${esc(when)}.</div>`;
    }
    return `<div class="msg msg-ok">Saved${esc(when)}.</div>`;
}

function readFormValues(form) {
    const updates = {};
    form.querySelectorAll('[data-key]').forEach((input) => {
        if (input.type === 'checkbox') {
            updates[input.dataset.key] = input.checked;
        } else if (input.type === 'number') {
            updates[input.dataset.key] = input.value === '' ? '' : Number(input.value);
        } else {
            updates[input.dataset.key] = input.value;
        }
    });
    return updates;
}

async function saveConfig(form) {
    const deviceId = form.dataset.device;
    const role = form.dataset.role;
    const device = deviceById(deviceId);
    const updates = readFormValues(form);
    const base = device?.config?.values || {};

    const changed = Object.keys(updates).filter((key) => {
        const before = base[key];
        const after = updates[key];
        if (typeof after === 'boolean' || typeof before === 'boolean') {
            return Boolean(before) !== Boolean(after);
        }
        return String(before ?? '') !== String(after ?? '');
    });

    if (!changed.length) {
        toast('No changes to save.', 'info');
        return;
    }

    const critical = changed.filter((key) => CRITICAL_KEYS.has(key));
    let prompt = `Save ${changed.length} change${changed.length === 1 ? '' : 's'} to ${deviceId}?`;
    if (critical.length) {
        const details = critical
            .map((key) => `  • ${key}: ${fmtValue(base[key])} → ${fmtValue(updates[key])}`)
            .join('\n');
        prompt = `This will restart or reconfigure ${deviceId}:\n\n${details}\n\n${prompt}`;
    }

    if (!window.confirm(prompt)) return;

    const submit = form.querySelector('button[type="submit"]');
    if (submit) {
        submit.disabled = true;
        submit.textContent = 'Saving…';
    }

    try {
        await postJson('/api/config/save', { device_id: deviceId, role, updates });
        formDirty = false;
        pendingSaveUntil.set(deviceId, Date.now() + 30000);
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

function openMediaPicker(deviceId) {
    const device = deviceById(deviceId);
    if (!device) return;
    mediaPickerDeviceId = deviceId;
    mediaPickerKey = '';
    renderMediaSidebar();
    if (!isLocal(device) && device.online) requestMedia(deviceId, true);
}

function closeMediaPicker() {
    mediaPickerDeviceId = null;
    mediaPickerKey = '';
    view.querySelector('#mediaSidebar')?.remove();
    view.classList.remove('has-media-sidebar');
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
            <aside id="mediaSidebar" class="media-sidebar" aria-label="Device media">
                <div class="media-sidebar-head">
                    <div>
                        <p class="eyebrow">Device media</p>
                        <h2 class="media-sidebar-title" data-picker-title>Media</h2>
                        <p class="media-sidebar-current" data-picker-current></p>
                    </div>
                    <button class="btn btn-ghost" type="button" data-action="close-media-picker">Close</button>
                </div>
                <div class="media-sidebar-body" data-picker-media></div>
                <div class="media-sidebar-upload" data-picker-upload></div>
            </aside>
        `);
        sidebar = view.querySelector('#mediaSidebar');
    }

    const media = isLocal(device) ? state.leader_media : device.media;
    const key = JSON.stringify([device.device_id, device.online, device.video_file, media]);
    if (key !== mediaPickerKey) {
        mediaPickerKey = key;
        sidebar.querySelector('[data-picker-title]').textContent = `Media for ${device.label || device.device_id}`;
        sidebar.querySelector('[data-picker-current]').textContent = device.online
            ? `Selected: ${videoLabel(device.video_file)}`
            : 'Device offline — loading and uploading are unavailable.';
        sidebar.querySelector('[data-picker-media]').innerHTML = renderMedia(device);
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
        <div class="media-toolbar">
            <span>${esc(countLabel)}</span>
            <button class="btn btn-small" type="button" data-action="media-refresh" data-device="${esc(device.device_id)}">
                Refresh
            </button>
        </div>
    `;

    if (media == null) {
        return `${toolbar}<div class="pending">Requesting file list…</div>`;
    }

    if (!media.length) {
        return `${toolbar}<div class="media-empty">No videos found on this device.</div>`;
    }

    const rows = media.map((item) => {
        const details = [
            fmtSize(item.size),
            item.format || '?',
            item.video_codec || '?',
            item.width && item.height ? `${item.width}×${item.height}` : '',
            item.duration ? `${Number(item.duration).toFixed(1)}s` : '',
        ].filter(Boolean).join(' · ');

        return `
            <div class="media-row">
                <div class="media-main">
                    <div class="media-name">
                        ${esc(item.name)}
                        ${item.name === device.video_file ? '<span class="badge badge-hevc">Selected</span>' : ''}
                        <span class="badge ${item.location === 'usb' ? 'badge-usb' : ''}">
                            ${item.location === 'usb' ? 'USB' : 'DISK'}
                        </span>
                        ${item.is_optimized ? '<span class="badge badge-hevc">HEVC</span>' : ''}
                    </div>
                    <div class="media-details">${esc(details)}</div>
                </div>
                <div class="media-actions">
                    <button class="btn btn-small" type="button"
                            data-action="load-video"
                            data-device="${esc(device.device_id)}"
                            data-file="${esc(item.name)}"
                            ${device.online ? '' : 'disabled'}>
                        ${isController ? 'Use in cluster' : 'Load'}
                    </button>
                </div>
            </div>
        `;
    }).join('');

    return `${toolbar}<div class="media-list">${rows}</div>`;
}

async function loadVideo(deviceId, filename) {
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
            copied ? 'Logs copied.' : 'Copy failed — select the text and copy manually.',
            copied ? 'ok' : 'error'
        );
    }
}

/* ---------- Tabs ---------- */

function applyTab(deviceId) {
    const tab = activeTabs.get(deviceId) || 'config';
    document.querySelectorAll('[data-tab]').forEach((button) => {
        const active = button.dataset.tab === tab;
        button.classList.toggle('active', active);
        button.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('[data-panel]').forEach((panel) => {
        panel.hidden = panel.dataset.panel !== tab;
    });
}

function switchTab(tab) {
    if (route.name !== 'device') return;
    activeTabs.set(route.id, tab);
    applyTab(route.id);
    if (tab === 'logs') loadLogs(route.id);
}

/* ---------- Actions ---------- */

async function scanNetwork() {
    lastScanAt = Date.now();
    try {
        await postJson('/api/discover', {});
        toast('Discovery broadcast sent.', 'info');
    } catch (error) {
        toast(`Scan failed: ${error.message}`, 'error');
    }
    if (route.name === 'grid') render();
}

document.addEventListener('click', (event) => {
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
        if (event.target.closest && event.target.closest('.config-form')) {
            formDirty = true;
        }
    });
});

document.addEventListener('change', (event) => {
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
    if (file) startUpload(zone.dataset.device, file);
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
    if (!formDirty) return;
    event.preventDefault();
    event.returnValue = '';
});

refresh();
window.setInterval(refresh, REFRESH_MS);
