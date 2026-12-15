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
    const DEADBAND_SECONDS = 0.12;
    const HARD_SEEK_SECONDS = 2.0;
    const SEEK_COOLDOWN_MS = 3000;
    const MIN_RATE = 0.85;
    const MAX_RATE = 1.25;
    const RATE_GAIN = 0.4;
    const PLAY_RETRY_MS = 500;
    const MAX_DRAWING_SIDE = 480;
    const stillPlease = window.matchMedia('(prefers-reduced-motion: reduce)');
    const players = new Map();      // file name -> player state
    const drawnState = new WeakMap();
    let allowed = false;
    let deckEl = null;

    if (typeof fetch === 'function') {
        fetch('/api/access').then((response) => response.json())
            .then((access) => { allowed = access.this_computer === true; })
            .catch(() => {});
    }

    const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

    function wrapTime(time, duration) {
        if (!Number.isFinite(duration) || duration <= 0) return Math.max(0, Number(time) || 0);
        return ((Number(time) % duration) + duration) % duration;
    }

    /* Shortest signed difference target - current on a looping video, in [-duration/2, duration/2]. */
    function signedOffset(current, target, duration) {
        if (!Number.isFinite(duration) || duration <= 0) return target - current;
        let diff = wrapTime(target, duration) - wrapTime(current, duration);
        if (diff > duration / 2) diff -= duration;
        if (diff < -duration / 2) diff += duration;
        return diff;
    }

    function deck() {
        if (deckEl && deckEl.isConnected) return deckEl;
        deckEl = document.getElementById('liveDeck');
        if (!deckEl) {
            deckEl = document.createElement('div');
            deckEl.id = 'liveDeck';
            deckEl.className = 'live-deck';
            deckEl.setAttribute('aria-hidden', 'true');
            document.body?.appendChild(deckEl);
        }
        return deckEl;
    }

    const hasLiveFrame = (player) => Boolean(player) && player.fits && !player.broken
        && player.video.readyState >= 2 && player.video.videoWidth > 0 && player.video.videoHeight > 0;

    function open(item) {
        const video = document.createElement('video');
        const player = {
            video,
            fits: false,
            broken: false,
            hasFrame: false,
            synced: false,
            starting: false,
            lastSeekAt: 0,
            lastPlayAt: 0,
        };
        Object.assign(video, { muted: true, loop: true, playsInline: true, preload: 'auto' });
        video.tabIndex = -1;
        video.addEventListener('loadedmetadata', () => {
            // A copy with another length is another video, and would show the wrong moment.
            player.fits = !item.duration || Math.abs(video.duration - item.duration) < 0.25;
        });
        const markFrame = () => {
            if (player.fits && !player.broken && video.videoWidth > 0 && video.videoHeight > 0) {
                player.hasFrame = true;
            }
        };
        video.addEventListener('loadeddata', markFrame);
        video.addEventListener('canplay', markFrame);
        video.addEventListener('seeked', () => { player.lastSeekAt = performance.now(); });
        // This browser cannot play it. The still picture stays.
        video.addEventListener('error', () => {
            player.broken = true;
            player.hasFrame = false;
        });
        video.src = `/api/media/download?filename=${encodeURIComponent(item.name)}`;
        deck()?.append(video);
        return player;
    }

    function close(name) {
        const player = players.get(name);
        if (!player) return;
        const { video } = player;
        players.delete(name);
        video.pause();
        video.remove();
        video.removeAttribute('src');
        video.load();
    }

    function startPlay(player, now) {
        if (!player.video.paused || player.starting || now - player.lastPlayAt < PLAY_RETRY_MS) return;
        player.starting = true;
        player.lastPlayAt = now;
        Promise.resolve(player.video.play()).catch(() => {}).finally(() => { player.starting = false; });
    }

    /* Bring a video to the moment its screen is at without seek-stuttering. */
    function steer(player, at, now = performance.now()) {
        if (!player.fits || player.broken) return;
        const { video } = player;
        if (!Number.isFinite(video.duration) || video.duration <= 0) return;
        startPlay(player, now);
        if (video.seeking) return;

        const target = wrapTime(at, video.duration);
        const err = signedOffset(video.currentTime, target, video.duration);

        if (!player.synced || (Math.abs(err) > HARD_SEEK_SECONDS && now - player.lastSeekAt >= SEEK_COOLDOWN_MS)) {
            if (video.playbackRate !== 1) video.playbackRate = 1;
            player.synced = true;
            player.lastSeekAt = now;
            video.currentTime = target;
            return;
        }

        const desired = Math.abs(err) <= DEADBAND_SECONDS
            ? 1
            : Math.round(clamp(1 + err * RATE_GAIN, MIN_RATE, MAX_RATE) * 20) / 20;
        if (video.playbackRate !== desired) video.playbackRate = desired;
    }

    /* Fill the canvas like object-fit: cover, skipping redundant blits. */
    function draw(canvas, player, dark) {
        const cw = canvas.clientWidth;
        const ch = canvas.clientHeight;
        if (!cw || !ch) return;
        const shape = cw / ch;
        if (!Number.isFinite(shape) || shape <= 0) return;

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const longSide = Math.min(MAX_DRAWING_SIDE, Math.max(1, Math.round(Math.max(cw, ch) * dpr)));
        const width = cw >= ch ? longSide : Math.max(1, Math.round(longSide * shape));
        const height = cw >= ch ? Math.max(1, Math.round(longSide / shape)) : longSide;
        const resized = canvas.width !== width || canvas.height !== height;
        if (resized) Object.assign(canvas, { width, height });

        const last = drawnState.get(canvas);
        if (dark) {
            if (!resized && last?.dark) return;
            const brush = canvas.getContext('2d', { alpha: false });
            brush.fillStyle = '#000';
            brush.fillRect(0, 0, canvas.width, canvas.height);
            drawnState.set(canvas, { video: null, time: null, dark: true, width, height });
            return;
        }

        if (!hasLiveFrame(player) || player.video.seeking) return;
        const { video } = player;
        if (!resized && last && !last.dark && last.video === video && last.time === video.currentTime) return;

        const brush = canvas.getContext('2d', { alpha: false });
        const srcWidth = Math.min(video.videoWidth, video.videoHeight * shape);
        const srcHeight = srcWidth / shape;
        brush.drawImage(
            video,
            (video.videoWidth - srcWidth) / 2,
            (video.videoHeight - srcHeight) / 2,
            srcWidth,
            srcHeight,
            0,
            0,
            canvas.width,
            canvas.height,
        );
        drawnState.set(canvas, { video, time: video.currentTime, dark: false, width, height });
    }

    /* What each canvas should show: { canvas, name, at, dark }. Nothing for a screen
       that is stopped, silent or does not say where it is. */
    function wanted() {
        const found = [];
        view.querySelectorAll('canvas[data-live]').forEach((canvas) => {
            const device = deviceById(canvas.dataset.live);
            const moment = device && Displays.moments(device)[Number(canvas.dataset.index)];
            if (moment && (moment.dark || moment.at !== null)) found.push({ canvas, ...moment });
            else if (!canvas.hidden) canvas.hidden = true;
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
        const now = performance.now();
        playing.forEach((at, name) => {
            const copy = (state.leader_media || []).find((item) => item.name === name);
            if (!players.has(name) && copy) players.set(name, open(copy));
            const player = players.get(name);
            if (player) {
                if (hasLiveFrame(player)) player.hasFrame = true;
                steer(player, at, now);
            }
        });

        // Pass 1: update visibility (DOM writes) before reading canvas geometry.
        const visible = [];
        shown.forEach((item) => {
            const player = players.get(item.name);
            const shouldHide = !item.dark && !player?.hasFrame;
            if (item.canvas.hidden !== shouldHide) item.canvas.hidden = shouldHide;
            if (!shouldHide) visible.push({ ...item, player });
        });

        // Pass 2: read layout and paint visible canvases.
        visible.forEach(({ canvas, player, dark }) => {
            draw(canvas, player, dark);
        });

        const wall = document.getElementById('wallpaper');
        if (wall) {
            const behindPlayer = behind && players.get(behind.name);
            const keepVideo = behindPlayer?.video || null;
            const host = deck();
            wall.querySelectorAll('video').forEach((el) => {
                if (el !== keepVideo) host?.append(el);
            });
            if (keepVideo && keepVideo.parentElement !== wall) wall.append(keepVideo);
            wall.classList.toggle('is-moving', Boolean(behindPlayer?.hasFrame));
        }
    }

    return {
        tick,
        _internals: { clamp, wrapTime, signedOffset, steer },
    };
})();
