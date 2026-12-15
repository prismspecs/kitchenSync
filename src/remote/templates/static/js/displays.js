/* Several displays on one computer. There is no setting for it: pick where a video
   should play, then the video. "Both displays" mirrors, one display gets a video of
   its own. src/ui/displays.py is the other half. */
const Displays = (() => {
    const WAIT_MS = 30000;
    const SAME_LENGTH_SECONDS = 0.1;
    // Device id -> the display picked in the list of videos, '' for all of them.
    const picked = new Map();
    // Device id -> what was just chosen. The device restarts kSync and needs a few
    // seconds to report it; the page shows it at once.
    const chosen = new Map();

    const list = (device) => device?.displays?.list || [];
    const hasOwnVideos = (device) => device?.displays?.mode === 'separate' && list(device).length > 0;
    const isOffered = (device) => list(device).length > 1 || hasOwnVideos(device);
    const onlyOther = (device) => list(device).length === 2;

    function target(device) {
        const output = picked.get(device.device_id);
        if (output !== undefined && (output === '' || list(device).some((display) => display.output === output))) {
            return output;
        }
        return hasOwnVideos(device) ? list(device)[0].output : '';
    }

    function pick(deviceId, output) {
        picked.set(deviceId, output);
    }

    /* The videos of a screen, from left to right. */
    function videos(device) {
        return hasOwnVideos(device) ? list(device).map((display) => display.film) : [device.video_file];
    }

    /* The video of the picked display. '' if all are picked and they differ. */
    function currentVideo(device) {
        if (!isOffered(device)) return device.video_file;
        const output = target(device);
        if (output) return list(device).find((display) => display.output === output).film;
        return hasOwnVideos(device) ? '' : device.video_file;
    }

    function socketName(output) {
        if (/^HDMI/i.test(output)) return 'HDMI';
        if (/^(DisplayPort|DP)/i.test(output)) return 'DisplayPort';
        return output;
    }

    /* The name a monitor gives itself. Two of the same kind also get their socket. */
    function name(device, output) {
        if (!output) return onlyOther(device) ? 'Both displays' : 'All displays';
        const plain = (display) => display.model || socketName(display.output);
        const display = list(device).find((item) => item.output === output);
        if (!display) return output;
        const twins = list(device).filter((item) => plain(item) === plain(display));
        return twins.length > 1 ? `${plain(display)} (${output})` : plain(display);
    }

    /* ---------- Where each video is ---------- */

    const seconds = (device, video) => Number(mediaEntry(device, video)?.duration) || 0;

    /* 0: as long as the main video. Below: shorter. Above: longer. null: not known. */
    function compareLength(device, display) {
        const main = list(device).find((item) => item.main);
        const [own, show] = [seconds(device, display.film), main ? seconds(device, main.film) : videoLength(device)];
        if (!own || !show) return null;
        return Math.abs(own - show) <= SAME_LENGTH_SECONDS ? 0 : own - show;
    }

    /* For every video of a screen, left to right: { name, at, dark }. at is in
       seconds, or null when the screen does not say. dark: it has ended and waits. */
    function moments(device) {
        const playing = connected && device.online && device.is_playing !== false;
        const show = playing ? livePosition() : null;
        if (!hasOwnVideos(device)) {
            const length = seconds(device, device.video_file);
            return [{ name: device.video_file, at: show === null || !length ? null : show % length, dark: false }];
        }
        return list(device).map((display) => {
            const moment = { name: display.film, at: show, dark: false };
            const longer = compareLength(device, display);
            if (display.main || longer === 0) return moment;
            if (device.displays.loop === 'together') {
                moment.dark = longer !== null && show !== null && show >= seconds(device, display.film);
            } else {
                const reported = playing && typeof device.display_positions?.[display.output] === 'number';
                moment.at = reported && longer !== null
                    ? (device.display_positions[display.output] + (performance.now() - stateReceivedAt) / 1000) % seconds(device, display.film) : null;
            }
            return moment;
        });
    }

    /* ---------- Changing it ---------- */

    /* What each display that has no say in the timing shows. */
    function videosBesideMain(device, mainOutput) {
        const own = { ...device.displays.films };
        list(device).forEach((display) => { own[display.output] = display.film; });
        delete own[mainOutput];
        return own;
    }

    /* What to save so that the display shows the video and the others stay as they
       are. One display shows the main video (video_file); display_films holds the rest. */
    function updatesFor(device, output, video) {
        if (!output) return { display_mode: 'mirror', display_films: '{}', video_file: video };
        const updates = { display_mode: 'separate' };
        const main = hasOwnVideos(device) ? list(device).find((display) => display.main) : null;
        const own = hasOwnVideos(device) ? videosBesideMain(device, main?.output) : {};
        if (main?.output === output) updates.video_file = video;
        else own[output] = video;
        updates.display_films = JSON.stringify(own);
        return updates;
    }

    function updatesForMain(device, output) {
        return {
            video_file: list(device).find((display) => display.output === output).film,
            display_films: JSON.stringify(videosBesideMain(device, output)),
        };
    }

    function apply(device, updates) {
        const { mode, films, loop } = { ...device.displays };
        const own = updates.display_films ? JSON.parse(updates.display_films) : films;
        const separate = (updates.display_mode || mode) === 'separate';
        if (updates.video_file) device.video_file = updates.video_file;
        const main = list(device).find((display) => !(display.output in own));
        device.displays = {
            mode: updates.display_mode || mode,
            loop: updates.display_loop || loop,
            films: own,
            list: list(device).map((display) => ({
                ...display,
                film: (separate && own[display.output]) || device.video_file,
                main: !separate || display === main,
            })),
        };
    }

    const summary = (device) => JSON.stringify([
        device.video_file, device.displays?.mode, device.displays?.loop,
        list(device).map((display) => [display.film, display.main]),
    ]);

    /* Call with every new state. */
    function settle(devices) {
        devices.forEach((device) => {
            const choice = chosen.get(device.device_id);
            if (!choice) return;
            const reported = summary(device);
            if (list(device).length) apply(device, choice.updates);
            if (summary(device) === reported || Date.now() > choice.until) chosen.delete(device.device_id);
        });
    }

    async function save(device, updates) {
        await postJson('/api/config/save', { device_id: device.device_id, role: device.role, updates });
        // A second change made before the first has arrived does not undo it.
        const before = chosen.get(device.device_id)?.updates;
        chosen.set(device.device_id, { updates: { ...before, ...updates }, until: Date.now() + WAIT_MS });
        apply(device, updates);
    }

    async function choose(device, video) {
        const output = target(device);
        const others = onlyOther(device) ? ' The other display starts again too.' : ' The others start again too.';
        const question = `Show "${videoTitle(video)}" on ${output ? name(device, output) : name(device, '').toLowerCase()}?`;
        if (!window.confirm(question + (output && list(device).length > 1 ? others : ''))) return false;
        await save(device, updatesFor(device, output, video));
        picked.set(device.device_id, output);
        return true;
    }

    /* The two choices under the picker. Returns false if nothing was changed. */
    async function setRule(device, rule, value) {
        if (!window.confirm(`Change this? ${onlyOther(device) ? 'Both' : 'All'} displays start again.`)) return false;
        await save(device, rule === 'main' ? updatesForMain(device, value) : { display_loop: value });
        return true;
    }

    /* ---------- What it looks like ---------- */

    /* moving: live.js draws the show on top of the still pictures. */
    function pictures(device, shown, moving = false) {
        return shown.map((video, index) => {
            const url = video ? thumbnailUrl(device, video) : '';
            return `<span>${url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.remove()">` : ''}
                ${moving ? `<canvas data-live="${esc(device.device_id)}" data-index="${index}" hidden></canvas>` : ''}</span>`;
        }).join('');
    }

    /* What happens to a video that is not as long as the main one. */
    function lengthNote(device, display) {
        if (display.main) return 'Main video';
        const longer = compareLength(device, display);
        if (!longer) return '';
        if (device.displays.loop !== 'together') return 'Repeats on its own';
        if (longer > 0) return `Stops at ${fmtMinutes(seconds(device, display.film) - longer)}, when the main video ends`;
        return `Ends at ${fmtMinutes(seconds(device, display.film))}, then stays black`;
    }

    function optionHtml(device, output) {
        const display = list(device).find((item) => item.output === output);
        const note = display && hasOwnVideos(device) ? lengthNote(device, display) : '';
        const size = display ? `${display.output}, ${Number(display.width)}×${Number(display.height)}` : '';
        return `
            <button class="display-option" type="button" aria-pressed="${target(device) === output}" data-action="pick-display"
                    data-device="${esc(device.device_id)}" data-output="${esc(output)}">
                <span class="split-picture">${pictures(device, display ? [display.film] : videos(device))}</span>
                <span class="display-name">${esc(name(device, output))}</span>
                ${note ? `<span class="display-note">${esc(note)}</span>` : ''}
                ${size ? `<span class="display-note adv">${esc(size)}</span>` : ''}
            </button>
        `;
    }

    function rulesHtml(device) {
        // An older kSync has no choice: there every video repeats on its own.
        const { loop } = device.displays;
        if (!hasOwnVideos(device) || !loop || list(device).length < 2) return '';
        const id = esc(device.device_id);
        const option = (value, label, current) => `<option value="${esc(value)}" ${current ? 'selected' : ''}>${esc(label)}</option>`;
        return `
            <div class="display-rules">
                <div class="field">
                    <label class="field-label" for="displayMain">Main video</label>
                    <select id="displayMain" data-display-rule="main" data-device="${id}" ${device.online ? '' : 'disabled'}>
                        ${list(device).map((display) => option(display.output, name(device, display.output), display.main)).join('')}
                    </select>
                </div>
                <div class="field">
                    <label class="field-label" for="displayLoop">When it ends</label>
                    <select id="displayLoop" data-display-rule="loop" data-device="${id}" ${device.online ? '' : 'disabled'}>
                        ${option('together', onlyOther(device) ? 'Both start over' : 'All start over', loop === 'together')}
                        ${option('alone', onlyOther(device) ? 'The other plays on' : 'The others play on', loop !== 'together')}
                    </select>
                </div>
                <p>You hear the main video, and the timeline follows it. ${loop === 'together'
                    ? 'A shorter video stays black until the main video ends.' : 'A shorter video repeats by itself.'}</p>
            </div>
        `;
    }

    function pickerHtml(device) {
        if (!isOffered(device)) return '';
        return `
            <p class="display-hint" id="displayHint">Pick a display, then its video.</p>
            <div class="display-picker" role="group" aria-labelledby="displayHint">
                ${list(device).map((display) => optionHtml(device, display.output)).join('')}
                ${optionHtml(device, '')}
            </div>
            ${rulesHtml(device)}
        `;
    }

    function chosenInWords(device) {
        if (!isOffered(device)) return `Chosen: ${videoTitle(device.video_file)}`;
        if (hasOwnVideos(device)) return 'Each display has its own video.';
        return `Chosen: ${videoTitle(device.video_file)}, on ${name(device, '').toLowerCase()}`;
    }

    return {
        choose, chosenInWords, currentVideo, hasOwnVideos, isOffered, list, moments, name, pick, pickerHtml, pictures,
        setRule, settle, target, updatesFor, updatesForMain, videos,
    };
})();
