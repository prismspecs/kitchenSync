'use strict';

/*
 * kSync look: light/dark, simple/advanced, and the video behind the main page.
 * Loaded in <head> so the page never paints in the wrong theme or mode.
 * Decisions and reasons: .agents/skills/ksync-interface-design/SKILL.md
 */
const Look = (() => {
    const root = document.documentElement;
    const systemDark = window.matchMedia('(prefers-color-scheme: dark)');
    let wallpaperUrl = '';

    function recall(key) {
        try { return window.localStorage.getItem(`ksync.${key}`); } catch { return null; }
    }

    function remember(key, value) {
        try { window.localStorage.setItem(`ksync.${key}`, value); } catch { /* private window */ }
    }

    /* ---------- Settings ---------- */

    function syncControls() {
        document.querySelectorAll('[data-look="mode"]').forEach((el) => {
            el.setAttribute('aria-checked', String(root.dataset.mode === 'advanced'));
        });
        document.querySelectorAll('[data-look="theme"]').forEach((el) => {
            el.setAttribute('aria-label', root.dataset.theme === 'dark' ? 'Switch to light' : 'Switch to dark');
        });
    }

    function applyTheme() {
        root.dataset.theme = recall('theme') || (systemDark.matches ? 'dark' : 'light');
        syncControls();
    }

    const toggles = {
        theme() {
            remember('theme', root.dataset.theme === 'dark' ? 'light' : 'dark');
            applyTheme();
        },
        mode() {
            root.dataset.mode = root.dataset.mode === 'advanced' ? 'simple' : 'advanced';
            remember('mode', root.dataset.mode);
            syncControls();
            window.dispatchEvent(new CustomEvent('ksync:mode'));
        },
    };

    /* ---------- Video ---------- */

    function loadImage(url) {
        return new Promise((resolve, reject) => {
            const image = new Image();
            image.onload = () => resolve(image);
            image.onerror = reject;
            image.src = url;
        });
    }

    /* Called on every state poll, so it does nothing unless the video changed. */
    async function setVideo(thumbUrl) {
        if (thumbUrl === wallpaperUrl) return;
        wallpaperUrl = thumbUrl;
        let picture = null;
        try {
            if (thumbUrl) picture = await loadImage(`${thumbUrl}&size=wall`);
        } catch {
            // This computer has no copy of the video. Plain paper is fine.
        }
        if (wallpaperUrl !== thumbUrl) return;
        // The moving picture of live.js lies on top of this one.
        const wall = document.getElementById('wallpaper');
        wall?.querySelector('img')?.remove();
        if (picture) {
            picture.alt = '';
            wall?.prepend(picture);
        }
    }

    root.dataset.mode = recall('mode') === 'advanced' ? 'advanced' : 'simple';
    applyTheme();
    systemDark.addEventListener('change', applyTheme);
    document.addEventListener('DOMContentLoaded', syncControls);
    document.addEventListener('click', (event) => {
        const control = event.target.closest?.('[data-look]');
        if (control) toggles[control.dataset.look]();
    });

    return { setVideo };
})();
