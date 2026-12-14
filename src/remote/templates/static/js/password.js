'use strict';

/* Setting the password that other devices need. The rules are in login.py. */
const Password = (() => {
    let access = null;

    function row(id, label, autocomplete, help = '') {
        return `
            <div class="field">
                <label class="field-label" for="${id}">${label}</label>
                <input id="${id}" type="password" autocomplete="${autocomplete}" required
                       ${help ? `aria-describedby="${id}-help"` : ''}>
                ${help ? `<p class="field-help" id="${id}-help">${help}</p>` : ''}
            </div>
        `;
    }

    function explain() {
        if (!access.has_password) {
            return '<p>Right now only this computer can open kSync. Set a password to use it on a phone or another computer.</p>';
        }
        if (!access.this_computer) return '<p>You are logged in on this device for 30 days.</p>';
        return access.address
            ? `<p>On a phone or another computer, open <code>${esc(access.address)}</code> and log in with the password.</p>`
            : '<p>Other devices can log in with the password as soon as this computer is on a network.</p>';
    }

    function draw() {
        view.innerHTML = `
            <section class="detail password-page">
                <a class="back" href="#/">← All screens</a>
                <h1 class="detail-title">Password</h1>
                ${explain()}
                <form id="passwordForm">
                    ${access.this_computer ? '' : row('currentPassword', 'Current password', 'current-password')}
                    ${row('newPassword', 'New password', 'new-password', 'At least 8 characters.')}
                    <div class="field bool-field">
                        <label class="field-label" for="showPassword">
                            <input id="showPassword" type="checkbox"><span>Show what I type</span>
                        </label>
                    </div>
                    <p class="msg msg-error" id="passwordProblem" role="alert" hidden></p>
                    <div class="password-actions">
                        <button class="btn btn-primary" type="submit">${access.has_password ? 'Change password' : 'Set password'}</button>
                        ${access.this_computer ? '' : '<button class="btn" type="button" data-password="logout">Log out</button>'}
                    </div>
                    ${access.has_password ? '<p class="field-help">After a change, every other device has to log in again.</p>' : ''}
                </form>
                <p class="field-help">The password guards this page, not the screens. Someone on the same network with
                    the right tools can still reach those, so give a show its own WiFi where you can.</p>
            </section>
        `;
    }

    async function load() {
        try {
            const response = await fetch('/api/access', { cache: 'no-store' });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            access = await response.json();
            if (readRoute().name === 'password') draw();
        } catch {
            toast('kSync did not answer. Try again in a moment.', 'error');
        }
    }

    /* Called on every poll. Builds the page once, so nothing typed is lost. */
    function render() {
        if (document.querySelector('.password-page')) return;
        document.title = 'Password - kSync';
        view.innerHTML = '<section class="detail password-page"></section>';
        load();
    }

    async function save(form) {
        const problem = document.getElementById('passwordProblem');
        const button = form.querySelector('[type="submit"]');
        problem.hidden = true;
        button.disabled = true;
        try {
            await postJson('/api/login/password', {
                password: document.getElementById('newPassword').value,
                current: document.getElementById('currentPassword')?.value,
            });
            toast(access.has_password ? 'Password changed' : 'Password set');
            await load();
        } catch (error) {
            problem.textContent = `${error.message.replace(/\.$/, '')}.`;
            problem.hidden = false;
            button.disabled = false;
        }
    }

    document.addEventListener('submit', (event) => {
        if (event.target.id !== 'passwordForm') return;
        event.preventDefault();
        save(event.target);
    });

    document.addEventListener('change', (event) => {
        if (event.target.id !== 'showPassword') return;
        document.querySelectorAll('#newPassword, #currentPassword').forEach((input) => {
            input.type = event.target.checked ? 'text' : 'password';
        });
    });

    document.addEventListener('click', async (event) => {
        if (!event.target.closest('[data-password="logout"]')) return;
        try {
            await postJson('/api/logout');
            window.location.assign('/');
        } catch (error) {
            toast(`Could not log out: ${error.message}`, 'error');
        }
    });

    return { render };
})();
