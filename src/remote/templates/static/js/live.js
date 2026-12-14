'use strict';

/*
 * Moving pictures on the main page: the video behind everything and the picture on
 * each tile show the moment the screens are at.
 *
 * Every video is played once, by one <video>, however many tiles show it. They draw
 * from it. Only on the computer that runs kSync, which has the files on its disk:
 * a phone would pull them through the WiFi that keeps the screens in sync.
 */
const Live = (() => {
    const MAX_VIDEOS = 3;
    const SLACK_SECONDS = 0.25;
    const DRAWING_WIDTH = 720;
    const stillPlease = window.matchMedia('(prefers-reduced-motion: reduce)');
    const players = new Map();      // file name -> { video, fits, drawn }
    let allowed = false;

    fetch('/api/access').then((response) => response.json())
        .then((access) => { allowed = access.this_computer === true; })
        .catch(() => {});

    function open(item) {
        const video = document.createElement('video');
        const player = { video, fits: false, broken: false };
        Object.assign(video, { muted: true, loop: true, playsInline: true, preload: 'auto' });
        video.tabIndex = -1;
        video.addEventListener('loadedmetadata', () => {
            // A copy with another length is another video, and would show the wrong moment.
            player.fits = !item.duration || Math.abs(video.duration - item.duration) < 0.25;
        });
        // This browser cannot play it. The still picture stays.
        video.addEventListener('error', () => { player.broken = true; });
        video.src = `/api/media/download?filename=${encodeURIComponent(item.name)}`;
        return player;
    }

    function close(name) {
        const { video } = players.get(name);
        players.delete(name);
        video.remove();
        video.removeAttribute('src');
        video.load();
    }

    /* Bring a video to the moment its screen is at. */
    function steer({ video, fits }, at) {
        if (!fits) return;
        if (video.paused) video.play().catch(() => {});
        const off = Math.abs(video.currentTime - at);
        if (!video.seeking && Math.min(off, Math.abs(video.duration - off)) > SLACK_SECONDS) video.currentTime = at;
    }

    const hasPicture = (player) => Boolean(player) && player.fits && !player.broken && player.video.readyState >= 2;

    /* Fill the canvas like object-fit: cover. */
    function draw(canvas, video) {
        const shape = canvas.clientWidth / canvas.clientHeight;
        if (!Number.isFinite(shape)) return;
        const height = Math.round(DRAWING_WIDTH / shape);
        if (canvas.width !== DRAWING_WIDTH || canvas.height !== height) Object.assign(canvas, { width: DRAWING_WIDTH, height });
        const brush = canvas.getContext('2d');
        if (!video) {
            brush.fillRect(0, 0, canvas.width, canvas.height);
            return;
        }
        const width = Math.min(video.videoWidth, video.videoHeight * shape);
        const tall = width / shape;
        brush.drawImage(video, (video.videoWidth - width) / 2, (video.videoHeight - tall) / 2, width, tall, 0, 0, canvas.width, canvas.height);
    }

    /* What each canvas should show: { canvas, name, at, dark }. Nothing for a screen
       that is stopped, silent or does not say where it is. */
    function wanted() {
        const found = [];
        view.querySelectorAll('canvas[data-live]').forEach((canvas) => {
            const device = deviceById(canvas.dataset.live);
            const moment = device && Displays.moments(device)[Number(canvas.dataset.index)];
            if (moment && (moment.dark || moment.at !== null)) found.push({ canvas, ...moment });
            else canvas.hidden = true;
        });
        return found;
    }

    /* Runs every frame. */
    function tick(onMainPage) {
        const still = !onMainPage || !allowed || document.hidden || stillPlease.matches;
        const source = still ? null : timekeeper();
        const behind = source && { name: source.video_file, at: livePosition() };
        const shown = still ? [] : wanted();

        const playing = new Map();
        [behind, ...shown].forEach((item) => {
            if (item && item.name && !item.dark && item.at !== null && !playing.has(item.name)
                && playing.size < MAX_VIDEOS) playing.set(item.name, item.at);
        });
        [...players.keys()].filter((name) => !playing.has(name)).forEach(close);
        playing.forEach((at, name) => {
            const copy = (state.leader_media || []).find((item) => item.name === name);
            if (!players.has(name) && copy) players.set(name, open(copy));
            if (players.has(name)) steer(players.get(name), at);
        });

        shown.forEach(({ canvas, name, dark }) => {
            const player = players.get(name);
            canvas.hidden = !dark && !hasPicture(player);
            if (!canvas.hidden) draw(canvas, dark ? null : player.video);
        });

        const wall = document.getElementById('wallpaper');
        const player = behind && players.get(behind.name);
        wall.classList.toggle('is-moving', hasPicture(player));
        if (player && player.video.parentElement !== wall) wall.append(player.video);
    }

    return { tick };
})();
