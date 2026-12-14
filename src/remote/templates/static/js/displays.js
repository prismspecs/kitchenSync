/* Several displays on one computer. There is no setting for it: pick where a film
   should play, then the film. "Both displays" mirrors, one display gets a film of
   its own. src/ui/displays.py is the other half. */
const Displays = (() => {
    const WAIT_MS = 30000;
    // Device id -> the display picked in the list of films, '' for all of them.
    const picked = new Map();
    // Device id -> what was just chosen. The device restarts kSync and needs a few
    // seconds to report it; the page shows it at once.
    const chosen = new Map();

    const list = (device) => device?.displays?.list || [];
    const hasOwnFilms = (device) => device?.displays?.mode === 'separate' && list(device).length > 0;
    const isOffered = (device) => list(device).length > 1 || hasOwnFilms(device);

    function target(device) {
        const output = picked.get(device.device_id);
        if (output !== undefined && (output === '' || list(device).some((display) => display.output === output))) {
            return output;
        }
        return hasOwnFilms(device) ? list(device)[0].output : '';
    }

    function pick(deviceId, output) {
        picked.set(deviceId, output);
    }

    /* The films of a screen, from left to right. */
    function films(device) {
        return hasOwnFilms(device) ? list(device).map((display) => display.film) : [device.video_file];
    }

    /* The film of the picked display. '' if all are picked and they differ. */
    function currentFilm(device) {
        if (!isOffered(device)) return device.video_file;
        const output = target(device);
        if (output) return list(device).find((display) => display.output === output).film;
        return hasOwnFilms(device) ? '' : device.video_file;
    }

    function socketName(output) {
        if (/^HDMI/i.test(output)) return 'HDMI';
        if (/^(DisplayPort|DP)/i.test(output)) return 'DisplayPort';
        return output;
    }

    /* The name a monitor gives itself. Two of the same kind also get their socket. */
    function name(device, output) {
        if (!output) return list(device).length === 2 ? 'Both displays' : 'All displays';
        const plain = (display) => display.model || socketName(display.output);
        const display = list(device).find((item) => item.output === output);
        if (!display) return output;
        const twins = list(device).filter((item) => plain(item) === plain(display));
        return twins.length > 1 ? `${plain(display)} (${output})` : plain(display);
    }

    /* What to save so that the display shows the film and the others stay as they
       are. One display always shows the film of the device (video_file), which has
       the sound and the timeline; display_films holds the rest. */
    function updatesFor(device, output, film) {
        if (!output) return { display_mode: 'mirror', display_films: '{}', video_file: film };
        const updates = { display_mode: 'separate' };
        const own = {};
        if (hasOwnFilms(device)) {
            Object.assign(own, device.displays.films);
            list(device).forEach((display) => {
                if (!display.main) own[display.output] = display.film;
            });
        }
        const display = list(device).find((item) => item.output === output);
        if (hasOwnFilms(device) && display?.main) updates.video_file = film;
        else own[output] = film;
        updates.display_films = JSON.stringify(own);
        return updates;
    }

    function apply(device, updates) {
        const own = JSON.parse(updates.display_films);
        const separate = updates.display_mode === 'separate';
        if (updates.video_file) device.video_file = updates.video_file;
        const main = list(device).find((display) => !(display.output in own));
        device.displays = {
            mode: updates.display_mode,
            films: own,
            list: list(device).map((display) => ({
                ...display,
                film: (separate && own[display.output]) || device.video_file,
                main: !separate || display === main,
            })),
        };
    }

    const summary = (device) => JSON.stringify([device.video_file, device.displays?.mode, films(device)]);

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

    async function choose(device, film) {
        const output = target(device);
        const others = ['', '', ' The other display starts again too.'][list(device).length] ?? ' The others start again too.';
        const question = `Show "${filmTitle(film)}" on ${output ? name(device, output) : name(device, '').toLowerCase()}?`;
        if (!window.confirm(question + (output ? others : ''))) return false;
        const updates = updatesFor(device, output, film);
        await postJson('/api/config/save', { device_id: device.device_id, role: device.role, updates });
        picked.set(device.device_id, output);
        chosen.set(device.device_id, { updates, until: Date.now() + WAIT_MS });
        apply(device, updates);
        return true;
    }

    /* ---------- What it looks like ---------- */

    function pictures(device, shown) {
        return shown.map((film) => {
            const url = film ? thumbnailUrl(device, film) : '';
            return `<span>${url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.remove()">` : ''}</span>`;
        }).join('');
    }

    function optionHtml(device, output) {
        const display = list(device).find((item) => item.output === output);
        const isPicked = target(device) === output;
        const size = display ? `${display.output}, ${Number(display.width)}×${Number(display.height)}` : '';
        return `
            <button class="display-option" type="button" aria-pressed="${isPicked}" data-action="pick-display"
                    data-device="${esc(device.device_id)}" data-output="${esc(output)}">
                <span class="split-picture">${pictures(device, display ? [display.film] : films(device))}</span>
                <span class="display-name">${esc(name(device, output))}</span>
                ${display?.main && hasOwnFilms(device) ? '<span class="display-note">Has the sound and the timeline</span>' : ''}
                ${size ? `<span class="display-note adv">${esc(size)}</span>` : ''}
            </button>
        `;
    }

    function pickerHtml(device) {
        if (!isOffered(device)) return '';
        return `
            <p class="display-hint" id="displayHint">Pick a display, then its film.</p>
            <div class="display-picker" role="group" aria-labelledby="displayHint">
                ${list(device).map((display) => optionHtml(device, display.output)).join('')}
                ${optionHtml(device, '')}
            </div>
        `;
    }

    function chosenInWords(device) {
        if (!isOffered(device)) return `Chosen: ${filmTitle(device.video_file)}`;
        if (hasOwnFilms(device)) return 'Each display has its own film.';
        return `Chosen: ${filmTitle(device.video_file)}, on ${name(device, '').toLowerCase()}`;
    }

    return { choose, chosenInWords, currentFilm, films, hasOwnFilms, isOffered, pick, pickerHtml, pictures, settle, target, updatesFor };
})();
