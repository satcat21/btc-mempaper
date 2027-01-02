// Shared page state, form widgets and initial page wiring.
// Part 2 of the settings page. Load order matters: these run as classic
// scripts sharing one global scope.

window.currentConfig = {};
let configSchema = {};
let categories = [];
window._currentUser = '';
window._languageToSave = null;

function applyDarkMode(isDarkMode) {
    // Both elements, and not interchangeably. Every rule in the stylesheets is
    // written against body, while color-scheme is only honoured on the root -
    // it is what tells a browser with its own dark mode that this page has
    // already handled the theme, and a stale value there leaves the browser
    // rewriting colours the page just changed.
    document.body.classList.toggle('dark-mode', !!isDarkMode);
    document.documentElement.classList.toggle('dark-mode', !!isDarkMode);
}

function applyDarkModeFromStorage() {
    // Theme is applied server-side via body class — no client-side action needed
}

const isConfigPage = window.location.pathname.includes('/config');

// Privacy: detect whether the configured mempool is a public (non-local) instance
// Returns false (safe) if the user has explicitly marked the instance as private.
function _isPublicMempool() {
    const cfg = window.currentConfig || {};
    // User has explicitly confirmed this instance is private/self-hosted
    if (cfg.mempool_is_private) return false;
    const host = (cfg.mempool_host || '127.0.0.1').trim().toLowerCase();
    if (!host || host === 'localhost') return false;
    // Private IPv4 ranges
    if (host.startsWith('127.') || host.startsWith('10.') || host.startsWith('192.168.')) return false;
    if (/^172\.(1[6-9]|2\d|3[01])\./.test(host)) return false;
    // IPv6 loopback
    if (host === '::1') return false;
    // Anything with a dot that isn't a private IP is public
    return true;
}

// Privacy: show warning when wallet monitoring uses a public mempool instance
// Returns a promise: true = user accepted, false = user declined
async function _showPrivacyWarning() {
    const t = window.translations || {};
    return showConfirmModal({
        title: t.privacy_warning_title || 'Privacy Warning',
        message: (t.privacy_warning_public_mempool || 'You are connected to a public Mempool instance. Querying wallet addresses or extended public keys (XPUB/ZPUB) exposes your entire wallet \u2014 all derived addresses, balances, and transaction history \u2014 to the server operator.')
            + '\n\n' + (t.privacy_warning_recommendation || 'For maximum privacy, use a self-hosted Mempool instance on your local network.'),
        confirmText: t.privacy_warning_accept || 'I understand the risks',
        cancelText: t.privacy_warning_decline || 'Cancel',
        danger: true
    });
}

// Privacy: host-change listener is now inline in the mempool_host field creation.
// This function is kept as a no-op for the setTimeout call in loadConfiguration.
// Pointing wallet monitoring at a different server is a decision about who
// learns which addresses are being watched, so it is never carried over. When
// the host changes, the confirmation that the instance is the user's own is
// withdrawn, and monitoring is switched off with it. Turning it back on goes
// through the warning in the section toggle, so the choice is made again
// against the new host rather than inherited from the old one.
function _initMempoolPrivacyWatch() {
    const hostInput = document.querySelector('[data-config-key="mempool_host"]');
    if (!hostInput) return;

    let knownHost = (hostInput.value || '').trim();

    const onHostSettled = () => {
        const host = (hostInput.value || '').trim();
        if (host === knownHost) return;
        knownHost = host;

        // The confirmation belonged to the previous host.
        const privateBox = document.querySelector('[data-config-key="mempool_is_private"]');
        if (privateBox && privateBox.checked) privateBox.checked = false;
        if (window.currentConfig) window.currentConfig.mempool_is_private = false;

        if (!_isPublicMempool()) return;

        const walletToggle = document.querySelector(
            '.section-toggle-switch[data-toggle-key="show_wallet_balances_block"]');
        const wasOn = walletToggle
            ? walletToggle.classList.contains('enabled')
            : !!(window.currentConfig && window.currentConfig.show_wallet_balances_block);
        if (!wasOn) return;

        if (walletToggle) {
            walletToggle.classList.remove('enabled');
            const section = walletToggle.closest('.config-section');
            if (section) section.classList.add('section-disabled');
        }
        if (window.currentConfig) window.currentConfig.show_wallet_balances_block = false;

        const t = window.translations || {};
        showNotification(
            t.wallet_monitoring_disabled_host_changed
            || 'Wallet monitoring turned off: this Mempool host is not marked as your own. '
             + 'Switch it back on to confirm you want to query your addresses there.',
            'warning');
    };

    hostInput.addEventListener('change', onHostSettled);
    hostInput.addEventListener('blur', onHostSettled);
}

function getSectionToggleKey(categoryId) {
    const toggleMapping = {
        'price_stats': 'show_btc_price_block',
        'countdown': 'show_countdown_block',
        'halving': 'show_halving_block',
        'network_stats': 'show_network_block',
        'difficulty': 'show_difficulty_block',
        'bitaxe_stats': 'show_bitaxe_block',
        'wallet_monitoring': 'show_wallet_balances_block',
        'eink_display': 'e-ink-display-connected',
        'donation': 'show_donation_block',
        'meme_management': 'memes_enabled',
        'nostr': 'nostr_enabled',
    };
    return toggleMapping[categoryId] || null;
}

/** A select whose options can hold HTML, such as a flag. */
function createCustomSelect(field, value) {
    const container = document.createElement('div');
    container.className = 'custom-select-container';
    const trigger = document.createElement('div');
    trigger.className = 'form-select custom-select-trigger';
    trigger.style.cssText = 'cursor: pointer; user-select: none;';
    const list = document.createElement('div');
    list.className = 'custom-select-options';
    list.style.display = 'none';
    const hiddenInput = document.createElement('input');
    hiddenInput.type = 'hidden';
    hiddenInput.value = value;
    container.append(trigger, list, hiddenInput);

    const showOption = (element, { flag, label }) => {
        if (!flag) element.textContent = label;
        else if (flag.includes('<img')) element.innerHTML = `${flag} <span style="margin-left: 8px;">${label}</span>`;
        else element.innerHTML = `<span style="margin-right: 8px;">${flag}</span>${label}`;
    };
    const select = (option) => {
        hiddenInput.value = option.value;
        showOption(trigger, option);
        for (const item of list.children) item.classList.toggle('selected', item.dataset.value === String(option.value));
    };
    const toggle = (open) => {
        list.style.display = open ? 'block' : 'none';
        container.classList.toggle('open', open);
    };

    for (const option of field.options) {
        const item = document.createElement('div');
        item.className = 'custom-select-option';
        item.style.cursor = 'pointer';
        item.dataset.value = option.value;
        showOption(item, option);
        item.addEventListener('click', () => {
            select(option);
            toggle(false);
            hiddenInput.dispatchEvent(new Event('change', { bubbles: true }));
        });
        list.append(item);
    }
    const current = field.options.find(option => option.value === value);
    showOption(trigger, current || field.options[0]);
    if (current) select(current);

    trigger.addEventListener('click', () => toggle(list.style.display !== 'block'));
    document.addEventListener('click', (e) => {
        if (!container.contains(e.target)) toggle(false);
    });

    Object.defineProperty(container, 'value', {
        get: () => hiddenInput.value,
        set: (newValue) => {
            const option = field.options.find(opt => opt.value === newValue);
            if (option) select(option);
        }
    });
    container.addEventListener = (event, handler) => hiddenInput.addEventListener(event, handler);
    container.getValue = () => hiddenInput.value;
    return container;
}

/**
 * A button that opens a form for a new password.
 *
 * save(password) returns what went wrong, or null. `rules` are the
 * {test, label} that the password has to pass, shown as a checklist.
 */
function createPasswordForm(save, rules = []) {
    const t = window.translations || {};
    const box = 'padding:15px; border:1px solid #ddd; border-radius:4px; background:var(--bg-color);';
    const button = 'color:white; border:none; padding:8px 16px; border-radius:4px; cursor:pointer;';
    const container = document.createElement('div');
    container.className = 'password-change-container';
    // The hidden user name is for password managers.
    container.innerHTML = `
        <div class="password-button-wrapper" style="${box} text-align:center;">
            <button type="button" class="form-button" style="${button} background:#F7931A;">${t.change_password || 'Change Password'}</button>
        </div>
        <form class="password-change-form" style="${box} display:none; margin-top:10px;">
            <input type="text" autocomplete="username" aria-hidden="true" style="display:none">
            <input type="password" class="form-input pw-new" placeholder="${t.new_password || 'New Password'}" aria-label="${t.new_password || 'New Password'}" maxlength="128" autocomplete="new-password" style="margin-bottom:6px">
            <div class="pw-strength" style="display:none; margin-bottom:10px"></div>
            <input type="password" class="form-input pw-confirm" placeholder="${t.confirm_password || 'Confirm Password'}" aria-label="${t.confirm_password || 'Confirm Password'}" maxlength="128" autocomplete="new-password" style="margin-bottom:6px">
            <div class="pw-match" style="display:none; font-size:0.82rem; margin-bottom:10px;"></div>
            <div class="password-error" style="display:none; color:red; margin-bottom:10px;"></div>
            <div style="display:flex; gap:10px;">
                <button type="button" class="form-button pw-save-btn" disabled>${t.save || 'Save'}</button>
                <button type="button" class="form-button pw-cancel" style="${button} background:#666;">${t.cancel || 'Cancel'}</button>
            </div>
        </form>`;
    const find = selector => container.querySelector(selector);
    const opener = find('.password-button-wrapper');
    const form = find('form');
    const newInput = find('.pw-new');
    const confirmInput = find('.pw-confirm');
    const checklist = find('.pw-strength');
    const matchHint = find('.pw-match');
    const error = find('.password-error');
    const saveButton = find('.pw-save-btn');

    const refresh = () => {
        const password = newInput.value;
        const matches = password === confirmInput.value;
        error.style.display = 'none';

        checklist.replaceChildren(...rules.map(({ test, label }) => {
            const line = document.createElement('div');
            line.className = test(password) ? 'pw-rule ok' : 'pw-rule';
            line.textContent = label;
            return line;
        }));
        checklist.style.display = password && rules.length ? 'flex' : 'none';

        matchHint.style.display = confirmInput.value ? 'block' : 'none';
        matchHint.style.color = matches ? 'var(--success)' : 'var(--danger)';
        matchHint.textContent = matches
            ? (t.passwords_match || 'Passwords match')
            : (t.passwords_do_not_match || 'Passwords do not match');

        saveButton.disabled = !(password && matches && rules.every(rule => rule.test(password)));
    };
    const toggle = (open) => {
        form.style.display = open ? 'block' : 'none';
        opener.style.display = open ? 'none' : '';
        newInput.value = '';
        confirmInput.value = '';
        refresh();
        if (open) newInput.focus();
    };

    form.addEventListener('submit', e => e.preventDefault());
    newInput.addEventListener('input', refresh);
    confirmInput.addEventListener('input', refresh);
    opener.querySelector('button').addEventListener('click', () => toggle(true));
    find('.pw-cancel').addEventListener('click', () => toggle(false));
    saveButton.addEventListener('click', async () => {
        // Kept at its width while the text is a shorter or longer one.
        saveButton.style.minWidth = `${saveButton.offsetWidth}px`;
        saveButton.disabled = true;
        saveButton.innerHTML = `${t.saving || 'Saving'}<span class="mpa-dots"></span>`;
        const problem = await save(newInput.value);
        saveButton.textContent = t.save || 'Save';
        if (problem) {
            refresh();
            error.textContent = problem;
            error.style.display = 'block';
            return;
        }
        toggle(false);
        showNotification(t.password_changed_successfully || 'Password changed successfully', 'success');
    });
    return container;
}

/** A form group with a title, to which the caller adds its content. */
function createTitledGroup(title, className = '') {
    const section = document.createElement('div');
    section.className = `form-group ${className}`.trim();
    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = title;
    section.appendChild(label);
    return section;
}

/** The parts of an on/off switch with a text beside it. It is on while
 *  switchEl has the class "active", which the caller toggles. */
function createSwitch(className = '') {
    const row = document.createElement('div');
    row.className = `boolean-switch ${className}`.trim();
    const switchEl = document.createElement('div');
    switchEl.className = 'switch';
    const thumb = document.createElement('div');
    thumb.className = 'switch-thumb';
    switchEl.appendChild(thumb);
    const label = document.createElement('span');
    row.append(switchEl, label);
    return { row, switchEl, label };
}

/** An open dialog with a title, to whose content the caller adds the rest. */
function createModal(title, maxWidth) {
    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.style.display = 'flex';
    const content = document.createElement('div');
    content.className = 'modal-content';
    content.style.maxWidth = maxWidth;
    const heading = document.createElement('h3');
    heading.textContent = title;
    content.appendChild(heading);
    modal.appendChild(content);
    return { modal, content };
}

document.addEventListener('DOMContentLoaded', () => {
    applyDarkModeFromStorage();
    loadConfiguration();
});

// Build a URL by appending a filename as a single path segment.
// Filenames are server-supplied (and for synced memes ultimately external), and
// land in src/href attributes; encoding the segment stops a name containing
// '../', '?' or '#' from changing which resource the browser actually requests.
function assetUrl(prefix, filename) {
    return prefix + encodeURIComponent(filename);
}

// Reduce a configured host to the characters legal in host[:port] (including
// brackets for IPv6) before it is interpolated into a URL, so a config value
// cannot smuggle in a path, a query or a different scheme.
function sanitizeHost(host) {
    return String(host ?? '').replace(/[^A-Za-z0-9.\-:[\]]/g, '');
}

// Build a meme/OPSec action button (download, delete, ...).
//
// The handler is attached as a function rather than written into an inline
// onclick attribute with the filename interpolated into it. escapeHtml() does
// not escape single quotes, so a filename like  x');alert(1);//  would leave the
// HTML attribute intact while breaking out of the handler's JS string.
function buildActionButton(iconName, label, extraClass, onClick) {
    const btn = document.createElement('button');
    btn.className = extraClass ? `action-button ${extraClass}` : 'action-button';
    btn.title = label;

    const icon = document.createElement('img');
    icon.src = `/static/icons/${iconName}.svg`;
    icon.alt = label;
    icon.style.cssText = 'width:16px; height:16px; filter:brightness(0) invert(1);';

    btn.appendChild(icon);
    btn.addEventListener('click', onClick);
    return btn;
}

// Populate a meme thumbnail's action row and filename label.
// Built as elements rather than markup, since the filename was chosen by whoever
// named the file.
async function loadConfiguration() {
    try {
        const response = await fetch('/api/config');

        if (response.status === 429) {
            const errorData = await response.json();
            const retryAfter = errorData.retry_after || 60;
            throw new Error(`Rate limit exceeded. Please wait ${retryAfter} seconds.`);
        }

        if (!response.ok) {
            throw new Error(`HTTP ${response.status}: ${response.statusText}`);
        }

        const data = await response.json();

        if (data.error) {
            throw new Error(`Server error: ${data.error}`);
        }

        window.currentConfig = data.config;
        configSchema = data.schema;
        categories = data.categories;
        window.btcHolidays = data.btc_holidays || {};
        // Fee-side colors for the block-height preview, one set per scale, so
        // switching the scale dropdown does not need another request.
        window.blockHeightPreview = data.block_height_preview || {};
        window.mempoolOnionPresets = data.mempool_onion_presets || [];
        window._rebootWindow = data.reboot_window || null;
        window._currentUser = data.current_user || '';

        if (window.currentConfig.color_mode_dark !== undefined) {
            applyDarkMode(window.currentConfig.color_mode_dark);
        }

        renderConfigurationForm();
        // Start tracking unsaved changes after a short delay (let form render settle)
        setTimeout(_initDirtyTracking, 300);
        // Privacy: monitor mempool_host changes and reset mempool_is_private when host changes
        setTimeout(_initMempoolPrivacyWatch, 400);
        setTimeout(_enhanceDisplaySelect, 150);
        setTimeout(_initTorToggleWatch, 160);
        setTimeout(_initTangToggleWatch, 160);
    } catch (error) {
        const failedMessage = window.translations?.failed_to_load_configuration || 'Failed to load configuration';
        showNotification(`${failedMessage}: ${error.message}`, 'error');
    }
}
