'use strict';

const form = document.getElementById('login-form');
const field = document.getElementById('password');
const problem = document.getElementById('login-error');

document.getElementById('try-again').addEventListener('click', () => window.location.reload());

form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = form.querySelector('button');
    button.disabled = true;
    problem.textContent = '';
    try {
        const response = await fetch('/api/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ password: field.value }),
        });
        if (response.ok) {
            window.location.reload(); // the same address now shows the page
            return;
        }
        const answer = await response.json().catch(() => ({}));
        problem.textContent = `${(answer.message || 'kSync did not answer properly').replace(/\.$/, '')}.`;
    } catch {
        problem.textContent = 'kSync did not answer. Check that its computer is on.';
    }
    button.disabled = false;
    field.select();
});
