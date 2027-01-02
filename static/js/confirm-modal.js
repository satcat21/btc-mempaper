/**
 * Themed confirmation & alert modal – replaces native confirm() and alert().
 *
 * Usage:
 *   const ok = await showConfirmModal({ title, message, confirmText, cancelText, danger });
 *   await showAlertModal({ title, message, buttonText });
 */

(function () {
    'use strict';

    // ── Helpers ────────────────────────────────────────────────
    const t = (key, fallback) => {
        return (window.translations && window.translations[key]) || fallback;
    };

    const lockScroll = () => {
        document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
        document.body.classList.add('modal-open');
    };

    const unlockScroll = () => {
        document.body.classList.remove('modal-open');
        const scrollY = document.documentElement.style.getPropertyValue('--scroll-y');
        document.documentElement.style.removeProperty('--scroll-y');
        window.scrollTo(0, parseInt(scrollY || '0') * -1);
    };

    window.lockPageScroll = lockScroll;
    window.unlockPageScroll = unlockScroll;

    const createOverlay = () => {
        const overlay = document.createElement('div');
        overlay.className = 'confirm-modal-overlay';
        lockScroll();
        return overlay;
    };

    // Fades a dialog's overlay out and removes it. The timeout is for a browser
    // that runs no transition.
    window.fadeOutOverlay = function (overlay) {
        overlay.classList.remove('visible');
        overlay.addEventListener('transitionend', () => overlay.remove(), { once: true });
        setTimeout(() => overlay.remove(), 350);
    };

    const createDialog = () => {
        const dialog = document.createElement('div');
        dialog.className = 'confirm-modal-dialog';
        return dialog;
    };

    // Corner close (X) shared by every modal built on .confirm-modal-dialog, so
    // callers that assemble their own dialog get the same control. `onClose`
    // decides what closing means: a confirmation cancels, a running update
    // minimizes to a toast.
    window.addModalCloseButton = function (dialog, onClose) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'confirm-modal-x';
        btn.setAttribute('aria-label', t('close', 'Close'));
        btn.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
        btn.addEventListener('click', onClose);
        dialog.classList.add('has-close');
        dialog.appendChild(btn);
        return btn;
    };

    const createButton = ({ style, text }) => {
        const button = document.createElement('button');
        button.className = `confirm-modal-btn ${style}`;
        button.textContent = text;
        return button;
    };

    /**
     * Show a dialog and resolve with the value it was closed with.
     *
     * buttons: {style, text, value} each. The last one is focused and stands for
     * Enter while nothing in the dialog has the focus, the first one for Escape, the corner X and a click beside the dialog.
     */
    const openDialog = ({ title, message, icon, detail, buttons }) => {
        return new Promise(resolve => {
            const overlay = createOverlay();
            const dialog = createDialog();

            const heading = document.createElement('h3');
            heading.className = 'confirm-modal-title';
            if (icon) {
                heading.innerHTML = `<img src="${icon}" alt="" class="modal-title-icon"> ${title}`;
            } else {
                heading.textContent = title;
            }

            const body = document.createElement('p');
            body.className = 'confirm-modal-message';
            body.textContent = message || '';
            dialog.append(heading, body);

            // An optional element between the message and the buttons, for a
            // confirmation that needs more than a sentence, such as a list of
            // what is about to change. The caller builds it. The class widens the
            // dialog: a sentence reads best narrow, a table of names against
            // versions needs the room to stay on one line per row.
            if (detail) {
                dialog.classList.add('has-detail');
                dialog.appendChild(detail);
            }

            const close = value => {
                document.removeEventListener('keydown', onKey);
                fadeOutOverlay(overlay);
                unlockScroll();
                resolve(value);
            };
            const dismiss = () => close(buttons[0].value);
            const onKey = event => {
                if (event.key === 'Escape') dismiss();
                // A focused button answers Enter itself, with its own value.
                if (event.key === 'Enter' && !dialog.contains(document.activeElement)) close(buttons.at(-1).value);
            };

            const row = document.createElement('div');
            row.className = 'confirm-modal-buttons';
            buttons.forEach(button => {
                const element = createButton(button);
                element.addEventListener('click', () => close(button.value));
                row.appendChild(element);
            });
            dialog.appendChild(row);
            addModalCloseButton(dialog, dismiss);
            overlay.appendChild(dialog);
            document.body.appendChild(overlay);
            requestAnimationFrame(() => overlay.classList.add('visible'));

            overlay.addEventListener('click', event => { if (event.target === overlay) dismiss(); });
            document.addEventListener('keydown', onKey);
            row.lastChild.focus();
        });
    };

    /** Ask a question. Resolves with whether it was confirmed. */
    window.showConfirmModal = function ({ title, message, confirmText, cancelText, danger, icon, detail } = {}) {
        return openDialog({
            title: title || t('confirm', 'Confirm'), message, icon, detail,
            buttons: [
                { style: 'cancel', text: cancelText || t('cancel', 'Cancel'), value: false },
                { style: danger ? 'danger' : 'confirm', text: confirmText || t('confirm', 'Confirm'), value: true },
            ],
        });
    };

    /** Show a message. Resolves once it is closed. */
    window.showAlertModal = function ({ title, message, buttonText, icon } = {}) {
        return openDialog({
            title: title || '', message, icon,
            buttons: [{ style: 'confirm', text: buttonText || 'OK' }],
        });
    };
})();
