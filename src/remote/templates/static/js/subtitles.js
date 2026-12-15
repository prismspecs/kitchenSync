'use strict';

/* Subtitles: who has them on, which file each display shows, and what to send.
   Every change is its own request with only subtitle keys: a screen restarts for
   any other key in the same update. Needs displays.js. src/video/subtitle_control.py
   and the controller's /api/subtitles/* are the other half. */
const Subtitles = (() => {
    const WAIT_MS = 20000;
    // Device id -> what was just chosen, until the screen reports it.
    const chosen = new Map();

    const fieldsOf = (device) => device?.config?.fields || [];
    const reported = (device) => device?.config?.values || {};

    /* Only a screen that runs a kSync with subtitles: an older one would restart. */
    function supported(device) {
        return Boolean(device) && device.device_id !== 'remote-leader'
            && fieldsOf(device).some((field) => field.key === 'subtitles_on');
    }

    function mine(device) {
        const choice = chosen.get(device.device_id);
        return choice && Date.now() < choice.until ? choice.updates : {};
    }

    const isOn = (device) => ('subtitles_on' in mine(device) ? mine(device).subtitles_on : Boolean(reported(device).subtitles_on));

    /* The subtitle file of the video of the screen, which most displays show. */
    const mainFile = (device) => ('subtitle_file' in mine(device) ? mine(device).subtitle_file : reported(device).subtitle_file) || '';

    /* The files of displays that play a video of their own, by display name. */
    function ownFiles(device) {
        const updates = mine(device);
        if ('display_subtitles' in updates) return JSON.parse(updates.display_subtitles);
        return { ...(device.displays?.subtitles || {}) };
    }

    /* One choice per display that can have its own, else one for all of them:
       [{ output, main, name }]. name is '' where there is only one display. */
    function rows(device) {
        if (Displays.hasOwnVideos(device)) {
            return Displays.list(device).map((display) => ({
                output: display.output, main: display.main, name: Displays.name(device, display.output),
            }));
        }
        return [{ output: '', main: true, name: Displays.list(device).length > 1 ? Displays.name(device, '') : '' }];
    }

    const fileOf = (device, row) => (row.main ? mainFile(device) : ownFiles(device)[row.output] || '');

    /* What to send so that the display shows the file ('' for none). The video of
       the screen has its own key; displays with a video of their own share one. */
    function updatesFor(device, row, file) {
        if (row.main) return { subtitle_file: file };
        const own = ownFiles(device);
        if (file) own[row.output] = file;
        else delete own[row.output];
        return { display_subtitles: JSON.stringify(own) };
    }

    /* On for every screen that can show them and is on; false with none. */
    function allOn(devices) {
        const ready = devices.filter((device) => device.online && supported(device));
        return ready.length > 0 && ready.every(isOn);
    }

    /* The files grouped by the video they belong to: [{ video, files }], videos in
       name order, files with no video last. */
    function groups(files) {
        const by = new Map();
        (files || []).forEach((file) => {
            if (!by.has(file.video || '')) by.set(file.video || '', []);
            by.get(file.video || '').push(file);
        });
        return [...by.entries()]
            .sort(([a], [b]) => (a === '' ? 1 : b === '' ? -1 : a.localeCompare(b)))
            .map(([video, list]) => ({ video, files: list }));
    }

    /* "English, German" for a video, '' when it has none. */
    function languagesOf(files, video) {
        return [...new Set((files || []).filter((file) => file.video === video).map((file) => file.language))].join(', ');
    }

    const hasSpoken = (files, video) => (files || []).some((file) => file.video === video && file.spoken);

    function remember(device, updates) {
        const before = chosen.get(device.device_id)?.updates;
        chosen.set(device.device_id, { updates: { ...before, ...updates }, until: Date.now() + WAIT_MS });
    }

    /* Call with every new state: forget a choice once the screen reports it. */
    function settle(devices) {
        devices.forEach((device) => {
            const choice = chosen.get(device.device_id);
            if (!choice) return;
            const now = reported(device);
            const done = Object.entries(choice.updates).every(([key, value]) => (key === 'display_subtitles'
                ? JSON.stringify(sorted(JSON.parse(value))) === JSON.stringify(sorted(device.displays?.subtitles || {}))
                : (now[key] ?? (key === 'subtitles_on' ? false : '')) === value));
            if (done || Date.now() > choice.until) chosen.delete(device.device_id);
        });
    }

    function sorted(object) {
        return Object.fromEntries(Object.entries(object).sort(([a], [b]) => a.localeCompare(b)));
    }

    async function save(device, updates) {
        await postJson('/api/subtitles/save', { device_id: device.device_id, updates });
        remember(device, updates);
    }

    async function setAll(devices, on) {
        await postJson('/api/subtitles/all', { on });
        devices.filter((device) => device.online && supported(device)).forEach((device) => remember(device, { subtitles_on: on }));
    }

    return { allOn, fileOf, groups, hasSpoken, isOn, languagesOf, rows, save, setAll, settle, supported, updatesFor };
})();
