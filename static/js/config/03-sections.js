// Settings sections that manage device state: credentials, software
// update, Wi-Fi, display drivers, Tor, SSH access and device control.
// Part 3 of 8, split from config.js. Load order matters:
// these run as classic scripts sharing one global scope.

// ─── Current-user credential fields (injected into General section) ──────────

function createCurrentUserUsernameField() {
    const formGroup = document.createElement('div');
    formGroup.className = 'form-group';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = window.translations?.admin_username || 'Admin Username';
    formGroup.appendChild(label);

    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'form-input';
    input.value = configCurrentUser;
    input.setAttribute('autocomplete', 'one-time-code');
    input.setAttribute('data-1p-ignore', '');
    input.setAttribute('data-lpignore', 'true');
    input.setAttribute('data-form-type', 'other');
    formGroup.appendChild(input);

    // No data-config-key: a username is not a setting. It names an entry in
    // admin_users, so it is renamed through the users API like the password
    // beside it, and the Save button drives that through these hooks - the
    // same arrangement the SSH key list uses.
    const typedName = () => input.value.trim();

    window._usernameIsDirty = () => !!typedName() && typedName() !== configCurrentUser;

    window._usernameSaveHook = async () => {
        const newName = typedName();
        if (!newName || newName === configCurrentUser) return;
        const resp = await fetch(`/api/users/${encodeURIComponent(configCurrentUser)}/rename`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({new_username: newName})
        });
        const result = await resp.json();
        if (!result.success) {
            input.value = configCurrentUser;
            showNotification(result.message || 'Failed to rename user', 'error');
            throw new Error(result.message || 'Failed to rename user');
        }
        configCurrentUser = newName;
    };

    return formGroup;
}

function createCurrentUserPasswordField() {
    const formGroup = document.createElement('div');
    formGroup.className = 'form-group';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = window.translations?.admin_password || 'Admin Password';
    formGroup.appendChild(label);

    const pwInterface = createCurrentUserPasswordInterface();
    formGroup.appendChild(pwInterface);
    return formGroup;
}

function createCurrentUserPasswordInterface() {
    const container = document.createElement('div');
    container.className = 'password-change-container';

    const buttonWrapper = document.createElement('div');
    buttonWrapper.className = 'password-button-wrapper';
    buttonWrapper.style.cssText = 'padding:15px;border:1px solid #ddd;border-radius:4px;background:var(--bg-color);text-align:center;';

    const changeButton = document.createElement('button');
    changeButton.type = 'button';
    changeButton.className = 'form-button';
    changeButton.style.cssText = 'background:#F7931A;color:white;border:none;padding:8px 16px;border-radius:4px;cursor:pointer;';
    changeButton.textContent = window.translations?.change_password || 'Change Password';

    const passwordForm = document.createElement('form');
    passwordForm.className = 'password-change-form';
    passwordForm.style.cssText = 'display:none;margin-top:10px;padding:15px;border:1px solid #ddd;border-radius:4px;background:var(--bg-color);';
    passwordForm.onsubmit = e => e.preventDefault();
    // Hidden username field required by password managers / browser accessibility
    const _hiddenUser2 = document.createElement('input');
    _hiddenUser2.type = 'text'; _hiddenUser2.autocomplete = 'username';
    _hiddenUser2.setAttribute('aria-hidden', 'true'); _hiddenUser2.style.display = 'none';
    passwordForm.appendChild(_hiddenUser2);

    const newPasswordInput = document.createElement('input');
    newPasswordInput.type = 'password';
    newPasswordInput.className = 'form-input';
    newPasswordInput.placeholder = window.translations?.new_password || 'New Password';
    newPasswordInput.maxLength = 128;
    newPasswordInput.autocomplete = 'new-password';
    newPasswordInput.style.marginBottom = '6px';

    // Password strength checklist
    const pwFeedback2 = document.createElement('div');
    pwFeedback2.className = 'pw-strength';
    pwFeedback2.style.marginBottom = '10px';
    const tr2 = window.translations || {};
    const pwRules2 = [
        { re: null,            min: 16, label: tr2.pw_rule_min_length || 'At least 16 characters' },
        { re: /[A-Z]/,         min: 0,  label: tr2.pw_rule_uppercase  || 'Uppercase letter (A–Z)' },
        { re: /[a-z]/,         min: 0,  label: tr2.pw_rule_lowercase  || 'Lowercase letter (a–z)' },
        { re: /[0-9]/,         min: 0,  label: tr2.pw_rule_number     || 'Number (0–9)' },
        { re: /[^A-Za-z0-9]/, min: 0,  label: tr2.pw_rule_special    || 'Special character (!@#…)' },
    ];
    function renderPwStrength2(pw) {
        pwFeedback2.innerHTML = '';
        if (!pw) { pwFeedback2.style.display = 'none'; return; }
        pwRules2.forEach(r => {
            const ok = r.re ? r.re.test(pw) : pw.length >= r.min;
            const el = document.createElement('div');
            el.className = 'pw-rule' + (ok ? ' ok' : '');
            el.textContent = r.label;
            pwFeedback2.appendChild(el);
        });
        pwFeedback2.style.display = 'flex';
    }
    function updateSaveState2() {
        const pw = newPasswordInput.value;
        const conf = confirmPasswordInput.value;
        const allPass = pwRules2.every(r => r.re ? r.re.test(pw) : pw.length >= r.min);
        saveButton.disabled = !(allPass && conf.length > 0 && pw === conf);
    }

    const confirmPasswordInput = document.createElement('input');
    confirmPasswordInput.type = 'password';
    confirmPasswordInput.className = 'form-input';
    confirmPasswordInput.placeholder = window.translations?.confirm_password || 'Confirm Password';
    confirmPasswordInput.maxLength = 128;
    confirmPasswordInput.autocomplete = 'new-password';
    confirmPasswordInput.style.marginBottom = '6px';

    // Live match hint
    const matchHint2 = document.createElement('div');
    matchHint2.style.cssText = 'font-size:0.82rem;margin-bottom:10px;display:none;';
    function updateMatchHint2() {
        const a = newPasswordInput.value, b = confirmPasswordInput.value;
        if (!b) { matchHint2.style.display = 'none'; return; }
        const match = a === b;
        matchHint2.style.display = 'block';
        matchHint2.style.color = match ? 'var(--success)' : 'var(--danger)';
        matchHint2.textContent = match
            ? (window.translations?.passwords_match || 'Passwords match')
            : (window.translations?.passwords_do_not_match || 'Passwords do not match');
    }

    newPasswordInput.addEventListener('input', () => {
        renderPwStrength2(newPasswordInput.value);
        errorMessage.style.display = 'none';
        updateMatchHint2();
        updateSaveState2();
    });
    newPasswordInput.addEventListener('blur', () => {
        if (newPasswordInput.value) renderPwStrength2(newPasswordInput.value);
    });
    confirmPasswordInput.addEventListener('input', () => { updateMatchHint2(); updateSaveState2(); });

    const errorMessage = document.createElement('div');
    errorMessage.className = 'password-error';
    errorMessage.style.cssText = 'color:red;margin-bottom:10px;display:none;';

    const buttonContainer = document.createElement('div');
    buttonContainer.style.cssText = 'display:flex;gap:10px;';

    const saveButton = document.createElement('button');
    saveButton.type = 'button';
    saveButton.className = 'form-button pw-save-btn';
    saveButton.textContent = window.translations?.save || 'Save';
    saveButton.disabled = true;

    const cancelButton = document.createElement('button');
    cancelButton.type = 'button';
    cancelButton.className = 'form-button';
    cancelButton.style.cssText = 'background:#666;color:white;border:none;padding:8px 16px;border-radius:4px;cursor:pointer;';
    cancelButton.textContent = window.translations?.cancel || 'Cancel';

    changeButton.addEventListener('click', () => {
        passwordForm.style.display = 'block';
        buttonWrapper.style.display = 'none';
        saveButton.disabled = true;
        newPasswordInput.focus();
        if (!saveButton._widthSet) {
            requestAnimationFrame(() => {
                const label = saveButton.textContent;
                saveButton.style.visibility = 'hidden';
                saveButton.innerHTML = (window.translations?.saving || 'Saving')
                    + '<span style="display:inline-block;width:1.4em"></span>';
                saveButton.style.minWidth = saveButton.getBoundingClientRect().width + 'px';
                saveButton.textContent = label;
                saveButton.style.visibility = '';
                saveButton._widthSet = true;
            });
        }
    });
    cancelButton.addEventListener('click', () => {
        passwordForm.style.display = 'none';
        buttonWrapper.style.display = '';
        newPasswordInput.value = '';
        confirmPasswordInput.value = '';
        errorMessage.style.display = 'none';
        pwFeedback2.innerHTML = ''; pwFeedback2.style.display = 'none';
        matchHint2.style.display = 'none';
        saveButton.disabled = true;
    });
    saveButton.addEventListener('click', async () => {
        const newPassword = newPasswordInput.value;
        const confirmPassword = confirmPasswordInput.value;
        if (!newPassword || !confirmPassword) {
            errorMessage.textContent = 'Please fill in both password fields';
            errorMessage.style.display = '';
            return;
        }
        if (newPassword !== confirmPassword) {
            errorMessage.textContent = window.translations?.passwords_do_not_match || 'Passwords do not match';
            errorMessage.style.display = '';
            return;
        }
        const failedRules2 = pwRules2.filter(r => !(r.re ? r.re.test(newPassword) : newPassword.length >= r.min));
        if (failedRules2.length > 0) {
            renderPwStrength2(newPassword);
            errorMessage.textContent = window.translations?.password_too_short || 'Password does not meet requirements';
            errorMessage.style.display = '';
            return;
        }
        if (newPassword.length > 128) {
            errorMessage.textContent = window.translations?.password_too_long || 'Password too long (max 128 characters)';
            errorMessage.style.display = '';
            return;
        }
        errorMessage.style.display = 'none';
        saveButton.disabled = true;
        saveButton.innerHTML = `${window.translations?.saving || 'Saving'}<span class="mpa-dots"></span>`;
        try {
            const resp = await fetch(`/api/users/${encodeURIComponent(configCurrentUser)}/password`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({password: newPassword})
            });
            const result = await resp.json();
            if (result.success) {
                cancelButton.click();
                showNotification(window.translations?.password_changed_successfully || 'Password changed successfully', 'success');
            } else {
                errorMessage.textContent = result.message || 'Failed to change password';
                errorMessage.style.display = '';
            }
        } catch (e) {
            errorMessage.textContent = 'Request failed';
            errorMessage.style.display = '';
        } finally {
            saveButton.textContent = window.translations?.save || 'Save';
            updateSaveState2();
        }
    });

    buttonContainer.appendChild(saveButton);
    buttonContainer.appendChild(cancelButton);
    passwordForm.appendChild(newPasswordInput);
    passwordForm.appendChild(pwFeedback2);
    passwordForm.appendChild(confirmPasswordInput);
    passwordForm.appendChild(matchHint2);
    passwordForm.appendChild(errorMessage);
    passwordForm.appendChild(buttonContainer);
    buttonWrapper.appendChild(changeButton);
    container.appendChild(buttonWrapper);
    container.appendChild(passwordForm);
    return container;
}

// ── Software Update Section ──────────────────────────────────────────────

/** Lightweight line-by-line markdown→HTML for release notes. */
function _renderReleaseMarkdown(md) {
    if (!md) return '';
    const lines = md.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').split('\n');
    let html = '';
    let inList = false;
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const hMatch = line.match(/^(#{1,4})\s+(.*)/);
        const liMatch = line.match(/^[-*]\s+(.*)/);
        if (hMatch) {
            if (inList) { html += '</ul>'; inList = false; }
            const lvl = hMatch[1].length;
            html += `<h${lvl}>${_inlineMd(hMatch[2])}</h${lvl}>`;
        } else if (liMatch) {
            if (!inList) { html += '<ul>'; inList = true; }
            html += `<li>${_inlineMd(liMatch[1])}</li>`;
        } else if (line.trim() === '') {
            if (inList) { html += '</ul>'; inList = false; }
        } else {
            if (inList) { html += '</ul>'; inList = false; }
            html += `<p>${_inlineMd(line)}</p>`;
        }
    }
    if (inList) html += '</ul>';
    return html;
}
function _inlineMd(s) {
    return s
        .replace(/`([^`]+)`/g, '<code>$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
        .replace(/\*([^*]+)\*/g, '<em>$1</em>')
        .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
}

// ── WiFi Management Section ──────────────────────────────────────────
function createWifiSection() {
    const t = window.translations || {};
    const section = document.createElement('div');
    section.className = 'form-group wifi-management-section';

    // Header with title
    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = t.wifi_saved_networks || 'Saved Networks';
    section.appendChild(label);

    // Saved networks container
    const savedList = document.createElement('div');
    savedList.id = 'wifi-saved-list';
    savedList.className = 'wifi-saved-list';
    savedList.innerHTML = `<div class="wifi-loading">${t.loading || 'Loading...'}</div>`;
    section.appendChild(savedList);

    // Add network form (collapsed by default)
    const addForm = document.createElement('form');
    addForm.className = 'wifi-add-form';
    addForm.id = 'wifi-add-form';
    addForm.style.display = 'none';
    addForm.onsubmit = e => e.preventDefault();
    addForm.innerHTML = `
        <div class="wifi-add-fields">
            <input type="text" class="form-input" id="wifi-add-ssid" placeholder="${t.wifi_ssid || 'Network name (SSID)'}" />
            <input type="password" class="form-input" id="wifi-add-password" placeholder="${t.wifi_password || 'Password'}" autocomplete="off" />
            <label class="wifi-hidden-label">
                <input type="checkbox" id="wifi-add-hidden" /> ${t.wifi_hidden_network || 'Hidden network'}
            </label>
        </div>
        <div class="wifi-add-actions">
            <button type="button" class="wifi-btn wifi-btn-save" id="wifi-add-save">${t.save || 'Save'}</button>
            <button type="button" class="wifi-btn wifi-btn-cancel" id="wifi-add-cancel">${t.cancel || 'Cancel'}</button>
        </div>
    `;
    section.appendChild(addForm);

    // Action buttons row
    const actions = document.createElement('div');
    actions.className = 'wifi-actions';
    actions.innerHTML = `
        <button type="button" class="wifi-btn wifi-btn-add" id="wifi-btn-add">${t.wifi_add_network || 'Add Network'}</button>
        <button type="button" class="wifi-btn wifi-btn-scan" id="wifi-btn-scan">${t.wifi_scan || 'Scan Nearby'}</button>
    `;
    section.appendChild(actions);

    // Scan results container (hidden by default)
    const scanResults = document.createElement('div');
    scanResults.id = 'wifi-scan-results';
    scanResults.className = 'wifi-scan-results';
    scanResults.style.display = 'none';
    section.appendChild(scanResults);


    // Wire up events after a tick (elements need to be in DOM)
    setTimeout(() => _initWifiEvents(), 0);

    return section;
}

function _initWifiEvents() {
    const t = window.translations || {};

    // Load saved networks
    _loadSavedWifi();

    // Add network button
    document.getElementById('wifi-btn-add')?.addEventListener('click', () => {
        const form = document.getElementById('wifi-add-form');
        form.style.display = form.style.display === 'none' ? 'block' : 'none';
        document.getElementById('wifi-scan-results').style.display = 'none';
        if (form.style.display === 'block') {
            document.getElementById('wifi-add-ssid')?.focus();
        }
    });

    // Cancel add
    document.getElementById('wifi-add-cancel')?.addEventListener('click', () => {
        document.getElementById('wifi-add-form').style.display = 'none';
        document.getElementById('wifi-add-ssid').value = '';
        document.getElementById('wifi-add-password').value = '';
        document.getElementById('wifi-add-hidden').checked = false;
    });

    // Save new network
    document.getElementById('wifi-add-save')?.addEventListener('click', () => _addWifi());

    // Scan button
    document.getElementById('wifi-btn-scan')?.addEventListener('click', () => _scanWifi());
}

// Track the server-side preferred UUID and the client-side pending selection
let _wifiServerPreferredUuid = null;
let _wifiPendingPreferredUuid = null;

function _loadSavedWifi() {
    const t = window.translations || {};
    const list = document.getElementById('wifi-saved-list');
    if (!list) return;

    list.innerHTML = `<div class="wifi-loading">${t.loading || 'Loading...'}</div>`;

    fetch('/api/wifi/saved', { credentials: 'same-origin' })
        .then(r => r.json())
        .then(data => {
            if (!data.success) {
                list.innerHTML = `<div class="wifi-empty">${data.error || 'Failed to load'}</div>`;
                return;
            }
            if (!data.connections || data.connections.length === 0) {
                list.innerHTML = `<div class="wifi-empty">${t.wifi_no_saved || 'No saved WiFi networks'}</div>`;
                return;
            }

            // Determine server-side preferred
            const serverPreferred = data.connections.find(c => c.priority > 0);
            _wifiServerPreferredUuid = serverPreferred ? serverPreferred.uuid : null;
            // Initialize pending to server state if not already changed by user
            if (_wifiPendingPreferredUuid === null) {
                _wifiPendingPreferredUuid = _wifiServerPreferredUuid;
            }

            list.innerHTML = '';
            data.connections.forEach(conn => {
                const row = document.createElement('div');
                row.className = 'wifi-saved-row' + (conn.active ? ' wifi-active' : '');
                row.dataset.uuid = conn.uuid;

                const isPending = conn.uuid === _wifiPendingPreferredUuid;

                const savedSecurityIcon = `<span class="wifi-security-icon ${conn.open ? 'wifi-security-icon--open' : 'wifi-security-icon--secured'}" title="${conn.open ? (t.wifi_open || 'Open') : (t.wifi_secured || 'Secured')}"></span>`;

                row.innerHTML = `
                    <div class="wifi-row-info">
                        <button type="button" class="wifi-btn-icon wifi-btn-prefer${isPending ? ' wifi-prefer-active' : ''}" title="${t.wifi_set_preferred || 'Set as preferred'}">★</button>
                        <span class="wifi-ssid">${savedSecurityIcon}${_escHtml(conn.ssid)}</span>
                        ${conn.active ? `<span class="wifi-badge wifi-badge-connected">${t.wifi_connected || 'Connected'}</span>` : ''}
                        ${isPending ? `<span class="wifi-badge wifi-badge-preferred">${t.wifi_preferred || 'Preferred'}</span>` : ''}
                    </div>
                    <div class="wifi-row-actions">
                        ${!conn.active ? `<button type="button" class="wifi-btn-icon wifi-btn-delete" title="${t.delete || 'Delete'}">✕</button>` : ''}
                    </div>
                `;

                // Star click — toggle preferred (client-side only)
                row.querySelector('.wifi-btn-prefer').addEventListener('click', (e) => {
                    e.stopPropagation();
                    // Toggle: if already preferred, unset; otherwise set this one
                    _wifiPendingPreferredUuid = (_wifiPendingPreferredUuid === conn.uuid) ? null : conn.uuid;
                    _renderWifiPreferredState();
                    _updateWifiSaveButton();
                });

                // Delete
                row.querySelector('.wifi-btn-delete')?.addEventListener('click', (e) => {
                    e.stopPropagation();
                    _deleteWifi(conn.uuid);
                });

                list.appendChild(row);
            });

            _updateWifiSaveButton();
        })
        .catch(() => {
            list.innerHTML = `<div class="wifi-empty">${t.wifi_not_available || 'WiFi management not available on this device'}</div>`;
        });
}

function _renderWifiPreferredState() {
    const t = window.translations || {};
    const list = document.getElementById('wifi-saved-list');
    if (!list) return;

    list.querySelectorAll('.wifi-saved-row').forEach(row => {
        const uuid = row.dataset.uuid;
        const isPending = uuid === _wifiPendingPreferredUuid;
        const star = row.querySelector('.wifi-btn-prefer');
        if (star) star.classList.toggle('wifi-prefer-active', isPending);

        // Update or add/remove preferred badge
        const info = row.querySelector('.wifi-row-info');
        let badge = info.querySelector('.wifi-badge-preferred');
        if (isPending && !badge) {
            badge = document.createElement('span');
            badge.className = 'wifi-badge wifi-badge-preferred';
            badge.textContent = t.wifi_preferred || 'Preferred';
            info.appendChild(badge);
        } else if (!isPending && badge) {
            badge.remove();
        }
    });
}

function _updateWifiSaveButton() {
    const t = window.translations || {};
    let saveBtn = document.getElementById('wifi-save-preferred');
    const changed = _wifiPendingPreferredUuid !== _wifiServerPreferredUuid;

    if (changed && !saveBtn) {
        // Create save button
        saveBtn = document.createElement('button');
        saveBtn.type = 'button';
        saveBtn.id = 'wifi-save-preferred';
        saveBtn.className = 'wifi-btn wifi-btn-save';
        saveBtn.textContent = t.save || 'Save';
        saveBtn.addEventListener('click', () => _saveWifiPreferred());
        // Insert after the saved list
        const list = document.getElementById('wifi-saved-list');
        if (list) list.after(saveBtn);
    } else if (!changed && saveBtn) {
        saveBtn.remove();
    }
}

function _saveWifiPreferred() {
    const t = window.translations || {};
    const saveBtn = document.getElementById('wifi-save-preferred');
    if (saveBtn) saveBtn.disabled = true;

    // Reset all priorities to 0, then set the pending one to 100
    fetch('/api/wifi/saved', { credentials: 'same-origin' })
        .then(r => r.json())
        .then(data => {
            if (!data.success) return;
            const resets = data.connections
                .filter(c => c.priority > 0 && c.uuid !== _wifiPendingPreferredUuid)
                .map(c => fetch('/api/wifi/priority', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ uuid: c.uuid, priority: 0 }),
                }));
            return Promise.all(resets);
        })
        .then(() => {
            if (_wifiPendingPreferredUuid) {
                return fetch('/api/wifi/priority', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ uuid: _wifiPendingPreferredUuid, priority: 100 }),
                }).then(r => r.json());
            }
            return { success: true };
        })
        .then(data => {
            if (data.success) {
                _wifiServerPreferredUuid = _wifiPendingPreferredUuid;
                _updateWifiSaveButton();
                showNotification(
                    t.wifi_preferred_saved || 'Preferred WiFi saved. Change takes effect on next reboot.',
                    'success'
                );
            } else {
                _wifiModal({ title: data.error || 'Failed to save preferred', confirmText: 'OK' });
                if (saveBtn) saveBtn.disabled = false;
            }
        });
}

function _wifiModal({ title, message, inputType, inputPlaceholder, confirmText, cancelText, danger }) {
    return new Promise((resolve) => {
        const t = window.translations || {};
        const overlay = document.createElement('div');
        overlay.className = 'confirm-modal-overlay';

        const dialog = document.createElement('div');
        dialog.className = 'confirm-modal-dialog';

        let html = `<h3 class="confirm-modal-title">${title}</h3>`;
        if (message) html += `<p class="confirm-modal-message">${message}</p>`;
        if (inputType) {
            html += `<input type="${inputType}" class="form-input wifi-modal-input" placeholder="${inputPlaceholder || ''}" style="margin-bottom: 20px; width: 100%; box-sizing: border-box;" />`;
        }
        html += `<div class="confirm-modal-buttons">
            <button type="button" class="confirm-modal-btn cancel">${cancelText || t.cancel || 'Cancel'}</button>
            <button type="button" class="confirm-modal-btn ${danger ? 'danger' : 'confirm'}">${confirmText || 'OK'}</button>
        </div>`;
        dialog.innerHTML = html;
        overlay.appendChild(dialog);
        document.body.appendChild(overlay);

        requestAnimationFrame(() => overlay.classList.add('visible'));

        const input = dialog.querySelector('.wifi-modal-input');
        if (input) input.focus();

        const close = (value) => {
            overlay.classList.remove('visible');
            setTimeout(() => overlay.remove(), 200);
            resolve(value);
        };

        dialog.querySelector('.confirm-modal-btn.cancel').addEventListener('click', () => close(null));
        dialog.querySelector('.confirm-modal-btn.confirm, .confirm-modal-btn.danger').addEventListener('click', () => {
            close(input ? input.value : true);
        });
        overlay.addEventListener('click', (e) => { if (e.target === overlay) close(null); });
        if (input) input.addEventListener('keydown', (e) => { if (e.key === 'Enter') close(input.value); });
    });
}

function _deleteWifi(uuid) {
    const t = window.translations || {};
    _wifiModal({
        title: t.wifi_delete_confirm || 'Delete this network?',
        confirmText: t.delete || 'Delete',
        cancelText: t.cancel || 'Cancel',
        danger: true,
    }).then(confirmed => {
        if (!confirmed) return;
        fetch(`/api/wifi/saved/${uuid}`, { method: 'DELETE', credentials: 'same-origin' })
            .then(r => r.json())
            .then(data => {
                if (data.success) _loadSavedWifi();
                else _wifiModal({ title: data.error || 'Delete failed', confirmText: 'OK' });
            });
    });
}


function _addWifi(ssid, password, hidden) {
    const t = window.translations || {};
    ssid = ssid || document.getElementById('wifi-add-ssid')?.value.trim();
    password = password || document.getElementById('wifi-add-password')?.value;
    hidden = hidden ?? document.getElementById('wifi-add-hidden')?.checked;

    if (!ssid) return;

    fetch('/api/wifi/add', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ssid, password, hidden }),
    })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                document.getElementById('wifi-add-form').style.display = 'none';
                document.getElementById('wifi-add-ssid').value = '';
                document.getElementById('wifi-add-password').value = '';
                document.getElementById('wifi-add-hidden').checked = false;
                _loadSavedWifi();
            } else {
                _wifiModal({ title: data.error || t.wifi_add_failed || 'Failed to add network', confirmText: 'OK' });
            }
        });
}

function _scanWifi() {
    const t = window.translations || {};
    const container = document.getElementById('wifi-scan-results');
    if (!container) return;

    document.getElementById('wifi-add-form').style.display = 'none';
    container.style.display = 'block';
    container.innerHTML = `<div class="wifi-loading">${t.wifi_scanning || 'Scanning...'}</div>`;

    fetch('/api/wifi/scan', { credentials: 'same-origin' })
        .then(r => r.json())
        .then(data => {
            if (!data.success) {
                container.innerHTML = `<div class="wifi-empty">${data.error || 'Scan failed'}</div>`;
                return;
            }
            if (!data.networks || data.networks.length === 0) {
                container.innerHTML = `<div class="wifi-empty">${t.wifi_no_networks || 'No networks found'}</div>`;
                return;
            }

            let html = `<div class="wifi-scan-header">${t.wifi_nearby_networks || 'Nearby Networks'}</div>`;
            data.networks.forEach(net => {
                const signalBars = net.signal >= 70 ? '▂▄▆█' : net.signal >= 50 ? '▂▄▆' : net.signal >= 30 ? '▂▄' : '▂';
                const savedLabel = net.saved ? ` <span class="wifi-badge wifi-badge-saved">${t.wifi_saved || 'Saved'}</span>` : '';
                const connectedLabel = net.in_use ? ` <span class="wifi-badge wifi-badge-connected">${t.wifi_connected || 'Connected'}</span>` : '';
                const securityIcon = `<span class="wifi-security-icon ${net.open ? 'wifi-security-icon--open' : 'wifi-security-icon--secured'}" title="${net.open ? (t.wifi_open || 'Open') : (t.wifi_secured || 'Secured')}"></span>`;

                html += `
                    <div class="wifi-scan-row${net.saved ? ' wifi-scan-saved' : ''}" data-ssid="${_escHtml(net.ssid)}" data-open="${net.open}">
                        <div class="wifi-row-info">
                            <span class="wifi-ssid">${securityIcon}${_escHtml(net.ssid)}</span>
                            ${connectedLabel}${savedLabel}
                        </div>
                        <div class="wifi-row-actions">
                            <span class="wifi-signal" title="${net.signal}%">${signalBars}</span>
                            ${(!net.saved && !net.in_use) ? `<button type="button" class="wifi-btn wifi-btn-add-scan">+ ${t.wifi_add_short || 'Add'}</button>` : ''}
                        </div>
                    </div>
                `;
            });
            container.innerHTML = html;

            // Wire add buttons for scanned networks
            container.querySelectorAll('.wifi-btn-add-scan').forEach(btn => {
                btn.addEventListener('click', (e) => {
                    const row = e.target.closest('.wifi-scan-row');
                    const ssid = row.dataset.ssid;
                    const isOpen = row.dataset.open === 'true';
                    if (isOpen) {
                        _addWifi(ssid, '', false);
                    } else {
                        _wifiModal({
                            title: `${t.wifi_enter_password || 'Enter password for'} "${ssid}"`,
                            inputType: 'password',
                            inputPlaceholder: t.wifi_password || 'Password',
                            confirmText: t.wifi_add_short || 'Add',
                        }).then(pw => {
                            if (pw !== null && pw !== '') _addWifi(ssid, pw, false);
                        });
                    }
                });
            });
        })
        .catch(() => {
            container.innerHTML = `<div class="wifi-empty">${t.wifi_scan_failed || 'Scan failed'}</div>`;
        });
}

function _escHtml(s) {
    const d = document.createElement('div');
    d.textContent = s;
    return d.innerHTML;
}

function createSoftwareUpdateSection() {
    const formGroup = document.createElement('div');
    formGroup.className = 'form-group software-update-section';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = window.translations?.software_update || 'Software Update';
    formGroup.appendChild(label);

    const wrapper = document.createElement('div');
    wrapper.className = 'update-wrapper';

    // Current version display
    const versionRow = document.createElement('div');
    versionRow.className = 'update-version-row';
    // Repo link next to the version it describes; Check for Updates at the far
    // end. Both are secondary and styled alike — see the CSS note. The previous
    // order put a filled accent button immediately after the version number,
    // where it read as the thing to press.
    versionRow.innerHTML = `
        <span class="update-version-label">${window.translations?.current_version || 'Current version'}:</span>
        <span class="update-version-value loading" id="update-current-version"></span>
        <a href="#" target="_blank" rel="noopener" class="update-github-link" id="update-repo-link" style="display:none">View on GitHub</a>
        <button type="button" class="check-updates-btn" id="check-updates-btn">${window.translations?.check_for_updates || 'Check for Updates'}</button>
    `;
    wrapper.appendChild(versionRow);

    // Release selector row
    const selectorRow = document.createElement('div');
    selectorRow.className = 'update-selector-row';

    const releaseLabel = document.createElement('label');
    releaseLabel.htmlFor = 'update-release-select';
    releaseLabel.textContent = window.translations?.select_version || 'Select version';
    releaseLabel.className = 'sr-only';
    selectorRow.appendChild(releaseLabel);

    const select = document.createElement('select');
    select.className = 'form-select update-release-select';
    select.id = 'update-release-select';
    const loadingOpt = document.createElement('option');
    loadingOpt.textContent = window.translations?.loading_releases || 'Loading releases...';
    loadingOpt.disabled = true;
    loadingOpt.selected = true;
    select.appendChild(loadingOpt);

    // "Install", not "Update": the dropdown beside it can select any release,
    // including an older one, so "Update" described only one of the things
    // pressing it does.
    const updateBtn = document.createElement('button');
    updateBtn.type = 'button';
    updateBtn.className = 'update-install-btn';
    updateBtn.textContent = window.translations?.install_now || 'Install';
    updateBtn.disabled = true;

    // A <select> cannot hold an animated element, so the spinner sits over its
    // left edge, beside the "Loading releases..." text, while the wrap is
    // marked .loading.
    const selectWrap = document.createElement('div');
    selectWrap.className = 'update-select-wrap';
    const selectSpinner = document.createElement('span');
    selectSpinner.className = 'update-loading-spinner';
    selectSpinner.setAttribute('aria-hidden', 'true');
    selectWrap.appendChild(selectSpinner);
    selectWrap.appendChild(select);

    selectorRow.appendChild(selectWrap);
    selectorRow.appendChild(updateBtn);
    wrapper.appendChild(selectorRow);

    // Release notes area (collapsed by default)
    const notesContainer = document.createElement('div');
    notesContainer.className = 'update-release-notes';
    notesContainer.id = 'update-release-notes';
    notesContainer.style.display = 'none';
    wrapper.appendChild(notesContainer);

    // SSH fallback info (hidden by default, shown on failure)
    const sshInfo = document.createElement('div');
    sshInfo.className = 'update-ssh-info';
    sshInfo.id = 'update-ssh-info';
    sshInfo.style.display = 'none';
    sshInfo.innerHTML = `
        <div class="form-info-box">
            <strong>${window.translations?.manual_update || 'Manual Update via SSH'}:</strong><br>
            <code class="info-copyable">ssh pi@mempaper.local</code><br>
            <code class="info-copyable">cd ~/btc-mempaper</code><br>
            <code class="info-copyable">git fetch --tags && git checkout &lt;tag&gt;</code><br>
            <code class="info-copyable">.venv/bin/pip install -r requirements.txt --quiet</code><br>
            <code class="info-copyable">sudo systemctl restart mempaper.service</code>
        </div>
    `;
    wrapper.appendChild(sshInfo);

    formGroup.appendChild(wrapper);

    // Show release notes when selection changes
    select.addEventListener('change', () => {
        _syncInstallButton(select, updateBtn);
        const selectedOpt = select.options[select.selectedIndex];
        const body = selectedOpt?.dataset?.body;
        if (body) {
            notesContainer.innerHTML = _renderReleaseMarkdown(body);
            notesContainer.style.display = '';
        } else {
            notesContainer.style.display = 'none';
        }
    });

    // Install button click handler
    _registerUpdateLockable(updateBtn, () => _syncInstallButton(select, updateBtn));
    updateBtn.addEventListener('click', async () => {
        const selectedTag = select.value;
        if (!selectedTag) return;

        const selectedName = select.options[select.selectedIndex]?.textContent || selectedTag;
        const confirmed = await showConfirmModal({
            title: window.translations?.confirm_update || 'Install update',
            message: selectedName,
            confirmText: window.translations?.install_now || 'Install',
            cancelText: window.translations?.cancel || 'Cancel',
            icon: '/static/icons/update.svg'
        });
        if (!confirmed) return;

        _performUpdate(selectedTag, updateBtn);
    });

    // Fetch data on creation (pass versionEl directly since formGroup isn't in DOM yet)
    const versionEl = versionRow.querySelector('.update-version-value');
    _loadUpdateData(select, updateBtn, versionEl, notesContainer);

    // "Check for Updates" button — re-fetches releases
    const checkBtn = versionRow.querySelector('#check-updates-btn');
    _registerUpdateLockable(checkBtn);
    checkBtn.addEventListener('click', async () => {
        checkBtn.disabled = true;
        checkBtn.classList.add('checking');
        select.innerHTML = '';
        const opt = document.createElement('option');
        opt.disabled = true;
        opt.selected = true;
        opt.textContent = window.translations?.loading_releases || 'Loading releases...';
        select.appendChild(opt);
        updateBtn.disabled = true;
        notesContainer.style.display = 'none';
        await _loadUpdateData(select, updateBtn, versionEl, notesContainer, true);
        checkBtn.disabled = false;
        checkBtn.classList.remove('checking');
    });

    return formGroup;
}

// Whether pressing Install would change anything, and saying so before it is
// pressed. Selecting the release already running and installing it is a
// twenty-minute no-op that ends with a service restart — the button now reports
// that state instead of accepting it. The installed tag rides on the select
// element rather than a module variable so that a re-check refreshes both
// together and neither can go stale against the other.
function _syncInstallButton(selectEl, btn) {
    const t = window.translations || {};
    const opt = selectEl.options[selectEl.selectedIndex];
    const selected = selectEl.value;
    const installed = selectEl.dataset.installedTag || '';
    // The placeholder options ("Loading releases…", "No releases found") are
    // disabled and carry no tag; nothing is installable while one is showing.
    const nothingSelected = !selected || !opt || opt.disabled;
    const alreadyInstalled = !!selected && selected === installed;

    btn.disabled = nothingSelected || alreadyInstalled;
    btn.title = alreadyInstalled
        ? (t.already_installed || '{version} is already installed.')
              .replace('{version}', selected)
        : '';
    if (_updateLocked) {
        btn.disabled = true;
        btn.title = _updateLockTooltip();
    }
}

// A response read as JSON, or an error that says what came back instead. A
// proxy timeout or a restarting service answers with an HTML page, and the
// bare SyntaxError from .json() said nothing about which.
async function _fetchUpdateJson(url) {
    const resp = await fetch(url, { cache: 'no-store' });
    try {
        return await resp.json();
    } catch (_) {
        throw new Error(`HTTP ${resp.status}`);
    }
}

function _setUpdateLoading(el, on) {
    el?.classList.toggle('loading', !!on);
}

async function _loadUpdateData(selectEl, updateBtn, versionEl, notesContainer, refresh = false) {
    // The installed version comes with the page where the server had it ready.
    // The release list is the one from the last check, unless `refresh` asks
    // for a new one, which goes over the network and takes seconds. Each shows
    // as soon as it is known, and fails on its own.
    const selectWrap = selectEl.closest('.update-select-wrap');
    const ready = refresh ? null : window.installedVersion;
    _setUpdateLoading(versionEl, !ready);
    _setUpdateLoading(selectWrap, true);
    if (versionEl) versionEl.textContent = '';

    const versionPromise = ready
        ? Promise.resolve({ success: true, current_tag: ready.tag, current_commit: ready.commit })
        : _fetchUpdateJson('/api/update/current')
            .catch(err => ({ success: false, message: err.message }));
    const releasesPromise = _fetchUpdateJson('/api/update/releases' + (refresh ? '?refresh=1' : ''));

    const versionData = await versionPromise;
    _setUpdateLoading(versionEl, false);
    if (versionEl) {
        if (versionData.success) {
            const tag = versionData.current_tag;
            const commit = versionData.current_commit;
            versionEl.textContent = tag ? `${tag} (${commit})` : commit;
            versionEl.title = '';
        } else {
            console.error('Failed to load current version:', versionData.message);
            versionEl.textContent = window.translations?.version_unknown || 'unknown';
            versionEl.title = versionData.message || '';
        }
    }
    // Recorded before the dropdown is filled, so the first _syncInstallButton
    // below already knows what is running. A checkout that is not exactly on
    // a tag leaves this empty, which correctly means "nothing matches" and
    // keeps every release installable.
    selectEl.dataset.installedTag = (versionData.success && versionData.current_tag) || '';

    try {
        const releasesData = await releasesPromise;
        _renderReleases(releasesData, versionData, selectEl, updateBtn, notesContainer, refresh);
        if (refresh && releasesData.offline) {
            showNotification(window.translations?.releases_load_failed || 'Failed to load releases', 'error');
        }
        // Not awaited: the list on screen is usable while the next one loads.
        if (releasesData.stale) {
            _refreshReleases(releasesData, versionData, selectEl, updateBtn, notesContainer);
        }
    } catch (err) {
        console.error('Failed to load releases:', err);
        _setUpdateSelectMessage(selectEl,
            (window.translations?.releases_load_failed || 'Failed to load releases') + ': ' + err.message);
    } finally {
        _setUpdateLoading(selectWrap, false);
    }
}

// Ask the remote for a newer list and swap it in if it differs. What the user
// has selected meanwhile stays selected, and a failure leaves the list shown.
async function _refreshReleases(shown, versionData, selectEl, updateBtn, notesContainer) {
    try {
        const fresh = await _fetchUpdateJson('/api/update/releases?refresh=1');
        if (!fresh.success || fresh.offline) return;
        if (JSON.stringify(fresh.releases) === JSON.stringify(shown.releases)) return;
        const picked = selectEl.selectedIndex > 0 ? selectEl.value : null;
        _renderReleases(fresh, versionData, selectEl, updateBtn, notesContainer);
        if (picked && [...selectEl.options].some(o => o.value === picked)) {
            selectEl.value = picked;
            selectEl.dispatchEvent(new Event('change'));
        }
    } catch (err) {
        console.error('Failed to refresh releases:', err);
    }
}

// The closed select is bold and orange while it shows a new uninstalled release.
function _styleReleaseSelect(event) {
    const selectEl = event.currentTarget;
    const isNew = selectEl.options[selectEl.selectedIndex]?.dataset?.isNew === '1';
    selectEl.style.fontWeight = isNew ? 'bold' : '';
    selectEl.style.color = isNew ? '#f7931a' : '';
}

// Without a color of its own, an open dropdown shows each option's.
function _clearReleaseSelectColor(event) {
    event.currentTarget.style.color = '';
}

// The release last announced, so that showing a list again does not repeat it.
let _announcedUpdateTag = null;

function _renderReleases(releasesData, versionData, selectEl, updateBtn, notesContainer, announce = false) {
    // Update repo link dynamically
    if (releasesData.success && releasesData.repo_url) {
        const repoLink = document.getElementById('update-repo-link');
        if (repoLink) {
            // The server knows where its own release list lives, and on a
            // host that keeps none there is no such page at all - neither of
            // which can be worked out here from a platform's name.
            repoLink.href = releasesData.releases_url || releasesData.repo_url;
            repoLink.textContent = (window.translations?.view_on_platform || 'View on {platform}').replace('{platform}', releasesData.platform || 'GitHub');
            repoLink.style.display = '';
        }
    }

    // Populate release dropdown
    if (releasesData.success && releasesData.releases.length > 0) {
        selectEl.innerHTML = '';
        const releases = releasesData.releases.filter(r => !r.draft);

        const latestTag = releases[0]?.tag;
        const hasUpdate = versionData.success && latestTag && versionData.current_tag !== latestTag;

        const latestLabel = window.translations?.latest_release_label || 'latest release';

        releases.forEach((rel, i) => {
            const opt = document.createElement('option');
            opt.value = rel.tag;
            const date = rel.published_at ? new Date(rel.published_at).toLocaleDateString() : '';
            const pre = rel.prerelease ? ' (pre-release)' : '';
            const isLatest = i === 0;
            const isCurrent = versionData.success && versionData.current_tag === rel.tag;
            const latestSuffix = isLatest ? ` (${latestLabel})` : '';
            opt.textContent = `${rel.name || rel.tag}${pre}${latestSuffix} — ${date}`;
            // Bold + orange for newest uninstalled release; bold only for current installed
            if (isLatest && hasUpdate) {
                opt.style.fontWeight = 'bold';
                opt.style.color = '#f7931a';
            } else if (isCurrent) {
                opt.style.fontWeight = 'bold';
            }
            opt.dataset.body = rel.body || '';
            opt.dataset.isNew = (isLatest && hasUpdate) ? '1' : '';
            if (i === 0) opt.selected = true;
            selectEl.appendChild(opt);
        });

        // Adding a listener that is already there does nothing.
        selectEl.addEventListener('change', _styleReleaseSelect);
        selectEl.addEventListener('blur', _styleReleaseSelect);
        selectEl.addEventListener('focus', _clearReleaseSelectColor);
        _styleReleaseSelect({ currentTarget: selectEl });

        _syncInstallButton(selectEl, updateBtn);

        // Show notes for first release
        if (releases[0]?.body && notesContainer) {
            notesContainer.innerHTML = _renderReleaseMarkdown(releases[0].body);
            notesContainer.style.display = '';
        }

        // Show update indicator on nav pill
        _showUpdateNavIndicator(hasUpdate, latestTag);

        // Toast notification when a new update is available
        if (hasUpdate && (announce || latestTag !== _announcedUpdateTag)) {
            _announcedUpdateTag = latestTag;
            const t = window.translations || {};
            const msg = (t.update_available_hint || 'Update {version} available').replace('{version}', latestTag);
            const updateIcon = _mpaSvgIcon(
                'M240-120v-80l40-40H160q-33 0-56.5-23.5T80-320v-440q0-33 23.5-56.5T160-840h320v80H160v440h640v-120h80v120q0 33-23.5 56.5T800-240H680l40 40v80H240Zm360-240L400-560l56-56 104 103v-327h80v327l104-103 56 56-200 200Z',
                'currentColor', 16, 'margin-right:4px;'
            );
            _buildLiveToast(
                [updateIcon, ' ' + (t.software_update || 'Software Update')],
                [msg],
                '#F7931A',
                8000
            );
        }
    } else if (releasesData.success) {
        _setUpdateSelectMessage(selectEl, window.translations?.no_releases_found || 'No releases found');
    } else {
        _setUpdateSelectMessage(selectEl,
            (window.translations?.releases_load_failed || 'Failed to load releases')
            + (releasesData.message ? ': ' + releasesData.message : ''));
    }
}

function _setUpdateSelectMessage(selectEl, text) {
    selectEl.innerHTML = '';
    const opt = document.createElement('option');
    opt.disabled = true;
    opt.selected = true;
    opt.textContent = text;
    selectEl.appendChild(opt);
}

// ── A running update: button lock and minimize-to-toast ─────────────────
//
// Only one update may run at a time, and the page stays usable while it does.
// Every control that would start another update, or restart/reboot the device
// underneath the running one, registers here; while an update runs they are
// disabled with a tooltip saying why. `restore` puts a button back the way its
// own logic would have left it (the Install button depends on the selection).
const _updateLockables = [];
let _updateLocked = false;
let _updateLockOwner = null;

function _updateLockTooltip() {
    return window.translations?.update_running_tooltip || 'Update running - please wait until it finishes';
}

function _applyUpdateLock(entry) {
    const { btn } = entry;
    if (btn === _updateLockOwner) return;
    entry.title = btn.getAttribute('title');
    btn.disabled = true;
    btn.title = _updateLockTooltip();
}

// A page opened or reloaded while an update is installing has no run of its own
// to lock for, so ask the server. Checked once, when the first control
// registers, and polled until the update ends - at which point the controls
// come back. A failed poll (the service restarts mid-update) changes nothing.
let _updateLockSynced = false;
function _syncUpdateLockFromServer() {
    if (_updateLockSynced) return;
    _updateLockSynced = true;
    const check = async () => {
        try {
            const r = await fetch('/api/health', { cache: 'no-store' });
            const d = r.ok ? await r.json() : null;
            if (!d) return setTimeout(check, 5000);
            if (d.update_running) {
                if (!_updateLocked) { _updateLockFromServer = true; _lockForUpdate(null); }
                setTimeout(check, 5000);
            } else if (_updateLocked && !_updateLockOwner && _updateLockFromServer) {
                _updateLockFromServer = false;
                _unlockAfterUpdate();
            }
        } catch (_) {
            setTimeout(check, 5000);
        }
    };
    check();
}
let _updateLockFromServer = false;

function _registerUpdateLockable(btn, restore) {
    const entry = { btn, restore, title: null };
    _updateLockables.push(entry);
    if (_updateLocked) _applyUpdateLock(entry);
    _syncUpdateLockFromServer();
    return btn;
}

function _lockForUpdate(ownerBtn) {
    _updateLocked = true;
    _updateLockOwner = ownerBtn || null;
    _updateLockables.forEach(_applyUpdateLock);
}

function _unlockAfterUpdate() {
    if (!_updateLocked) return;
    _updateLocked = false;
    _updateLockOwner = null;
    _updateLockables.forEach(entry => {
        if (entry.title) entry.btn.setAttribute('title', entry.title);
        else entry.btn.removeAttribute('title');
        if (entry.restore) entry.restore();
        else entry.btn.disabled = false;
    });
}

// Gives an update modal a corner X that minimizes it into a single toast
// instead of closing it. The run carries on; report() rewrites the toast in
// place (like the new-block toast filling in its mining data) rather than
// stacking a new one per step. Clicking the toast reopens the modal. Once the
// run has ended, X closes the modal for good.
function _createMinimizable(overlay, dialog, iconName, titleText) {
    const toastTitle = [_toastIcon(iconName), ' ' + titleText];
    let toast = null;
    let minimized = false;
    let finished = false;
    let last = { body: '', color: '#f7931a' };

    function setScrollLock(on) {
        if (on) {
            document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
            document.body.classList.add('modal-open');
        } else {
            document.body.classList.remove('modal-open');
            const y = document.documentElement.style.getPropertyValue('--scroll-y');
            document.documentElement.style.removeProperty('--scroll-y');
            window.scrollTo(0, parseInt(y || '0') * -1);
        }
    }

    function showToast(dismissMs) {
        if (toast && toast.isConnected) {
            toast.update(null, [last.body], last.color, dismissMs);
        } else {
            toast = _buildLiveToast(toastTitle, [last.body], last.color, dismissMs ?? 0, restore);
        }
    }

    function minimize() {
        if (minimized) return;
        minimized = true;
        overlay.style.display = 'none';
        setScrollLock(false);
        showToast(finished ? 8000 : 0);
    }

    function restore() {
        if (!minimized) return;
        minimized = false;
        overlay.style.display = '';
        setScrollLock(true);
        if (toast) toast.closeToast();
    }

    function close() {
        overlay.classList.remove('visible');
        overlay.addEventListener('transitionend', () => overlay.remove(), { once: true });
        setTimeout(() => { if (overlay.parentNode) overlay.remove(); }, 350);
        if (!minimized) setScrollLock(false);
        minimized = false;
        if (toast) toast.closeToast();
    }

    // Progress only touches a toast the user still has; one they dismissed
    // stays dismissed until the run ends, when the outcome is worth a reappearance.
    function report(body, opts = {}) {
        last = { body, color: opts.color || last.color };
        if (!minimized) return;
        if (!opts.terminal && !(toast && toast.isConnected)) return;
        showToast(opts.terminal ? (opts.dismissMs ?? 0) : undefined);
    }

    addModalCloseButton(dialog, () => (finished ? close() : minimize()));

    return {
        close,
        report,
        succeed(body) { finished = true; report(body, { color: '#22c55e', terminal: true, dismissMs: 8000 }); },
        fail(body)    { finished = true; report(body, { color: '#ef4444', terminal: true, dismissMs: 0 }); },
    };
}

async function _performUpdate(tag, updateBtn) {
    updateBtn.disabled = true;
    updateBtn.textContent = window.translations?.updating || 'Updating...';

    const socket = window.configSocket;
    if (!socket) {
        showNotification('Error: no socket connection', 'error', 8000);
        updateBtn.disabled = false;
        updateBtn.textContent = window.translations?.update_now || 'Update';
        _unlockAfterUpdate();
        return;
    }
    _lockForUpdate(updateBtn);

    // Capture current process startup timestamp before triggering update
    let oldStarted = 0;
    try {
        const hResp = await fetch('/api/health', { cache: 'no-store' });
        if (hResp.ok) {
            const hData = await hResp.json();
            oldStarted = hData.started || 0;
        }
    } catch (_) {}

    // Show update progress modal
    const overlay = document.createElement('div');
    overlay.className = 'confirm-modal-overlay';
    document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
    document.body.classList.add('modal-open');

    const dialog = document.createElement('div');
    dialog.className = 'confirm-modal-dialog system-update-dialog';

    const heading = document.createElement('h3');
    heading.className = 'confirm-modal-title';
    // `tag` is a release tag from the update API — escape before it becomes markup.
    const titleText = (window.translations?.updating_to || 'Updating to') + ' ' + tag;
    heading.innerHTML = `<img src="/static/icons/update.svg" alt="" class="modal-title-icon"> ${escapeHtml(titleText)}`;

    const phaseBar = document.createElement('div');
    phaseBar.className = 'system-update-phase';
    phaseBar.textContent = window.translations?.starting_update || 'Starting update...';

    const progressBar = document.createElement('div');
    progressBar.className = 'update-progress-bar-container';
    progressBar.innerHTML = '<div class="update-progress-bar update-progress-bar-indeterminate"></div>';

    const statusBar = document.createElement('div');
    statusBar.className = 'system-update-status';
    statusBar.textContent = window.translations?.running || 'Running...';

    const detailsToggle = document.createElement('button');
    detailsToggle.className = 'update-details-toggle';
    detailsToggle.textContent = window.translations?.show_details || 'Show details';
    detailsToggle.addEventListener('click', () => {
        const isHidden = logArea.classList.toggle('update-log-visible');
        detailsToggle.textContent = logArea.classList.contains('update-log-visible')
            ? (window.translations?.hide_details || 'Hide details')
            : (window.translations?.show_details || 'Show details');
    });

    const logArea = document.createElement('pre');
    logArea.className = 'system-update-log update-log-hidden';
    logArea.textContent = '';

    dialog.appendChild(heading);
    dialog.appendChild(phaseBar);
    dialog.appendChild(progressBar);
    dialog.appendChild(statusBar);
    dialog.appendChild(detailsToggle);
    dialog.appendChild(logArea);
    overlay.appendChild(dialog);
    document.body.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('visible'));
    const mini = _createMinimizable(overlay, dialog, 'update', titleText);
    mini.report(phaseBar.textContent);

    const phaseLabels = {
        git: (window.translations?.checking_out_code || 'Checking out {tag}...').replace('{tag}', tag),
        apt: window.translations?.installing_system_deps || 'Installing system dependencies...',
        pip: window.translations?.installing_python_deps || 'Installing Python dependencies...',
    };

    const _updateLineI18n = {
        'Re-minifying JavaScript and CSS...':          () => window.translations?.reminifying_js_css,
        'JavaScript and CSS minified successfully':    () => window.translations?.js_css_minified_success,
        'Minification failed — app will use source files': () => window.translations?.minification_failed,
        // Emitted by the updater around the post-install step…
        'Applying post-install system configuration...': () => window.translations?.applying_postinstall,
        // …and by tools/postinstall.sh itself, whose output is streamed through
        // verbatim. Keyed without the ▶ / ✅ / ⚠️ marker, which _translateUpdateLine
        // splits off and puts back, so the marker keeps carrying the severity.
        'Periodic TRIM':                               () => window.translations?.postinstall_trim_step,
        'TRIM supported — fstrim.timer already enabled (weekly)': () => window.translations?.postinstall_trim_already_on,
        'TRIM supported — fstrim.timer enabled (weekly)':         () => window.translations?.postinstall_trim_enabled,
        "TRIM works but fstrim.timer could not be enabled — run 'sudo fstrim /' periodically":
            () => window.translations?.postinstall_trim_timer_failed,
        'This card does not support TRIM — freed blocks keep their old contents':
            () => window.translations?.postinstall_trim_unsupported,
        'If it ever held wallet data in clear text, only re-flashing erases it':
            () => window.translations?.postinstall_trim_unsupported_note,
        'Post-install system configuration complete':  () => window.translations?.postinstall_complete,
    };

    // Leading status marker, kept as-is while the text after it is translated.
    const _UPDATE_LINE_MARKER = /^([▶✅⚠️⚠️]+\s*)(.+)$/;

    function _translateUpdateLine(line) {
        const direct = _updateLineI18n[line];
        if (direct) return direct() || line;
        const m = _UPDATE_LINE_MARKER.exec(line);
        if (m) {
            const inner = _updateLineI18n[m[2]];
            if (inner) {
                const translated = inner();
                if (translated) return m[1] + translated;
            }
        }
        return line;
    }

    function onUpdateOutput(data) {
        const t = window.translations || {};
        const displayLine = _translateUpdateLine(data.line);
        if (data.header) {
            const b = document.createElement('strong');
            b.textContent = displayLine;
            logArea.appendChild(b);
            logArea.appendChild(document.createTextNode('\n'));
        } else {
            logArea.appendChild(document.createTextNode(displayLine + '\n'));
        }
        var atBottom = logArea.scrollHeight - logArea.scrollTop - logArea.clientHeight < 40;
        if (atBottom) logArea.scrollTop = logArea.scrollHeight;
        if (data.phase && phaseLabels[data.phase]) {
            phaseBar.textContent = phaseLabels[data.phase];
            mini.report(phaseBar.textContent);
        }
    }

    function _stopProgressBar() {
        const bar = progressBar.querySelector('.update-progress-bar');
        if (bar) {
            bar.classList.remove('update-progress-bar-indeterminate');
            bar.classList.add('update-progress-bar-done');
        }
    }

    function onUpdateDone(data) {
        socket.off('update_output', onUpdateOutput);
        socket.off('update_done', onUpdateDone);
        _stopProgressBar();

        if (data.success) {
            // Integrate countdown into existing modal (keep log visible)
            const t = window.translations || {};
            phaseBar.textContent = '';
            statusBar.textContent = '';

            // Replace progress bar with countdown UI
            progressBar.innerHTML = '';
            const countdown = document.createElement('div');
            countdown.className = 'restart-countdown';
            const countdownNumber = document.createElement('div');
            countdownNumber.className = 'restart-countdown-number';
            const estimatedSeconds = 25;
            countdownNumber.textContent = _fmtCountdown(estimatedSeconds);
            const countdownLabel = document.createElement('div');
            countdownLabel.className = 'restart-countdown-label';
            countdownLabel.textContent = t.waiting_for_service || 'Waiting for service...';
            countdown.appendChild(countdownNumber);
            countdown.appendChild(countdownLabel);
            progressBar.appendChild(countdown);

            const restartBar = document.createElement('div');
            restartBar.className = 'restart-progress-bar';
            const progressFill = document.createElement('div');
            progressFill.className = 'restart-progress-fill';
            restartBar.appendChild(progressFill);
            progressBar.appendChild(restartBar);
            progressBar.classList.remove('update-progress-bar-container');

            // Start countdown + polling (reuse shared logic)
            let remaining = estimatedSeconds;
            let polling = false;
            const earlyPollStart = 10;
            const interval = setInterval(() => {
                remaining--;
                if (remaining >= 0) {
                    countdownNumber.textContent = _fmtCountdown(remaining);
                    progressFill.style.transform = 'scaleX(' + (1 - remaining / estimatedSeconds) + ')';
                    mini.report(countdownLabel.textContent + ' ' + _fmtCountdown(remaining));
                }
                if (remaining <= earlyPollStart && !polling) {
                    polling = true;
                    _pollForService(overlay, countdownNumber, countdownLabel, progressFill, interval, tag, data.rollback_tag, data.rollback_commit, oldStarted, updateBtn, undefined, mini);
                }
                if (remaining === 0) {
                    countdownLabel.textContent = t.checking_service || 'Checking service...';
                    countdownNumber.innerHTML = '<div class="restart-spinner"></div>';
                    mini.report(countdownLabel.textContent);
                }
            }, 1000);
        } else {
            phaseBar.textContent = '';
            statusBar.textContent = (window.translations?.update_failed || 'Update failed') + ': ' + (data.error || '');
            statusBar.classList.add('system-update-error');
            mini.fail(statusBar.textContent);
            logArea.classList.remove('update-log-hidden');
            logArea.classList.add('update-log-visible');
            detailsToggle.textContent = window.translations?.hide_details || 'Hide details';
            const closeBtn = document.createElement('button');
            closeBtn.className = 'confirm-modal-btn confirm';
            closeBtn.textContent = window.translations?.close || 'Close';
            closeBtn.addEventListener('click', mini.close);
            const buttons = document.createElement('div');
            buttons.className = 'confirm-modal-buttons';
            buttons.appendChild(closeBtn);
            dialog.appendChild(buttons);
            updateBtn.disabled = false;
            updateBtn.textContent = window.translations?.update_now || 'Update';
            _unlockAfterUpdate();
        }
    }

    socket.on('update_output', onUpdateOutput);
    socket.on('update_done', onUpdateDone);

    try {
        const resp = await fetch('/api/update/install', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tag })
        });

        const data = await resp.json();

        if (!data.success) {
            socket.off('update_output', onUpdateOutput);
            socket.off('update_done', onUpdateDone);
            _stopProgressBar();
            logArea.textContent = data.message || 'Failed to start update';
            logArea.classList.remove('update-log-hidden');
            logArea.classList.add('update-log-visible');
            detailsToggle.textContent = window.translations?.hide_details || 'Hide details';
            statusBar.textContent = data.message || 'Failed';
            statusBar.classList.add('system-update-error');
            mini.fail(statusBar.textContent);
            const closeBtn = document.createElement('button');
            closeBtn.className = 'confirm-modal-btn confirm';
            closeBtn.textContent = window.translations?.close || 'Close';
            closeBtn.addEventListener('click', mini.close);
            const buttons = document.createElement('div');
            buttons.className = 'confirm-modal-buttons';
            buttons.appendChild(closeBtn);
            dialog.appendChild(buttons);
            updateBtn.disabled = false;
            updateBtn.textContent = window.translations?.update_now || 'Update';
            _unlockAfterUpdate();
        }
    } catch (err) {
        console.error('Update request failed:', err);
        socket.off('update_output', onUpdateOutput);
        socket.off('update_done', onUpdateDone);
        _stopProgressBar();
        logArea.textContent = 'Request failed: ' + err;
        logArea.classList.remove('update-log-hidden');
        logArea.classList.add('update-log-visible');
        detailsToggle.textContent = window.translations?.hide_details || 'Hide details';
        statusBar.textContent = 'Request failed';
        statusBar.classList.add('system-update-error');
        mini.fail(statusBar.textContent);
        const closeBtn = document.createElement('button');
        closeBtn.className = 'confirm-modal-btn confirm';
        closeBtn.textContent = window.translations?.close || 'Close';
        closeBtn.addEventListener('click', mini.close);
        const buttons = document.createElement('div');
        buttons.className = 'confirm-modal-buttons';
        buttons.appendChild(closeBtn);
        dialog.appendChild(buttons);
        updateBtn.disabled = false;
        updateBtn.textContent = window.translations?.update_now || 'Update';
        _unlockAfterUpdate();
    }
}

function _appendUpdateFailureInfo(dialogEl, rollbackTag, rollbackCommit) {
    const t = window.translations || {};
    const rollbackRef = rollbackTag || rollbackCommit || 'previous commit';
    const sshInfo = document.createElement('div');
    sshInfo.className = 'system-update-ssh-fallback';
    sshInfo.innerHTML = `
        <p>${t.connect_via_ssh || 'Connect via SSH to check'}:</p>
        <code>ssh pi@mempaper.local</code><br>
        <code>sudo systemctl status mempaper</code><br>
        <code>sudo journalctl -u mempaper -n 50</code>
        <p style="margin-top:8px">${t.to_rollback || 'To rollback'}:</p>
        <code>cd ~/btc-mempaper</code><br>
        <code>git checkout ${_escHtml(rollbackRef)}</code><br>
        <code>sudo systemctl restart mempaper</code>
    `;
    dialogEl.appendChild(sshInfo);
}

// ── Display Driver Install ──────────────────────────────────

let _driverInstallInProgress = false;

async function _installDisplayDrivers(deviceId) {
    // Called from two save paths — ignore the second concurrent call
    if (_driverInstallInProgress) return;
    _driverInstallInProgress = true;

    // Show installing toast
    const existing = document.getElementById('update-countdown-toast');
    if (existing) existing.remove();

    const toast = document.createElement('div');
    toast.id = 'update-countdown-toast';
    toast.className = 'update-countdown-toast';
    toast.innerHTML = `
        <div class="update-toast-title">${window.translations?.installing_display_drivers || 'Installing display drivers'}...</div>
        <div class="update-toast-status" id="update-toast-status">${window.translations?.downloading_drivers || 'Downloading drivers for'} ${deviceId}</div>
        <div class="update-toast-progress">
            <div class="update-toast-progress-bar" style="width:100%;transform:scaleX(0.3);transition:transform 10s linear;transform-origin:left"></div>
        </div>
        <div class="update-toast-hint">${window.translations?.please_wait || 'Please wait'}</div>
    `;
    document.body.appendChild(toast);

    // Animate progress bar while waiting
    requestAnimationFrame(() => {
        const bar = toast.querySelector('.update-toast-progress-bar');
        if (bar) bar.style.transform = 'scaleX(0.8)';
    });

    try {
        const resp = await fetch('/api/display/install-drivers', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ device_id: deviceId })
        });

        const data = await resp.json();
        const statusEl = toast.querySelector('#update-toast-status');
        const bar = toast.querySelector('.update-toast-progress-bar');

        if (data.success) {
            if (bar) bar.style.transform = 'scaleX(1)';

            if (data.spi_required) {
                const spiMsg = window.translations?.spi_not_enabled || 'SPI interface not enabled';
                const spiCmd = 'sudo raspi-config nonint do_spi 0 && sudo reboot';
                if (statusEl) statusEl.innerHTML =
                    `${spiMsg}:<br><code style="font-size:0.8em">${spiCmd}</code>`;
                toast.classList.add('update-toast-error');
                toast.innerHTML += `
                    <button class="update-toast-dismiss" onclick="this.closest('.update-countdown-toast').remove()">
                        ${window.translations?.dismiss || 'Dismiss'}
                    </button>
                `;
            } else if (data.restart_required) {
                if (statusEl) statusEl.innerHTML = '<span class="update-spinner"></span> ' + (window.translations?.drivers_installed_restarting || 'Drivers installed! Service restarting...');
                toast.classList.add('update-toast-success');
                // Poll for service to come back, then reload
                _startDriverHealthPolling(toast);
            } else if (!data.installed) {
                // Nothing was downloaded or installed — dismiss silently
                toast.remove();
            } else {
                if (statusEl) statusEl.textContent = data.message;
                toast.classList.add('update-toast-success');
                setTimeout(() => toast.remove(), 3000);
            }
        } else {
            if (bar) bar.style.transform = 'scaleX(1)';
            if (statusEl) statusEl.textContent = data.message || 'Driver installation failed';
            toast.classList.add('update-toast-error');
            toast.innerHTML += `
                <button class="update-toast-dismiss" onclick="this.closest('.update-countdown-toast').remove()">
                    ${window.translations?.dismiss || 'Dismiss'}
                </button>
            `;
        }
    } catch (err) {
        console.error('Driver install request failed:', err);
        const statusEl = toast.querySelector('#update-toast-status');
        if (statusEl) statusEl.textContent = 'Driver install request failed';
        toast.classList.add('update-toast-error');
        toast.innerHTML += `
            <button class="update-toast-dismiss" onclick="this.closest('.update-countdown-toast').remove()">
                ${window.translations?.dismiss || 'Dismiss'}
            </button>
        `;
    } finally {
        _driverInstallInProgress = false;
    }
}

function _startDriverHealthPolling(toast) {
    const statusEl = toast.querySelector('#update-toast-status');
    let attempts = 0;
    const maxAttempts = 60;

    const pollInterval = setInterval(async () => {
        attempts++;
        try {
            const hResp = await fetch('/api/health', { cache: 'no-store' });
            if (hResp.ok) {
                clearInterval(pollInterval);
                if (statusEl) statusEl.textContent = window.translations?.update_complete || 'Update complete!';
                setTimeout(() => location.reload(), 1500);
                return;
            }
        } catch (_) {}

        if (attempts >= maxAttempts) {
            clearInterval(pollInterval);
            if (statusEl) statusEl.textContent = window.translations?.service_not_responding || 'Service not responding';
            toast.classList.add('update-toast-error');
            toast.innerHTML += `
                <button class="update-toast-dismiss" onclick="this.closest('.update-countdown-toast').remove()">
                    ${window.translations?.dismiss || 'Dismiss'}
                </button>
            `;
        }
    }, 2000);
}

// ── Mempool over Tor ───────────────────────────────────────────

// Swap the host field's placeholder between a clearnet host and an .onion
// address, and attach the known-onion dropdown when Tor is on.
//
// A <datalist> rather than a <select>: it gives the dropdown of known
// addresses while leaving the field free-text, so anyone running their own
// hidden service can still type it. A select would force a "Custom…" branch.
function _applyTorHostHint(hostInput, torOn) {
    if (!hostInput) return;
    const t = window.translations || {};
    hostInput.placeholder = torOn
        ? (t.mempool_host_placeholder_tor || 'youronionaddress....onion')
        : '192.168.0.119 or mempool.mydomain.com';

    const LIST_ID = 'mempool-onion-presets';
    let list = document.getElementById(LIST_ID);

    if (!torOn) {
        hostInput.removeAttribute('list');
        if (list) list.remove();
        return;
    }

    const presets = (window.mempoolOnionPresets || []);
    if (!presets.length) return;

    if (!list) {
        list = document.createElement('datalist');
        list.id = LIST_ID;
        hostInput.parentNode.appendChild(list);
    }
    list.innerHTML = '';
    presets.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p.host;
        opt.label = p.label;
        list.appendChild(opt);
    });
    hostInput.setAttribute('list', LIST_ID);
}

// Over Tor the TLS settings stop carrying their usual meaning: an onion service
// is already authenticated and encrypted by the circuit itself, and its address
// *is* the server's public key. Grey the TLS controls out rather than hiding
// them, so it stays visible that they were deliberately taken out of play.
// Mirrors the two transport slots in config_manager.validate_config: clearnet
// and Tor each keep their own ports, and the Tor toggle chooses which pair is
// live. Swapping the fields here means what the user sees always matches the
// slot that will actually be saved — without it the form would post clearnet
// ports on the save that turns Tor on.
const _TRANSPORT_SLOT_FALLBACK = {
    clearnet: { rest: 443, ws: 443 },
    tor:      { rest: 80,  ws: 80  },
};

function _transportEls() {
    return {
        rest:  document.querySelector('[data-config-key="mempool_rest_port"]'),
        ws:    document.querySelector('[data-config-key="mempool_ws_port"]'),
        https: document.querySelector('[data-config-key="mempool_use_https"]'),
    };
}

function _swapTransportSlot(torOn) {
    const cfg = window.currentConfig || (window.currentConfig = {});
    const els = _transportEls();
    const leaving  = torOn ? 'clearnet' : 'tor';
    const entering = torOn ? 'tor' : 'clearnet';

    // Stash whatever is on screen into the slot being left, so a port typed
    // just before flipping the toggle is not thrown away.
    if (els.rest) cfg[`mempool_rest_port_${leaving}`] = els.rest.value;
    if (els.ws)   cfg[`mempool_ws_port_${leaving}`]   = els.ws.value;
    if (leaving === 'clearnet' && els.https && typeof els.https.getValue === 'function') {
        cfg.mempool_use_https_clearnet = !!els.https.getValue();
    }

    const fb   = _TRANSPORT_SLOT_FALLBACK[entering];
    const rest = cfg[`mempool_rest_port_${entering}`] ?? fb.rest;
    const ws   = cfg[`mempool_ws_port_${entering}`]   ?? fb.ws;

    // 'input' keeps any listener watching these fields (dirty-tracking, the
    // Check Mempool button) in step with the programmatic change.
    if (els.rest) { els.rest.value = rest; els.rest.dispatchEvent(new Event('input', { bubbles: true })); }
    if (els.ws)   { els.ws.value   = ws;   els.ws.dispatchEvent(new Event('input', { bubbles: true })); }

    // Tor is always plain http — the onion address is the service's public key,
    // so the circuit already authenticates the endpoint.
    if (els.https && typeof els.https.setValue === 'function') {
        els.https.setValue(torOn ? false : (cfg.mempool_use_https_clearnet !== false));
    }

    const t = window.translations || {};
    const scheme = torOn ? 'http' : ((cfg.mempool_use_https_clearnet !== false) ? 'https' : 'http');
    const tpl = torOn
        ? (t.tor_ports_switched || 'Tor enabled — using {scheme} on port {port}. Your previous settings are kept for when you switch back.')
        : (t.clearnet_ports_restored || 'Tor disabled — restored {scheme} on port {port}.');
    if (typeof showNotification === 'function') {
        showNotification(tpl.replace('{scheme}', scheme).replace('{port}', rest), 'info');
    }
}

// null until the first render, so the initial paint does not look like a toggle
let _torModeLastApplied = null;

function _applyTorMode(torOn) {
    const t = window.translations || {};

    if (_torModeLastApplied !== null && _torModeLastApplied !== torOn) {
        _swapTransportSlot(torOn);
    }
    _torModeLastApplied = torOn;

    _applyTorHostHint(document.getElementById('mempool-host-input'), torOn);

    ['mempool_use_https', 'mempool_verify_ssl'].forEach(k => {
        const el = document.querySelector(`[data-config-key="${k}"]`);
        if (!el) return;
        const group = el.closest('.form-group') || el.parentElement;
        if (!group) return;
        group.style.opacity = torOn ? '0.45' : '';
        group.style.pointerEvents = torOn ? 'none' : '';
        group.title = torOn
            ? (t.tls_not_needed_over_tor || 'Not needed over Tor — the onion circuit already provides encryption and authentication.')
            : '';
    });

    // Basic Auth is redundant over Tor: an onion address is self-authenticating,
    // so the circuit already establishes both who the service is and that nobody
    // else can read it. Hide the credential fields to keep the form clean.
    //
    // Only when they are empty, though. A stored password that is invisible but
    // still sent on every request is worse than a little clutter, so an existing
    // value stays on screen, dimmed, and remains editable so it can be cleared.
    ['mempool_username', 'mempool_password'].forEach(k => {
        const el = document.querySelector(`[data-config-key="${k}"]`);
        if (!el) return;
        const group = el.closest('.form-group') || el.parentElement;
        if (!group) return;
        const hasValue = !!(typeof el.getValue === 'function' ? el.getValue() : el.value);
        group.style.display = (torOn && !hasValue) ? 'none' : '';
        group.style.opacity = (torOn && hasValue) ? '0.45' : '';
        group.title = (torOn && hasValue)
            ? (t.auth_not_needed_over_tor
               || 'Not needed over Tor — the onion address authenticates the service. '
                  + 'Clear this unless your onion mempool also requires Basic Auth.')
            : '';
    });

    ['tor_socks_host', 'tor_socks_port'].forEach(k => {
        const el = document.querySelector(`[data-config-key="${k}"]`);
        const group = el && (el.closest('.form-group') || el.parentElement);
        if (group) group.style.display = torOn ? '' : 'none';
    });
}

// ── Tang disable guard ─────────────────────────────────────────────────
// Switching Tang off has to unseal everything first, which needs the server.
// If it cannot be reached the sealed data can never be opened again, so the
// only way off is to delete it. That is not something to do on a stray click,
// and it must never happen silently, so the toggle is intercepted here and the
// operator is told exactly what would be destroyed.
async function _confirmTangDisable() {
    let preview;
    try {
        const resp = await fetch('/api/tang/disable-preview');
        if (!resp.ok) throw new Error('preview failed');
        preview = await resp.json();
    } catch (e) {
        // Cannot tell how bad this is, so assume the worst rather than
        // letting a silent failure delete anything.
        preview = { recoverable: false, items: [], reason: 'Could not reach mempaper.' };
    }

    if (preview.recoverable) return true;

    const t = window.translations || {};
    // Labels only. The path is still returned by the endpoint and goes to the
    // server log, but a filename in a confirmation dialog tells a non-technical
    // owner nothing about what they are losing.
    const list = (preview.items || []).map(i => `  • ${i.label}`).join('\n');
    const message =
        (t.tang_disable_unreachable
         || 'The Tang server cannot be reached, so this data cannot be decrypted and '
          + 'turning encryption off would delete it permanently.')
        + '\n\n' + (preview.reason || '')
        + '\n\n' + (t.tang_disable_will_delete || 'This will be deleted:')
        + '\n' + (list || (t.tang_nothing_sealed || '  (nothing sealed yet)'))
        + '\n\n' + (t.tang_disable_recover_hint
                    || 'Bring the Tang server back online and try again to keep it. '
                     + 'Wallet addresses would have to be entered again.');

    return await window.showConfirmModal({
        title: t.tang_disable_title || 'Delete encrypted data?',
        message,
        confirmText: t.tang_disable_confirm || 'Delete permanently',
        cancelText: t.cancel || 'Cancel',
        danger: true,
    });
}

function _initTangToggleWatch() {
    const toggle = document.querySelector('[data-config-key="tang_enabled"]');
    if (!toggle || toggle.dataset.tangGuard === '1') return;
    toggle.dataset.tangGuard = '1';

    const readState = () => {
        if (typeof toggle.getValue === 'function') return !!toggle.getValue();
        if (toggle.type === 'checkbox') return toggle.checked;
        return !!(window.currentConfig || {}).tang_enabled;
    };

    const wasEnabled = !!(window.currentConfig || {}).tang_enabled;
    if (!wasEnabled) return;   // nothing sealed, nothing to lose

    const restore = () => {
        if (typeof toggle.setValue === 'function') toggle.setValue(true);
        else if (toggle.type === 'checkbox') toggle.checked = true;
        else toggle.click();
    };

    ['change', 'click'].forEach(ev => toggle.addEventListener(ev, () => setTimeout(async () => {
        if (readState()) return;                     // being switched on, not off

        const proceed = await _confirmTangDisable();
        if (proceed !== true) { restore(); return; }

        // Unlike every other field on this page, this cannot wait for Save.
        // Turning sealing off has to rewrite each file in the clear, or delete
        // what can no longer be opened, and that is a server-side migration.
        // Merely flipping the flag and saving would leave the data sealed while
        // the app treated it as plain text - unreadable, with the key gone.
        // The endpoint performs the migration and persists tang_enabled itself.
        const t = window.translations || {};
        try {
            const resp = await fetch('/api/tang/disable', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ discard: true }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

            if (window.currentConfig) window.currentConfig.tang_enabled = false;
            const summary = data.deleted
                ? `${data.deleted} sealed file(s) deleted.`
                : `${data.unsealed || 0} file(s) decrypted and kept.`;
            if (typeof window.showNotification === 'function') {
                window.showNotification(`${t.tang_disabled || 'Tang encryption disabled'} — ${summary}`, 'success');
            }
        } catch (e) {
            // The migration did not complete, so the data is still sealed.
            // Leaving the toggle off would misrepresent that.
            restore();
            if (typeof window.showNotification === 'function') {
                window.showNotification(`${t.tang_disable_failed || 'Could not disable Tang'}: ${e.message}`, 'error');
            }
        }
    }, 0)));
}

function _initTorToggleWatch() {
    const toggle = document.querySelector('[data-config-key="mempool_use_tor"]');
    if (!toggle) return;

    const readState = () => {
        if (typeof toggle.getValue === 'function') return !!toggle.getValue();
        if (toggle.type === 'checkbox') return toggle.checked;
        return !!(window.currentConfig && window.currentConfig.mempool_use_tor);
    };

    // Re-rendering the form (a language change, say) rebuilds these elements.
    // Clear the sentinel first so the fresh paint is treated as an initial
    // render and not as the user flipping the toggle.
    _torModeLastApplied = null;
    _applyTorMode(readState());
    // Boolean switches here are div-based and emit 'change' on toggle; listen for
    // click too so the state is picked up either way.
    ['change', 'click'].forEach(ev =>
        toggle.addEventListener(ev, () => setTimeout(() => _applyTorMode(readState()), 0))
    );
}

// ── Display Select Hint ────────────────────────────────────────
// Any display failure lands here - a timeout under load, an SPI error, a worker
// that died - so it says what failed rather than blaming the driver, which is
// only one of the possible causes.
function _displayErrorText(message) {
    const template = window.translations?.display_error_detail || 'E-ink display error: {message}';
    return template.replace('{message}', message || 'unknown error');
}

function _setDisplayHint(hint, state, message) {
    // state: 'ok' | 'error' (one failed refresh) | 'error_state' (the display
    // has entered the error state and is retried on every new block)
    if (state === 'error_state') {
        hint.style.color = 'var(--danger,#ef4444)';
        const template = window.translations?.display_error_state
            || 'E-ink display in error state, retried on every new block. Last error: {message}';
        hint.textContent = template.replace('{message}', message || 'unknown error');
    } else if (state === 'error') {
        hint.style.color = 'var(--danger,#ef4444)';
        hint.textContent = _displayErrorText(message);
    } else {
        hint.style.color = 'var(--text-muted,#888)';
        hint.textContent = window.translations?.display_change_via_install || 'To change display type, run sudo -u mempaper .venv/bin/python tools/configure_display.py on the Pi.';
    }
}

async function _enhanceDisplaySelect() {
    const selectEl = document.querySelector('[data-config-key="omni_device_name"]');
    if (!selectEl || selectEl.tagName !== 'SELECT') return;

    selectEl.title = window.translations?.display_change_via_install || 'Change display type by running sudo -u mempaper .venv/bin/python tools/configure_display.py on the Pi';

    let hint = document.getElementById('display-driver-hint');
    if (!hint) {
        hint = document.createElement('div');
        hint.id = 'display-driver-hint';
        hint.style.cssText = 'margin-top:6px;font-size:12px;padding:4px 8px;border-radius:6px;line-height:1.4;';
        selectEl.parentNode.insertBefore(hint, selectEl.nextSibling);
    }

    const statusData = await fetch('/api/display/status').then(r => r.ok ? r.json() : null).catch(() => null);
    const hintState = statusData?.display_state === 'error' ? 'error_state'
        : (statusData?.error && statusData?.display_state !== 'disabled') ? 'error' : 'ok';
    _setDisplayHint(hint, hintState, statusData?.error);
}

// ── System Package Update ────────────────────────────────────

function createSystemUpdateSection() {
    const formGroup = document.createElement('div');
    formGroup.className = 'form-group system-update-section';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = window.translations?.system_packages || 'System Packages';
    formGroup.appendChild(label);

    const wrapper = document.createElement('div');
    wrapper.className = 'update-wrapper';

    formGroup.appendChild(wrapper);

    // ── Update ───────────────────────────────────────────────────────────
    // The only system-package action offered. There used to be a plain
    // `apt upgrade` button beside this one, but the run below already starts
    // with that same step before going on to full-upgrade and autoremove, so
    // the two buttons differed only in how far they got — a distinction that
    // asked the reader to know apt's semantics to choose between them.
    const fullRow = document.createElement('div');
    fullRow.className = 'update-selector-row';

    const fullHint = document.createElement('span');
    fullHint.className = 'system-update-hint';
    fullHint.textContent = window.translations?.full_upgrade_hint
        || 'Updates system packages via apt and removes orphaned packages (apt upgrade + full-upgrade + autoremove). Packages pinned in apt-requirements.txt stay at their pinned version.';

    const fullBtn = document.createElement('button');
    fullBtn.type = 'button';
    fullBtn.className = 'update-install-btn';
    fullBtn.textContent = window.translations?.full_upgrade || 'Update';

    fullRow.appendChild(fullHint);
    fullRow.appendChild(fullBtn);
    wrapper.appendChild(fullRow);

    // Every package the simulation named, grouped by what happens to it and
    // folded away behind a summary. The counts answer "how much"; this answers
    // "what", which is the half that decides whether the button should be
    // pressed at all - an upgrade of three fonts and one that replaces the
    // kernel are the same sentence until the names are on screen. Collapsed by
    // default because the usual answer is "fine, go ahead", and a dialog that
    // opens with eighty package names is one nobody reads.
    function _buildPackageDetail(groups, note) {
        const t = window.translations || {};
        const wrap = document.createElement('div');
        wrap.className = 'modal-detail';

        const box = document.createElement('details');
        box.className = 'pkg-changes';

        const summary = document.createElement('summary');
        summary.textContent = t.further_details || 'Further details';
        box.appendChild(summary);

        // The scroll lives inside the fold rather than around it, so a long
        // list caps its own height instead of pushing the buttons off-screen.
        const scroll = document.createElement('div');
        scroll.className = 'pkg-changes-scroll';

        groups.forEach(([label, packages, kind]) => {
            if (!packages.length) return;
            const group = document.createElement('div');
            group.className = 'pkg-group';

            const title = document.createElement('div');
            title.className = 'pkg-group-title ' + kind;
            title.textContent = label + ' (' + packages.length + ')';
            group.appendChild(title);

            const list = document.createElement('ul');
            list.className = 'pkg-list';
            packages.forEach(pkg => {
                const row = document.createElement('li');

                const name = document.createElement('span');
                name.className = 'pkg-name';
                name.textContent = pkg.name;
                row.appendChild(name);

                const version = document.createElement('span');
                version.className = 'pkg-version';
                // An upgrade is a move between two versions; an install and a
                // removal each have only the one version that exists.
                version.textContent = (pkg.from && pkg.to)
                    ? pkg.from + ' \u2192 ' + pkg.to
                    : (pkg.to || pkg.from || '');
                row.appendChild(version);

                list.appendChild(row);
            });
            group.appendChild(list);
            scroll.appendChild(group);
        });

        box.appendChild(scroll);
        wrap.appendChild(box);

        // Outside the fold: a caveat about how long this takes is no use to
        // someone who never opened the list.
        if (note) {
            const hint = document.createElement('p');
            hint.className = 'modal-detail-note';
            hint.textContent = note;
            wrap.appendChild(hint);
        }
        return wrap;
    }

    // The simulation runs in the background on the server, as the full upgrade
    // itself does: the POST only starts it and the payload arrives as an
    // upgrade_preview_done socket event. A single long request used to hit
    // whatever timeout sat between browser and Pi on a cold package cache,
    // which answered with an HTML page instead of the preview.
    //
    // Resolves with the payload, or {success: false, message} on any failure.
    // The server gives apt 180 s; the wait here is longer so a slow apt run
    // still reports its own error rather than a client-side timeout.
    function _requestUpgradePreview() {
        const socket = window.configSocket;
        if (!socket) {
            return Promise.resolve({ success: false, message: 'no socket connection' });
        }
        return new Promise(resolve => {
            let timer = null;
            const finish = (result) => {
                socket.off('upgrade_preview_done', onDone);
                clearTimeout(timer);
                resolve(result);
            };
            const onDone = (data) => finish(data || { success: false, message: 'empty response' });
            socket.on('upgrade_preview_done', onDone);
            timer = setTimeout(() => finish({
                success: false,
                message: (window.translations?.upgrade_preview_timeout
                          || 'no result after 4 minutes')
            }), 240000);

            fetch('/api/system/upgrade-preview', { method: 'POST' })
                .then(async r => {
                    // A proxy or gateway can answer with an HTML page; report
                    // its status rather than a JSON parse error.
                    if (!(r.headers.get('content-type') || '').includes('application/json')) {
                        finish({ success: false, message: `HTTP ${r.status} ${r.statusText}`.trim() });
                        return;
                    }
                    const data = await r.json();
                    if (!data.success) finish(data);
                })
                .catch(err => finish({ success: false, message: String(err) }));
        });
    }

    _registerUpdateLockable(fullBtn);
    fullBtn.addEventListener('click', async () => {
        const t = window.translations || {};
        // Ask apt what it would do before asking the user to approve it. The
        // removal list is the part worth reading — everything else a full
        // upgrade does is the same kind of change the ordinary update makes.
        fullBtn.disabled = true;
        const original = fullBtn.textContent;
        fullBtn.textContent = t.checking || 'Checking…';
        const preview = await _requestUpgradePreview();
        fullBtn.disabled = false;
        fullBtn.textContent = original;

        if (!preview || !preview.success) {
            await showConfirmModal({
                title: t.full_upgrade || 'Update',
                message: (t.upgrade_preview_failed || 'Could not determine what a full upgrade would change')
                         + ': ' + (preview?.message || 'unknown error'),
                confirmText: t.ok || 'OK',
                cancelText: null,
                icon: '/static/icons/update.svg'
            });
            return;
        }

        // Each entry is {name, from, to}; blocked is names, being a set the
        // server intersected against its own list of protected packages.
        const up = preview.upgrade || [];
        const ins = preview.install || [];
        const rem = preview.remove || [];
        const blocked = preview.blocked || [];
        const nUp = up.length;
        const nNew = ins.length;

        if (!nUp && !nNew && !rem.length) {
            await showConfirmModal({
                title: t.full_upgrade || 'Update',
                message: t.nothing_further || 'Nothing further to upgrade — the system is already up to date.',
                confirmText: t.ok || 'OK',
                cancelText: null,
                icon: '/static/icons/update.svg'
            });
            return;
        }

        // A refusal is knowable before the run, so say so now rather than
        // letting the user approve something that will abort.
        if (blocked.length) {
            await showConfirmModal({
                title: t.full_upgrade || 'Update',
                message: (t.full_upgrade_blocked
                          || 'This full upgrade would remove packages mempaper depends on, so it will not be run')
                         + ':\n\n' + blocked.join(', ')
                         + '\n\n' + (t.full_upgrade_blocked_hint
                                     || 'Resolve this over SSH — it usually means a pinned version is blocking a dependency change.'),
                confirmText: t.ok || 'OK',
                cancelText: null,
                icon: '/static/icons/update.svg'
            });
            return;
        }

        const msg = (t.full_upgrade_confirm || 'Run a full system upgrade?')
                + `\n\n${nUp} ${t.to_upgrade || 'to upgrade'}`
                + `, ${nNew} ${t.to_install || 'to install'}`
                + `, ${rem.length} ${t.to_remove || 'to remove'}.`;

        const go = await showConfirmModal({
            title: t.full_upgrade || 'Update',
            message: msg,
            detail: _buildPackageDetail([
                [t.will_be_upgraded || 'Will be upgraded', up, 'upgrade'],
                [t.will_be_installed || 'Will be installed', ins, 'install'],
                [t.will_be_removed || 'Will be removed', rem, 'remove'],
            ], t.full_upgrade_time_hint
               || 'This can take a long time on a Pi Zero, and may install a new kernel.'),
            confirmText: t.full_upgrade || 'Update',
            cancelText: t.cancel || 'Cancel',
            icon: '/static/icons/update.svg'
        });
        if (!go) return;

        _startSystemUpdate(fullBtn, '/api/system/full-upgrade', t.full_upgrade || 'Update');
    });

    return formGroup;
}

// ── Meme Sync (manual trigger) ───────────────────────────────
// The weekly schedule above decides *when*; this runs the same command now.
// Worth having as a button because the two moments people most want memes are
// the two the schedule serves worst: right after a fresh install, and right
// after a scheduled run failed.
// ── Meme sync (one row, inside Meme Management > Advanced) ───────────────
//
// Two switches and a button on a single line, plus the schedule as read-only
// text. The schedule is deliberately not editable: install.sh randomises the
// day, hour and minute per device so the world's mempapers do not all reach
// einundzwanzig-memes.space in the same minute, and a form control over that is
// an invitation to undo it. It is shown because "is this thing scheduled, and
// when" is the question the row exists to answer.
//
// Both switches carry data-config-key and a getValue(), which is the whole
// contract saveConfiguration() collects on - they are saved by the ordinary
// form pass despite not being schema fields.
function createMemeSyncSection() {
    const t = window.translations || {};
    const cfg = window.currentConfig || {};

    const formGroup = document.createElement('div');
    formGroup.className = 'form-group meme-sync-row-group';

    // ── The row ──────────────────────────────────────────────────────────
    const row = document.createElement('div');
    row.className = 'meme-sync-row';

    function labelledSwitch(key, labelText, hintText) {
        const cell = document.createElement('div');
        cell.className = 'meme-sync-cell';

        const label = document.createElement('label');
        label.className = 'form-label meme-sync-cell-label';
        label.textContent = labelText;
        if (hintText) label.title = hintText;

        const sw = createBooleanSwitch(cfg[key]);
        sw.dataset.configKey = key;

        cell.appendChild(label);
        cell.appendChild(sw);
        return cell;
    }

    row.appendChild(labelledSwitch(
        'meme_sync_enabled',
        t.meme_sync_enabled || 'Automatic download',
        t.meme_sync_enabled_desc || ''));

    row.appendChild(labelledSwitch(
        'tor_meme_downloads',
        t.tor_meme_downloads || 'Route via Tor',
        t.tor_meme_downloads_desc || ''));

    // Captioned like the two switches beside it, so the row reads as three
    // labelled controls. The caption names the host - the half worth knowing
    // before pressing it - while the button stays a short verb phrase.
    const btnCell = document.createElement('div');
    btnCell.className = 'meme-sync-cell meme-sync-cell--action';
    const btnLabel = document.createElement('label');
    btnLabel.className = 'form-label meme-sync-cell-label';
    btnLabel.textContent = t.meme_sync_now || 'Fetch latest memes from einundzwanzig-memes.space';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'update-install-btn';
    btn.textContent = t.meme_sync_start || 'Download new memes';
    // Outcome sits directly under the button that produced it, rather than
    // below the whole group where it reads as a note about the schedule line.
    const status = document.createElement('div');
    status.className = 'system-update-hint meme-sync-status';

    btnCell.appendChild(btnLabel);
    btnCell.appendChild(btn);
    btnCell.appendChild(status);
    row.appendChild(btnCell);

    formGroup.appendChild(row);

    // ── Schedule, read-only ──────────────────────────────────────────────
    const DAYS = [t.day_sunday || 'Sunday', t.day_monday || 'Monday',
                  t.day_tuesday || 'Tuesday', t.day_wednesday || 'Wednesday',
                  t.day_thursday || 'Thursday', t.day_friday || 'Friday',
                  t.day_saturday || 'Saturday'];
    const _d = parseInt(cfg.meme_sync_day, 10);
    const _h = parseInt(cfg.meme_sync_hour, 10);
    const _m = parseInt(cfg.meme_sync_minute, 10);
    const pad = n => String(n).padStart(2, '0');

    const schedule = document.createElement('div');
    schedule.className = 'system-update-hint meme-sync-schedule';
    if (Number.isFinite(_d) && Number.isFinite(_h)) {
        schedule.textContent = (t.meme_sync_schedule || 'Scheduled weekly')
            + ': ' + (DAYS[_d] || _d) + ' '
            + pad(_h) + ':' + pad(Number.isFinite(_m) ? _m : 0);
    } else {
        schedule.textContent = t.meme_sync_schedule_unknown || 'No schedule recorded for this device.';
    }
    row.appendChild(schedule);

    // A sync started before this page was opened is still running on the
    // device, so ask rather than assume idle.
    fetch('/api/memes/sync-status')
        .then(r => r.ok ? r.json() : null)
        .then(d => {
            if (d?.success && d.status && d.status !== 'idle') {
                status.textContent = (t.meme_sync_state || 'State') + ': ' + d.status;
            }
        })
        .catch(() => {});

    btn.addEventListener('click', () => runMemeSync(btn, status));

    return formGroup;
}

// Snapshot of what is on disk now, so the run can be summarised by what
// appeared rather than by parsing the downloader's output. The script's log
// format is not a contract - it is a placeholder today and a different program
// tomorrow - whereas "which files exist" is one either way, and it stays
// correct when a download is skipped as already-present.
async function _memeFilenameSnapshot() {
    const seen = new Set();
    try {
        let page = 1;
        for (;;) {
            const r = await fetch(`/api/memes?page=${page}&per_page=200`);
            if (!r.ok) break;
            const d = await r.json();
            (d.memes || []).forEach(m => seen.add(m.filename));
            const total = d.total || 0;
            if (page * (d.per_page || 200) >= total || !(d.memes || []).length) break;
            page += 1;
        }
    } catch (e) {
        // A failed snapshot costs the summary, not the sync.
    }
    return seen;
}

// Run the sync with a modal carrying the live log, then a summary of what
// arrived. Same command the cron entry runs - `--update`, plus `--tor` when the
// switch is on - so what is shown here is what happens unattended on schedule.
async function runMemeSync(btn, statusEl) {
    const t = window.translations || {};
    const socket = window.configSocket;
    if (!socket) {
        if (statusEl) statusEl.textContent = t.no_connection || 'No connection to the device.';
        return;
    }

    const modal = openMemeSyncModal();
    const before = await _memeFilenameSnapshot();

    if (btn) {
        btn.disabled = true;
        btn.textContent = t.meme_sync_running || 'Syncing...';
    }
    if (statusEl) statusEl.textContent = '';

    function onOut(data) {
        if (data?.line) modal.appendLine(data.line, data.header);
    }

    async function onDone(data) {
        socket.off('meme_sync_output', onOut);
        socket.off('meme_sync_done', onDone);
        if (btn) {
            btn.disabled = false;
            btn.textContent = t.meme_sync_start || 'Download new memes';
        }

        if (!data?.success) {
            modal.finish(false, (t.meme_sync_failed || 'Meme sync failed')
                + (data?.error ? ': ' + data.error : ''), []);
            if (statusEl) statusEl.textContent = t.meme_sync_failed || 'Meme sync failed';
            return;
        }

        // Refresh the gallery first, so the thumbnails the summary links to
        // exist by the time anyone clicks one.
        if (typeof clearMemeCache === 'function') { try { clearMemeCache(); } catch (e) {} }
        if (typeof loadMemes === 'function') { try { loadMemes(); } catch (e) {} }

        const after = await _memeFilenameSnapshot();
        const added = [...after].filter(f => !before.has(f));
        modal.finish(true, '', added);
        if (statusEl) {
            statusEl.textContent = added.length
                ? (t.meme_sync_added || 'New memes downloaded') + ': ' + added.length
                : (t.meme_sync_complete || 'Meme sync complete.');
        }
    }

    socket.on('meme_sync_output', onOut);
    socket.on('meme_sync_done', onDone);

    try {
        const r = await fetch('/api/memes/sync', { method: 'POST' });
        const d = await r.json();
        if (!d.success) {
            socket.off('meme_sync_output', onOut);
            socket.off('meme_sync_done', onDone);
            if (btn) {
                btn.disabled = false;
                btn.textContent = t.meme_sync_start || 'Download new memes';
            }
            modal.finish(false, d.message || 'Failed to start', []);
        }
    } catch (err) {
        socket.off('meme_sync_output', onOut);
        socket.off('meme_sync_done', onDone);
        if (btn) {
            btn.disabled = false;
            btn.textContent = t.meme_sync_start || 'Download new memes';
        }
        modal.finish(false, 'Request failed: ' + err, []);
    }
}

// The log modal. Built rather than templated because it is transient and owns
// no state once closed; returns the two handles the run needs.
function openMemeSyncModal() {
    const t = window.translations || {};

    document.getElementById('meme-sync-modal')?.remove();

    // Same shell as the other modals (title, corner X, button row), and the X
    // minimizes to a toast the way the update modals do: the sync runs on the
    // device regardless, so the modal is only a view of it.
    const overlay = document.createElement('div');
    overlay.id = 'meme-sync-modal';
    overlay.className = 'confirm-modal-overlay visible';
    document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
    document.body.classList.add('modal-open');

    // system-update-log carries the min-height, so the box opens at full size
    // rather than growing from a thin strip as lines arrive.
    const box = document.createElement('div');
    box.className = 'confirm-modal-dialog system-update-dialog';

    const titleLabel = t.meme_sync_now || 'Fetch latest memes';
    const title = document.createElement('h3');
    title.className = 'confirm-modal-title';
    const icon = document.createElement('img');
    icon.src = '/static/icons/download.svg';
    icon.alt = '';
    icon.className = 'modal-title-icon';
    const titleText = document.createElement('span');
    titleText.textContent = titleLabel;
    title.append(icon, ' ', titleText);

    const log = document.createElement('div');
    log.className = 'system-update-log';
    log.setAttribute('aria-live', 'polite');

    const summary = document.createElement('div');
    summary.className = 'system-update-status';

    const grid = document.createElement('div');
    grid.className = 'meme-sync-added-grid';

    const actions = document.createElement('div');
    actions.className = 'confirm-modal-buttons single';
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'confirm-modal-btn cancel';
    closeBtn.textContent = t.close || 'Close';
    closeBtn.disabled = true;
    actions.appendChild(closeBtn);

    box.append(title, log, summary, grid, actions);
    overlay.appendChild(box);
    document.body.appendChild(overlay);

    const mini = _createMinimizable(overlay, box, 'download', titleLabel);
    closeBtn.addEventListener('click', mini.close);

    // No click-outside-to-close while the run is live: dismissing the only view
    // of it by accident loses the log for a job that takes minutes. The X is the
    // deliberate way out, and keeps the run in view as a toast.
    overlay.addEventListener('click', (e) => {
        if (e.target === overlay && !closeBtn.disabled) mini.close();
    });

    return {
        appendLine(line, isHeader) {
            const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
            const el = isHeader ? document.createElement('strong')
                                : document.createElement('div');
            el.textContent = line;
            log.appendChild(el);
            // Follow the tail only while the reader has not scrolled away.
            if (atBottom) log.scrollTop = log.scrollHeight;
            // Rule lines carry no information; the toast shows the latest real one.
            if (/\S/.test(line) && !/^[=\-\s]+$/.test(line)) mini.report(line.trim());
        },
        finish(ok, message, added) {
            closeBtn.disabled = false;
            summary.classList.add(ok ? 'system-update-success' : 'system-update-error');
            if (!ok) {
                summary.textContent = message;
                mini.fail(message);
                return;
            }
            summary.textContent = added.length
                ? `${t.meme_sync_added || 'New memes downloaded'}: ${added.length}`
                : (t.meme_sync_no_new || 'No new memes - already up to date.');
            mini.succeed(summary.textContent);

            added.forEach(filename => {
                const thumb = document.createElement('img');
                thumb.className = 'meme-sync-added-thumb';
                thumb.loading = 'lazy';
                thumb.alt = filename;
                thumb.title = filename;
                thumb.src = `/api/thumb/${encodeURIComponent(filename)}`;
                thumb.addEventListener('click', () => {
                    if (typeof openMemeModal === 'function') {
                        openMemeModal(filename, `/static/memes/${encodeURIComponent(filename)}`, [], []);
                    }
                });
                grid.appendChild(thumb);
            });
        }
    };
}

// ── Per-OS SSH commands (SSH Access and the meme copy hint) ──────────────
//
// Shells differ in the details that matter here: PowerShell spells the home
// folder $env:USERPROFILE and does not expand * for native programs, macOS has
// pbcopy, and Linux has neither for sure. One choice drives every switch on
// the page and is remembered per browser.
const CLIENT_OS_LIST = [['windows', 'Windows'], ['macos', 'macOS'], ['linux', 'Linux']];
const CLIENT_OS_STORAGE_KEY = 'mempaper.clientOs';
const CLIENT_OS_EVENT = 'mempaper:client-os';
let _clientOs = null;

function getClientOs() {
    if (_clientOs) return _clientOs;
    let saved = null;
    try { saved = localStorage.getItem(CLIENT_OS_STORAGE_KEY); } catch (_) {}
    if (CLIENT_OS_LIST.some(([id]) => id === saved)) {
        _clientOs = saved;
    } else {
        const p = (navigator.userAgentData?.platform || navigator.platform || navigator.userAgent || '').toLowerCase();
        if (p.includes('win')) _clientOs = 'windows';
        else if (p.includes('mac') || p.includes('iphone') || p.includes('ipad')) _clientOs = 'macos';
        else _clientOs = 'linux';
    }
    return _clientOs;
}

function setClientOs(id) {
    _clientOs = id;
    try { localStorage.setItem(CLIENT_OS_STORAGE_KEY, id); } catch (_) {}
    document.dispatchEvent(new CustomEvent(CLIENT_OS_EVENT, { detail: id }));
}

function clientKeyPath(os, keyFile) {
    return os === 'windows' ? `$env:USERPROFILE\\.ssh\\${keyFile}` : `~/.ssh/${keyFile}`;
}

function clientPubKeyCommand(os) {
    if (os === 'windows') return 'Get-Content $env:USERPROFILE\\.ssh\\id_ed25519.pub | Set-Clipboard';
    if (os === 'macos') return 'pbcopy < ~/.ssh/id_ed25519.pub';
    return 'cat ~/.ssh/id_ed25519.pub';
}

function clientOsTip(os) {
    const t = window.translations || {};
    if (os === 'windows') return t.ssh_tip_windows || 'Use PowerShell. Windows 10 and 11 already include ssh and scp.';
    if (os === 'macos') return t.ssh_tip_macos || 'Use the Terminal app.';
    return t.ssh_tip_linux || 'Use any terminal. If ssh or scp is missing, install the openssh-client package.';
}

// Segmented Windows / macOS / Linux switch; onChange runs on every change,
// including one made in another switch on the page.
function createOsToggle(onChange) {
    const t = window.translations || {};
    const toggle = document.createElement('div');
    toggle.className = 'os-toggle';
    toggle.setAttribute('role', 'radiogroup');
    toggle.setAttribute('aria-label', t.os_toggle_label || 'Your operating system');

    const buttons = CLIENT_OS_LIST.map(([id, name]) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'os-toggle-btn';
        btn.setAttribute('role', 'radio');
        btn.dataset.os = id;
        const check = document.createElement('span');
        check.className = 'os-toggle-check';
        check.setAttribute('aria-hidden', 'true');
        btn.append(check, name);
        btn.addEventListener('click', () => setClientOs(id));
        btn.addEventListener('keydown', (e) => {
            if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
            e.preventDefault();
            const i = CLIENT_OS_LIST.findIndex(([o]) => o === id);
            const step = e.key === 'ArrowRight' ? 1 : CLIENT_OS_LIST.length - 1;
            const next = CLIENT_OS_LIST[(i + step) % CLIENT_OS_LIST.length][0];
            setClientOs(next);
            toggle.querySelector(`[data-os="${next}"]`).focus();
        });
        toggle.appendChild(btn);
        return btn;
    });

    const show = (os) => {
        buttons.forEach((btn) => {
            const selected = btn.dataset.os === os;
            btn.classList.toggle('is-selected', selected);
            btn.setAttribute('aria-checked', String(selected));
            btn.tabIndex = selected ? 0 : -1;
        });
    };
    show(getClientOs());
    document.addEventListener(CLIENT_OS_EVENT, (e) => {
        show(e.detail);
        onChange(e.detail);
    });
    return toggle;
}

function createCopyableCode(text) {
    const t = window.translations || {};
    const code = document.createElement('code');
    code.className = 'info-copyable';
    code.title = t.click_to_copy || 'Click to copy';
    code.textContent = text;
    const markCopied = () => {
        code.classList.add('copied');
        setTimeout(() => code.classList.remove('copied'), 2000);
    };
    // navigator.clipboard only exists in secure contexts, and the device is
    // usually reached over plain HTTP on the LAN.
    const fallbackCopy = () => {
        const ta = document.createElement('textarea');
        ta.value = code.textContent;
        ta.style.cssText = 'position:fixed;opacity:0;top:0;left:0;pointer-events:none';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); markCopied(); } catch (_) {}
        ta.remove();
    };
    code.addEventListener('click', () => {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(code.textContent).then(markCopied).catch(fallbackCopy);
        } else {
            fallbackCopy();
        }
    });
    return code;
}

// Numbered list of caption + copyable command; returns one {caption, code}
// handle per step so callers can rewrite them when the OS changes.
function createCommandSteps(count) {
    const list = document.createElement('ol');
    list.className = 'ssh-command-steps';
    const steps = [];
    for (let i = 0; i < count; i++) {
        const li = document.createElement('li');
        const caption = document.createElement('div');
        const code = createCopyableCode('');
        li.append(caption, code);
        list.appendChild(li);
        steps.push({ caption, code });
    }
    return { list, steps };
}

// ── Copy images over SSH (Meme Management and OPSec, under Advanced) ─────
//
// Uploading a large batch through the browser is slow on a Pi; scp straight
// into the folder is not. It relies on a key saved under General > Advanced >
// SSH Access, which is installed for the service user as well, so the setup
// steps live there and this block only links to them.
function jumpToSshAccess() {
    const target = document.querySelector('.ssh-access-section');
    if (!target) return;
    const advanced = target.closest('.advanced-section');
    if (advanced) advanced.classList.add('advanced-section--open');
    const bar = document.querySelector('.sticky-top-bar');
    const top = target.getBoundingClientRect().top + window.pageYOffset - (bar ? bar.offsetHeight : 0) - 8;
    window.scrollTo({ top, behavior: 'smooth' });
    target.classList.remove('ssh-access-highlight');
    void target.offsetWidth;
    target.classList.add('ssh-access-highlight');
    setTimeout(() => target.classList.remove('ssh-access-highlight'), 2000);
}

function createScpSection(kind) {
    const t = window.translations || {};
    const text = kind === 'opsec'
        ? {
            title: t.opsec_scp_title || 'Copy OPSec images via SSH',
            intro: t.opsec_scp_intro || 'For many images at once, copy them from your computer straight into the OPSec folder.',
            copy: t.opsec_scp_step_copy || 'Open a terminal in the folder with your images and copy them all:',
            note: t.opsec_scp_note || 'Use file names without spaces. Copied images show up in the list right away.',
        }
        : {
            title: t.meme_scp_title || 'Copy memes via SSH',
            intro: t.meme_scp_intro || 'For many memes at once, copy them from your computer straight into the meme folder.',
            copy: t.meme_scp_step_copy || 'Open a terminal in the folder with your memes and copy all images:',
            note: t.meme_scp_note || 'Use file names without spaces. Copied memes show up in the list right away.',
        };

    const formGroup = document.createElement('div');
    formGroup.className = 'form-group ssh-commands-group';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = text.title;

    const intro = document.createElement('p');
    intro.className = 'ssh-access-hint';
    intro.textContent = text.intro;

    const tip = document.createElement('p');
    tip.className = 'ssh-access-hint';

    const steps = document.createElement('ol');
    steps.className = 'ssh-command-steps';

    const accessStep = document.createElement('li');
    const link = document.createElement('a');
    link.href = '#';
    link.className = 'ssh-access-link';
    link.textContent = t.scp_step_access_link || 'General → Advanced → SSH Access';
    link.addEventListener('click', (e) => {
        e.preventDefault();
        jumpToSshAccess();
    });
    accessStep.append((t.scp_step_access || 'Copying needs SSH access to the device. Set it up first under') + ' ', link, '.');

    const copyStep = document.createElement('li');
    const copyCaption = document.createElement('div');
    copyCaption.textContent = text.copy;
    const copyCode = createCopyableCode('…');
    copyStep.append(copyCaption, copyCode);
    steps.append(accessStep, copyStep);

    const note = document.createElement('p');
    note.className = 'ssh-access-hint';
    note.textContent = text.note;

    let host = window.location.hostname;
    let target = null;

    // PowerShell does not expand * for native programs, so the image list is
    // built by Get-ChildItem. Elsewhere it comes from ls | grep rather than a
    // glob, because zsh aborts on a glob that matches nothing.
    const scpCommand = (os, dest) => (os === 'windows'
        ? `scp -i ${clientKeyPath(os, 'id_ed25519')} (Get-ChildItem *.png,*.jpg,*.jpeg,*.gif,*.webp -Name) ${dest}`
        : `scp -i ${clientKeyPath(os, 'id_ed25519')} $(ls | grep -iE '\\.(png|jpe?g|gif|webp)$') ${dest}`);

    const render = (os) => {
        tip.textContent = clientOsTip(os);
        copyCode.textContent = target ? scpCommand(os, `${target.user}@${host}:${target.directory}/`) : '…';
    };

    formGroup.append(label, intro, createOsToggle(render), tip, steps, note);
    render(getClientOs());

    fetch(`/api/media-ssh-target/${kind}`)
        .then(r => (r.ok ? r.json() : null))
        .then(d => { if (d && d.user) { target = d; render(getClientOs()); } })
        .catch(() => {});
    fetch('/api/system/lan-ip')
        .then(r => r.json())
        .then(d => { if (d.success) { host = d.ip; render(getClientOs()); } })
        .catch(() => {});

    return formGroup;
}

// ── SSH Access (admin key management) ────────────────────────

function createSshAccessSection() {
    const t = window.translations || {};

    const KEY_TYPE_FILE = {
        'ssh-ed25519':                        'id_ed25519',
        'ssh-rsa':                            'id_rsa',
        'ssh-dss':                            'id_dsa',
        'ecdsa-sha2-nistp256':                'id_ecdsa',
        'ecdsa-sha2-nistp384':                'id_ecdsa',
        'ecdsa-sha2-nistp521':                'id_ecdsa',
        'sk-ssh-ed25519@openssh.com':         'id_ed25519_sk',
        'sk-ecdsa-sha2-nistp256@openssh.com': 'id_ecdsa_sk',
    };
    const VALID_KEY_TYPES = Object.keys(KEY_TYPE_FILE);
    // Use the global _RE_SSH_KEY so _validationMsg() can match by reference
    const SSH_KEY_RE = _RE_SSH_KEY;

    const formGroup = document.createElement('div');
    formGroup.className = 'form-group ssh-access-section';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = t.ssh_access || 'SSH Access';
    formGroup.appendChild(label);

    const wrapper = document.createElement('div');
    wrapper.className = 'ssh-access-wrapper';

    const hint = document.createElement('p');
    hint.className = 'ssh-access-hint';
    hint.textContent = t.ssh_access_intro || 'Add SSH public keys to grant admin SSH access to this device.';

    const osTip = document.createElement('p');
    osTip.className = 'ssh-access-hint';

    const { list: keySteps, steps: [createKeyStep, copyKeyStep] } = createCommandSteps(2);

    const renderKeySteps = (os) => {
        osTip.textContent = clientOsTip(os);
        createKeyStep.caption.textContent = t.ssh_key_step_create
            || 'Create an SSH key on your computer (skip this if you already have one):';
        createKeyStep.code.textContent = 'ssh-keygen -t ed25519 -C "your-name-mempaper"';
        copyKeyStep.caption.textContent = os === 'linux'
            ? (t.ssh_step_add_show || 'Show your public key and paste the whole line below:')
            : (t.ssh_step_add_clip || 'Copy your public key to the clipboard and paste it below:');
        copyKeyStep.code.textContent = clientPubKeyCommand(os);
    };

    const osToggle = createOsToggle((os) => {
        renderKeySteps(os);
        refreshAllCmds();
    });
    renderKeySteps(getClientOs());

    const intro = document.createElement('div');
    intro.className = 'ssh-commands-group';
    intro.append(hint, osToggle, osTip, keySteps);
    wrapper.appendChild(intro);

    // ── Table ─────────────────────────────────────────────────
    const table = document.createElement('table');
    table.className = 'ssh-table';

    const thead = document.createElement('thead');
    const hRow = document.createElement('tr');
    [t.ssh_col_key || 'Public Key', t.ssh_col_connect || 'SSH Connect Command', ''].forEach(txt => {
        const th = document.createElement('th');
        th.textContent = txt;
        hRow.appendChild(th);
    });
    thead.appendChild(hRow);
    table.appendChild(thead);

    const tbody = document.createElement('tbody');
    table.appendChild(tbody);
    wrapper.appendChild(table);

    // ── Add Key button ─────────────────────────────────────────
    const addBtn = document.createElement('button');
    addBtn.type = 'button';
    addBtn.className = 'ssh-add-btn';
    addBtn.textContent = t.ssh_add_key || 'Add Key';
    wrapper.appendChild(addBtn);

    // ── Status message (inline feedback after main save) ───────
    const statusMsg = document.createElement('div');
    statusMsg.className = 'ssh-status-msg';
    wrapper.appendChild(statusMsg);

    formGroup.appendChild(wrapper);

    // ── State ──────────────────────────────────────────────────
    let savedKeys = [];
    let lanIp = null;

    fetch('/api/system/lan-ip')
        .then(r => r.json())
        .then(d => { if (d.success) { lanIp = d.ip; refreshAllCmds(); } })
        .catch(() => {});

    function showStatus(text, isError) {
        statusMsg.textContent = text;
        statusMsg.className = 'ssh-status-msg ' + (isError ? 'ssh-status-error' : 'ssh-status-ok');
        setTimeout(() => { statusMsg.textContent = ''; statusMsg.className = 'ssh-status-msg'; }, 4000);
    }

    function currentKeys() {
        return Array.from(tbody.querySelectorAll('.ssh-key-input'))
            .map(inp => inp.value.trim())
            .filter(v => v);
    }

    function buildSshCmd(keyLine) {
        const host = lanIp || window.location.hostname;
        const parts = keyLine.trim().split(/\s+/);
        const keyFile = KEY_TYPE_FILE[parts[0]] || 'id_ed25519';
        return `ssh -i ${clientKeyPath(getClientOs(), keyFile)} pi@${host}`;
    }

    function updateCmdCell(cmdCell, keyText) {
        cmdCell.innerHTML = '';
        if (!keyText) return;
        const parts = keyText.trim().split(/\s+/);
        if (!VALID_KEY_TYPES.includes(parts[0]) || !parts[1]) {
            const hint = document.createElement('span');
            hint.className = 'ssh-unsaved-hint';
            hint.textContent = '…';
            cmdCell.appendChild(hint);
            return;
        }
        const cmd = buildSshCmd(keyText);
        const code = document.createElement('code');
        code.className = 'ssh-connect-cmd';
        code.textContent = cmd;
        code.title = t.click_to_copy || 'Click to copy';
        code.addEventListener('click', () => {
            const copy = () => {
                const ta = document.createElement('textarea');
                ta.value = cmd;
                ta.style.cssText = 'position:fixed;opacity:0;top:0;left:0;pointer-events:none';
                document.body.appendChild(ta);
                ta.focus(); ta.select();
                try { document.execCommand('copy'); } catch (_) {}
                document.body.removeChild(ta);
                code.classList.add('copied');
                setTimeout(() => code.classList.remove('copied'), 2000);
            };
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(cmd)
                    .then(() => { code.classList.add('copied'); setTimeout(() => code.classList.remove('copied'), 2000); })
                    .catch(copy);
            } else {
                copy();
            }
        });
        cmdCell.appendChild(code);
    }

    function refreshAllCmds() {
        tbody.querySelectorAll('tr').forEach(tr => {
            const inp = tr.querySelector('.ssh-key-input');
            const cmdCell = tr.querySelector('.ssh-cell-cmd');
            if (inp && cmdCell) updateCmdCell(cmdCell, inp.value.trim());
        });
    }

    function addRow(keyValue) {
        const tr = document.createElement('tr');

        // Col 1: editable key input
        const keyCell = document.createElement('td');
        keyCell.className = 'ssh-cell-key';
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'ssh-key-input';
        inp.value = keyValue || '';
        inp.placeholder = t.ssh_key_placeholder || 'ssh-ed25519 AAAA…';
        inp.spellcheck = false;
        inp.autocomplete = 'off';
        keyCell.appendChild(inp);
        tr.appendChild(keyCell);

        // Col 2: derived connect command
        const cmdCell = document.createElement('td');
        cmdCell.className = 'ssh-cell-cmd';
        updateCmdCell(cmdCell, keyValue || '');
        tr.appendChild(cmdCell);

        // Col 3: delete
        const actCell = document.createElement('td');
        actCell.className = 'ssh-cell-actions';
        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'ssh-remove-btn';
        removeBtn.title = t.remove || 'Remove';
        removeBtn.innerHTML = '<img src="/static/icons/delete.svg" alt="Remove" class="table-delete-icon" />';
        removeBtn.addEventListener('click', () => { tr.remove(); _updateFormValidity(); _checkDirty(); });
        actCell.appendChild(removeBtn);
        tr.appendChild(actCell);

        inp.addEventListener('input', () => {
            _validateInput(inp, SSH_KEY_RE, true);
            updateCmdCell(cmdCell, inp.value.trim());
        });
        inp.addEventListener('paste', () => {
            setTimeout(() => {
                inp.value = inp.value.trim();
                _validateInput(inp, SSH_KEY_RE, true);
                updateCmdCell(cmdCell, inp.value);
            }, 0);
        });

        if (inp.value) _validateInput(inp, SSH_KEY_RE, true);
        tbody.appendChild(tr);
        return inp;
    }

    addBtn.addEventListener('click', () => {
        const inp = addRow('');
        inp.focus();
    });

    // Expose dirty-check so _checkDirty() can reflect SSH changes without snapshot timing issues
    window._sshIsDirty = () => JSON.stringify(currentKeys()) !== JSON.stringify(savedKeys);

    // Register hook so the main Save button also saves SSH keys
    window._sshSaveHook = async () => {
        const keys = currentKeys();
        if (JSON.stringify(keys) === JSON.stringify(savedKeys)) return; // no change
        for (const key of keys) {
            if (!SSH_KEY_RE.test(key)) {
                showStatus((t.ssh_invalid_key || 'Invalid SSH key') + ': ' + key.slice(0, 40) + '…', true);
                throw new Error('Invalid SSH key');
            }
        }
        const resp = await fetch('/api/system/ssh-keys', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ keys })
        });
        const data = await resp.json();
        if (data.success) {
            savedKeys = [...keys];
            showStatus(`${data.key_count} ${t.ssh_keys_saved || 'key(s) saved.'}`, false);
        } else {
            showStatus(data.error || t.ssh_save_error || 'Failed to save SSH keys.', true);
            throw new Error(data.error || 'Failed to save SSH keys');
        }
    };

    // Load existing keys
    fetch('/api/system/ssh-keys')
        .then(r => r.json())
        .then(data => {
            if (data.success && Array.isArray(data.keys)) {
                savedKeys = [...data.keys];
                savedKeys.forEach(key => addRow(key));
            }
        })
        .catch(() => {});

    return formGroup;
}

// ── Device Control (Restart / Reboot) ────────────────────────

function createFactoryResetSection() {
    const t = window.translations || {};
    const formGroup = document.createElement('div');
    formGroup.className = 'form-group device-control-section';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = t.factory_reset || 'Factory Reset';
    formGroup.appendChild(label);

    const description = document.createElement('div');
    description.className = 'form-description';
    description.textContent = t.factory_reset_desc ||
        'Erase everything on this device and return it to delivery state. ' +
        'For passing the device on, or starting again from scratch.';
    formGroup.appendChild(description);

    const wrapper = document.createElement('div');
    wrapper.className = 'update-wrapper device-control-wrapper';

    const resetBtn = document.createElement('button');
    resetBtn.type = 'button';
    resetBtn.className = 'device-control-btn device-control-btn-danger';
    resetBtn.innerHTML = '<span class="device-control-icon"><span style="display:inline-block;width:18px;height:18px;background-color:currentColor;-webkit-mask-image:url(\'/static/icons/reset.svg\');mask-image:url(\'/static/icons/reset.svg\');-webkit-mask-size:contain;mask-size:contain;-webkit-mask-repeat:no-repeat;mask-repeat:no-repeat;vertical-align:middle"></span></span> ' +
        (t.factory_reset || 'Factory Reset');

    _registerUpdateLockable(resetBtn);
    resetBtn.addEventListener('click', async () => {
        const detail = _buildFactoryResetDetail();
        const ok = await showConfirmModal({
            title: t.factory_reset || 'Factory Reset',
            message: t.factory_reset_confirm ||
                'This cannot be undone. Everything below is erased, and the device powers off when it is done.',
            detail: detail,
            confirmText: t.factory_reset_do || 'Erase and power off',
            cancelText: t.cancel || 'Cancel',
            danger: true,
            icon: '/static/icons/reset.svg',
        });
        if (!ok) return;
        _performFactoryReset(detail.getOptions());
    });

    wrapper.appendChild(resetBtn);
    formGroup.appendChild(wrapper);
    return formGroup;
}

// What the reset takes with it, spelled out. A destructive action confirmed by
// a sentence alone asks the operator to remember what it covers; this is the
// list, so the answer is on screen at the moment of deciding.
function _buildFactoryResetDetail() {
    const t = window.translations || {};
    const wrap = document.createElement('div');
    wrap.className = 'modal-detail';

    const list = document.createElement('ul');
    list.className = 'factory-reset-list';
    const items = [
        t.factory_reset_item_wifi || 'All saved Wi-Fi networks',
        t.factory_reset_item_admins || 'All admin accounts and their passwords',
        t.factory_reset_item_data || 'Wallet addresses, Bitaxe miners, donation history and every cache',
        t.factory_reset_item_settings || 'Every setting, back to its default - theming, mempool host, schedules',
    ];
    // Only where it is actually on. Naming a feature nobody switched on says
    // nothing about what this reset will do to their device.
    if ((window.currentConfig || {}).tang_enabled) {
        items.push(t.factory_reset_item_tang ||
            'The sealed data is removed before network encryption is turned off');
    }
    items.push(
        t.factory_reset_item_ssh || 'The SSH keys this device manages',
        t.factory_reset_item_screen || 'The panel returns to the delivery screen',
        t.factory_reset_item_power || 'The device powers itself off at the end',
    );
    items.forEach(text => {
        const li = document.createElement('li');
        li.textContent = text;
        list.appendChild(li);
    });
    wrap.appendChild(list);

    // The pictures are the one part that is a choice. Both default to keeping:
    // the meme library is thousands of files that would have to come back over
    // Tor, and someone resetting to hand the device on can say so here rather
    // than have the decision made for them. Each switch is labelled with what
    // it will do, so the state is readable without reading the position.
    const memes = _buildResetChoice(
        t.factory_reset_keep_memes || 'Keep meme images',
        t.factory_reset_delete_memes || 'Delete all meme images');
    const opsec = _buildResetChoice(
        t.factory_reset_keep_opsec || 'Keep OPSec images',
        t.factory_reset_delete_opsec || 'Delete all OPSec images');
    wrap.appendChild(memes);
    wrap.appendChild(opsec);

    const note = document.createElement('p');
    note.className = 'factory-reset-note';
    note.textContent = t.factory_reset_note ||
        'Afterwards, disconnect and reconnect the power. The device starts its setup hotspot ' +
        'again, and the panel shows the network and password for joining it.';
    wrap.appendChild(note);

    // Read after the dialog resolves: the element outlives the modal in the
    // caller's closure, so the switch positions are still there to be asked.
    wrap.getOptions = () => ({
        delete_memes: memes.getValue(),
        delete_opsec: opsec.getValue(),
    });

    return wrap;
}

// A switch whose own label says what it is about to do. Same classes as the
// settings form's switches so it reads as the same control.
function _buildResetChoice(offLabel, onLabel) {
    const row = document.createElement('div');
    row.className = 'boolean-switch factory-reset-choice';

    const switchEl = document.createElement('div');
    switchEl.className = 'switch';
    const thumb = document.createElement('div');
    thumb.className = 'switch-thumb';
    switchEl.appendChild(thumb);

    const label = document.createElement('span');
    label.textContent = offLabel;

    switchEl.addEventListener('click', () => {
        const on = switchEl.classList.toggle('active');
        label.textContent = on ? onLabel : offLabel;
        row.classList.toggle('factory-reset-choice--destructive', on);
    });

    row.appendChild(switchEl);
    row.appendChild(label);
    row.getValue = () => switchEl.classList.contains('active');
    return row;
}

// Like _performShutdown, with a longer clock: the delivery image has to be
// rendered and pushed to the panel before the power goes, and a full-screen
// e-ink refresh on the 13.3 inch panel is most of a minute by itself.
function _performFactoryReset(options) {
    const t = window.translations || {};

    window._shuttingDown = true;
    if (window.configSocket) {
        window.configSocket.disconnect();
    }

    fetch('/api/system/factory-reset', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(options || {}),
    }).catch(() => { /* the connection drops with the device */ });

    const overlay = document.createElement('div');
    overlay.className = 'confirm-modal-overlay';
    document.documentElement.style.setProperty('--scroll-y', '-' + window.scrollY + 'px');
    document.body.classList.add('modal-open');

    const dialog = document.createElement('div');
    dialog.className = 'confirm-modal-dialog';

    const heading = document.createElement('h3');
    heading.className = 'confirm-modal-title';
    const headingIcon = document.createElement('img');
    headingIcon.src = '/static/icons/reset.svg';
    headingIcon.alt = '';
    headingIcon.className = 'modal-title-icon';
    heading.append(headingIcon, ' ', t.factory_reset || 'Factory Reset');

    const countdown = document.createElement('div');
    countdown.className = 'restart-countdown';

    // An upper bound, not a wait. The device powers itself off as soon as the
    // panel has finished - about five seconds after the last waveform, plus
    // systemd's own shutdown - so on a 7.3" panel it is usually gone with
    // ~40s still showing here. Measured at ~110s end to end there; the budget
    // covers a 13.3" panel's slower full refresh and a cold first render.
    // Reaching zero early is the one thing it must not do: that would invite
    // pulling the plug mid-refresh.
    const resetSeconds = 180;

    const countdownNumber = document.createElement('div');
    countdownNumber.className = 'restart-countdown-number';
    countdownNumber.textContent = _fmtCountdown(resetSeconds);

    const countdownLabel = document.createElement('div');
    countdownLabel.className = 'restart-countdown-label';
    countdownLabel.textContent = t.factory_reset_running ||
        'Erasing, updating the panel, then powering off by itself. Leave the power ' +
        'connected until the panel stops changing.';

    const progressBar = document.createElement('div');
    progressBar.className = 'restart-progress-bar';
    const progressFill = document.createElement('div');
    progressFill.className = 'restart-progress-fill';
    progressBar.appendChild(progressFill);

    countdown.appendChild(countdownNumber);
    countdown.appendChild(countdownLabel);

    dialog.appendChild(heading);
    dialog.appendChild(countdown);
    dialog.appendChild(progressBar);
    overlay.appendChild(dialog);
    document.body.appendChild(overlay);

    requestAnimationFrame(() => overlay.classList.add('visible'));

    let remaining = resetSeconds;
    const interval = setInterval(() => {
        remaining--;
        if (remaining >= 0) {
            countdownNumber.textContent = _fmtCountdown(remaining);
            progressFill.style.transform = 'scaleX(' + (1 - remaining / resetSeconds) + ')';
        }
        if (remaining <= 0) {
            clearInterval(interval);
            countdownNumber.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" class="restart-check-icon" viewBox="0 -960 960 960" fill="#28a745"><path d="M382-240 154-468l57-57 171 171 367-367 57 57-424 424Z"/></svg>';
            countdownNumber.classList.add('restart-countdown-success');
            countdownLabel.textContent = t.factory_reset_done ||
                'Safe to disconnect the power. Reconnect it to start setup mode.';
            progressFill.style.transform = 'scaleX(1)';
        }
    }, 1000);
}

function createDeviceControlSection() {
    const t = window.translations || {};
    const formGroup = document.createElement('div');
    formGroup.className = 'form-group device-control-section';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.textContent = t.device_control || 'Device Control';
    formGroup.appendChild(label);

    const wrapper = document.createElement('div');
    wrapper.className = 'update-wrapper device-control-wrapper';

    // Restart Service button
    const restartBtn = document.createElement('button');
    restartBtn.type = 'button';
    restartBtn.className = 'device-control-btn';
    restartBtn.innerHTML = `<span class="device-control-icon"><svg xmlns="http://www.w3.org/2000/svg" height="18px" viewBox="0 -960 960 960" width="18px" fill="currentColor"><path d="M480-160q-134 0-227-93t-93-227q0-134 93-227t227-93q69 0 132 28.5T720-690v-110h80v280H520v-80h168q-32-56-87.5-88T480-720q-100 0-170 70t-70 170q0 100 70 170t170 70q77 0 139-44t87-116h84q-28 106-114 173t-196 67Z"/></svg></span> ${t.restart_service || 'Restart Service'}`;

    _registerUpdateLockable(restartBtn);
    restartBtn.addEventListener('click', async () => {
        const ok = await showConfirmModal({
            title: t.restart_service || 'Restart Service',
            message: t.restart_service_confirm || 'Restart the mempaper service? The page will reload when the service is back.',
            confirmText: t.restart || 'Restart',
            cancelText: t.cancel || 'Cancel',
            icon: '/static/icons/restart.svg',
        });
        if (!ok) return;
        _performSystemAction('/api/system/restart-service', t.restart_service || 'Restart Service', 25);
    });

    // Reboot Device button
    const rebootBtn = document.createElement('button');
    rebootBtn.type = 'button';
    rebootBtn.className = 'device-control-btn device-control-btn-danger';
    rebootBtn.innerHTML = `<span class="device-control-icon"><svg xmlns="http://www.w3.org/2000/svg" height="18px" viewBox="0 -960 960 960" width="18px" fill="currentColor"><path d="M324-111.5Q251-143 197-197t-85.5-127Q80-397 80-480t31.5-156Q143-709 197-763t127-85.5Q397-880 480-880t156 31.5Q709-817 763-763t85.5 127Q880-563 880-480t-31.5 156Q817-251 763-197t-127 85.5Q563-80 480-80t-156-31.5ZM707-253q93-93 93-227t-93-227q-93-93-227-93t-227 93q-93 93-93 227t93 227q93 93 227 93t227-93Zm-57-57q70-70 70-170 0-51-19-94.5T650-650l-57 57q22 22 34.5 51t12.5 62q0 66-47 113t-113 47q-66 0-113-47t-47-113q0-33 12.5-62t34.5-51l-57-57q-32 32-51 75.5T240-480q0 100 70 170t170 70q100 0 170-70ZM440-480h80v-240h-80v240Zm40 0Z"/></svg></span> ${t.reboot_device || 'Reboot Device'}`;

    _registerUpdateLockable(rebootBtn);
    rebootBtn.addEventListener('click', async () => {
        const ok = await showConfirmModal({
            title: t.reboot_device || 'Reboot Device',
            message: t.reboot_device_confirm || 'Reboot the entire device? This can take a couple of minutes (Wi-Fi reconnect time varies). The page will reload when the service is back.',
            confirmText: t.reboot || 'Reboot',
            cancelText: t.cancel || 'Cancel',
            danger: true,
            icon: '/static/icons/reboot.svg',
        });
        if (!ok) return;
        // A full device reboot (OS boot + service startup + Wi-Fi reconnect) can run
        // noticeably longer than a plain service restart, but how long varies a lot
        // run to run (Wi-Fi/DNS reconnect is the long pole and isn't consistent) — so
        // start checking for real early (30s in) rather than waiting almost the whole
        // estimate, and give polling a long runway after that before giving up with
        // "Service not responding".
        _performSystemAction('/api/system/reboot', t.reboot_device || 'Reboot Device', 180, 270, 30);
    });

    // Shutdown / Power Off button
    const shutdownBtn = document.createElement('button');
    shutdownBtn.type = 'button';
    shutdownBtn.className = 'device-control-btn device-control-btn-danger';
    shutdownBtn.innerHTML = `<span class="device-control-icon"><span style="display:inline-block;width:18px;height:18px;background-color:currentColor;-webkit-mask-image:url('/static/icons/power_off.svg');mask-image:url('/static/icons/power_off.svg');-webkit-mask-size:contain;mask-size:contain;-webkit-mask-repeat:no-repeat;mask-repeat:no-repeat;vertical-align:middle"></span></span> ${t.shutdown_device || 'Shutdown'}`;

    _registerUpdateLockable(shutdownBtn);
    shutdownBtn.addEventListener('click', async () => {
        const ok = await showConfirmModal({
            title: t.shutdown_device || 'Shutdown Device',
            message: t.shutdown_device_confirm ||
                'Shut down the device completely? Unlike reboot, it will NOT start back up on its own — ' +
                'you\'ll need to disconnect and reconnect power (or use a physical power switch) to turn it back on.',
            confirmText: t.shutdown || 'Shut Down',
            cancelText: t.cancel || 'Cancel',
            danger: true,
            icon: '/static/icons/power_off.svg',
        });
        if (!ok) return;
        _performShutdown();
    });

    wrapper.appendChild(restartBtn);
    wrapper.appendChild(rebootBtn);
    wrapper.appendChild(shutdownBtn);
    formGroup.appendChild(wrapper);
    return formGroup;
}

// Shutdown has no "come back online" phase to poll for, unlike restart/reboot —
// it counts down to an estimated safe-to-unplug point and then stops, and tells
// the rest of the page's reconnect logic to give up entirely (see _shuttingDown
// guards on attemptConfigReconnect and the visibilitychange handler).
function _performShutdown() {
    const t = window.translations || {};

    window._shuttingDown = true;
    if (window.configSocket) {
        window.configSocket.disconnect();
    }

    fetch('/api/system/shutdown', { method: 'POST', credentials: 'same-origin' })
        .catch(() => { /* connection will drop shortly regardless */ });

    const overlay = document.createElement('div');
    overlay.className = 'confirm-modal-overlay';
    document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
    document.body.classList.add('modal-open');

    const dialog = document.createElement('div');
    dialog.className = 'confirm-modal-dialog';

    const heading = document.createElement('h3');
    heading.className = 'confirm-modal-title';
    heading.innerHTML = `<img src="/static/icons/power_off.svg" alt="" class="modal-title-icon"> ${t.shutdown_device || 'Shutdown Device'}`;

    const countdown = document.createElement('div');
    countdown.className = 'restart-countdown';

    // Estimated time for a clean shutdown to actually finish (services stopped,
    // filesystems synced/unmounted) — generous relative to mempaper.service's own
    // 10s TimeoutStopSec, to leave real margin before telling the user it's safe.
    const shutdownSeconds = 30;

    const countdownNumber = document.createElement('div');
    countdownNumber.className = 'restart-countdown-number';
    countdownNumber.textContent = _fmtCountdown(shutdownSeconds);

    const countdownLabel = document.createElement('div');
    countdownLabel.className = 'restart-countdown-label';
    countdownLabel.textContent = t.shutting_down || 'Shutting down…';

    const progressBar = document.createElement('div');
    progressBar.className = 'restart-progress-bar';
    const progressFill = document.createElement('div');
    progressFill.className = 'restart-progress-fill';
    progressBar.appendChild(progressFill);

    countdown.appendChild(countdownNumber);
    countdown.appendChild(countdownLabel);

    dialog.appendChild(heading);
    dialog.appendChild(countdown);
    dialog.appendChild(progressBar);
    overlay.appendChild(dialog);
    document.body.appendChild(overlay);

    requestAnimationFrame(() => overlay.classList.add('visible'));

    let remaining = shutdownSeconds;
    const interval = setInterval(() => {
        remaining--;
        if (remaining >= 0) {
            countdownNumber.textContent = _fmtCountdown(remaining);
            progressFill.style.transform = 'scaleX(' + (1 - remaining / shutdownSeconds) + ')';
        }
        if (remaining <= 0) {
            clearInterval(interval);
            countdownNumber.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" class="restart-check-icon" viewBox="0 -960 960 960" fill="#28a745"><path d="M382-240 154-468l57-57 171 171 367-367 57 57-424 424Z"/></svg>';
            countdownNumber.classList.add('restart-countdown-success');
            countdownLabel.textContent = t.safe_to_disconnect || 'It is now safe to disconnect the power.';
            progressFill.style.transform = 'scaleX(1)';
        }
    }, 1000);
}

function _performSystemAction(apiUrl, title, estimatedSeconds, maxPollAttempts, pollStartSeconds) {
    // Show countdown modal immediately so the user sees feedback right away
    _showRestartCountdown(title, estimatedSeconds, null, null, null, null, null, maxPollAttempts, pollStartSeconds);

    // Fire the API call (response may never arrive if the service restarts)
    fetch(apiUrl, { method: 'POST', credentials: 'same-origin' })
        .then(r => r.json())
        .then(data => {
            if (!data.success) {
                // Remove the countdown overlay and show error instead
                const countdownOverlay = document.querySelector('.confirm-modal-overlay');
                if (countdownOverlay) {
                    countdownOverlay.classList.remove('visible');
                    setTimeout(() => countdownOverlay.remove(), 200);
                    document.body.classList.remove('modal-open');
                    var _sy = document.documentElement.style.getPropertyValue('--scroll-y');
                    document.documentElement.style.removeProperty('--scroll-y');
                    window.scrollTo(0, parseInt(_sy || '0') * -1);
                }
                showAlertModal({ title: data.error || 'Action failed' });
            }
        })
        .catch(() => { /* Service restarted – countdown is already showing */ });
}

function _fmtCountdown(secs) {
    if (secs < 60) return String(secs);
    const m = Math.floor(secs / 60);
    const s = secs % 60;
    return m + ':' + String(s).padStart(2, '0');
}

function _showRestartCountdown(title, estimatedSeconds, updateTag, rollbackTag, rollbackCommit, oldStarted, updateBtn, maxPollAttempts, pollStartSeconds) {
    const t = window.translations || {};
    const overlay = document.createElement('div');
    overlay.className = 'confirm-modal-overlay';

    // Prevent background scrolling while modal is open
    document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
    document.body.classList.add('modal-open');

    const dialog = document.createElement('div');
    dialog.className = 'confirm-modal-dialog';

    const heading = document.createElement('h3');
    heading.className = 'confirm-modal-title';
    heading.innerHTML = title;

    const countdown = document.createElement('div');
    countdown.className = 'restart-countdown';

    const countdownNumber = document.createElement('div');
    countdownNumber.className = 'restart-countdown-number';
    countdownNumber.textContent = _fmtCountdown(estimatedSeconds);

    const countdownLabel = document.createElement('div');
    countdownLabel.className = 'restart-countdown-label';
    countdownLabel.textContent = t.waiting_for_service || 'Waiting for service...';

    const progressBar = document.createElement('div');
    progressBar.className = 'restart-progress-bar';
    const progressFill = document.createElement('div');
    progressFill.className = 'restart-progress-fill';
    progressBar.appendChild(progressFill);

    countdown.appendChild(countdownNumber);
    countdown.appendChild(countdownLabel);

    dialog.appendChild(heading);
    dialog.appendChild(countdown);
    dialog.appendChild(progressBar);
    overlay.appendChild(dialog);
    document.body.appendChild(overlay);

    requestAnimationFrame(() => overlay.classList.add('visible'));

    let remaining = estimatedSeconds;
    let elapsed = 0;
    let polling = false;
    // How long to let the countdown run before checking for real, as an elapsed
    // time from the click — NOT relative to the countdown's own length. Polling
    // start must stay independent of the displayed estimate: if it were pinned to
    // "N seconds before the countdown ends", a long/generous estimate (e.g. a
    // reboot's ~3 min, which allows for slow Wi-Fi reconnects) would delay the
    // first real check for just as long, even on a run that actually comes back
    // in a fraction of that time — the modal would sit there doing nothing
    // while the device is already reachable.
    const pollStartElapsed = pollStartSeconds != null ? pollStartSeconds : Math.max(estimatedSeconds - 10, 0);

    const interval = setInterval(() => {
        remaining--;
        elapsed++;
        if (remaining >= 0) {
            countdownNumber.textContent = _fmtCountdown(remaining);
            progressFill.style.transform = 'scaleX(' + (1 - remaining / estimatedSeconds) + ')';
        }

        // Start early background polling once enough time has passed to make an
        // attempt worthwhile — independent of when the countdown display ends.
        if (elapsed >= pollStartElapsed && !polling) {
            polling = true;
            _pollForService(overlay, countdownNumber, countdownLabel, progressFill, interval, updateTag, rollbackTag, rollbackCommit, oldStarted, updateBtn, maxPollAttempts);
        }

        // Switch to spinner UI once countdown reaches 0 (only once to preserve animation)
        if (remaining === 0) {
            countdownLabel.textContent = t.checking_service || 'Checking service...';
            countdownNumber.innerHTML = '<div class="restart-spinner"></div>';
        }
    }, 1000);
}

function _pollForService(overlay, countdownNumber, countdownLabel, progressFill, countdownInterval, updateTag, rollbackTag, rollbackCommit, oldStarted, updateBtn, maxPollAttempts, mini) {
    const t = window.translations || {};
    let attempts = 0;
    const maxAttempts = maxPollAttempts || 60;
    let settled = false; // guards against duplicate terminal handling from throttled/queued ticks

    const pollInterval = setInterval(async () => {
        if (settled) return;
        attempts++;
        try {
            const resp = await fetch('/api/health', { cache: 'no-store' });
            if (settled) return; // another (overlapping) tick already reached a terminal state
            if (resp.ok) {
                const hData = await resp.json();

                // For update restarts: ensure this is a NEW process
                if (oldStarted && hData.started && hData.started <= oldStarted) return;

                // For update restarts: verify the new version (best-effort — skip on error, accept after 10 attempts)
                if (updateTag && attempts <= 10) {
                    try {
                        const vResp = await fetch('/api/update/current', { cache: 'no-store' });
                        if (vResp.ok) {
                            const vData = await vResp.json();
                            if (vData.current_tag !== updateTag) return;
                        }
                    } catch (_) { /* version endpoint not ready yet — accept health as sufficient */ }
                }
                if (settled) return; // another (overlapping) tick already reached a terminal state

                settled = true;
                clearInterval(pollInterval);
                clearInterval(countdownInterval);
                countdownNumber.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" class="restart-check-icon" viewBox="0 -960 960 960" fill="#28a745"><path d="M382-240 154-468l57-57 171 171 367-367 57 57-424 424Z"/></svg>';
                countdownNumber.classList.add('restart-countdown-success');
                countdownLabel.textContent = t.service_back_online || 'Service is back online!';
                progressFill.style.transform = 'scaleX(1)';
                if (mini) mini.succeed(countdownLabel.textContent);
                document.body.classList.remove('modal-open');
                var _sy = document.documentElement.style.getPropertyValue('--scroll-y');
                document.documentElement.style.removeProperty('--scroll-y');
                window.scrollTo(0, parseInt(_sy || '0') * -1);
                const isReboot = !!(window._pageLoadBootId && hData.boot_id && hData.boot_id !== window._pageLoadBootId);
                setTimeout(() => _reloadAfterRestart(updateTag, isReboot), 500);
                return;
            }
        } catch (_) {}

        if (settled) return; // another (overlapping) tick already reached a terminal state
        if (attempts >= maxAttempts) {
            settled = true;
            clearInterval(pollInterval);
            clearInterval(countdownInterval);
            countdownNumber.innerHTML = '<span style="display:inline-block;width:0.85em;height:0.85em;background-color:var(--danger,#ef4444);-webkit-mask-image:url(\'/static/icons/error.svg\');mask-image:url(\'/static/icons/error.svg\');-webkit-mask-size:contain;mask-size:contain;-webkit-mask-repeat:no-repeat;mask-repeat:no-repeat;vertical-align:middle"></span>';
            countdownNumber.classList.add('restart-countdown-error');
            countdownLabel.textContent = t.service_not_responding || 'Service not responding. Try refreshing manually.';
            progressFill.style.transform = 'scaleX(1)';
            progressFill.classList.add('restart-progress-error');
            if (mini) mini.fail(countdownLabel.textContent);

            const dialogEl = overlay.querySelector('.confirm-modal-dialog');

            // For update failures: show SSH rollback info
            if (updateTag && rollbackTag) {
                _appendUpdateFailureInfo(dialogEl, rollbackTag, rollbackCommit);
                if (updateBtn) {
                    updateBtn.disabled = false;
                    updateBtn.textContent = t.update_now || 'Update';
                }
                _unlockAfterUpdate();
            }

            // Add dismiss button
            const dismissBtn = document.createElement('button');
            dismissBtn.className = 'confirm-modal-btn confirm';
            dismissBtn.textContent = t.dismiss || 'Dismiss';
            dismissBtn.style.marginTop = '16px';
            dismissBtn.addEventListener('click', () => {
                if (mini) { mini.close(); return; }
                document.body.classList.remove('modal-open');
                var _sy = document.documentElement.style.getPropertyValue('--scroll-y');
                document.documentElement.style.removeProperty('--scroll-y');
                window.scrollTo(0, parseInt(_sy || '0') * -1);
                overlay.classList.remove('visible');
                setTimeout(() => overlay.remove(), 200);
            });
            dialogEl.appendChild(dismissBtn);
        }
    }, 1000);
}

// `endpoint` selects which apt run this drives. Both stream the same
// apt_output/apt_done events and share this whole modal, because from the log's
// point of view they are the same operation with a different command list —
// only the route and the heading differ.
function _startSystemUpdate(btn, endpoint, heading_) {
    const url = endpoint || '/api/system/update-packages';
    btn.disabled = true;
    btn.textContent = window.translations?.updating || 'Updating...';

    // Create modal overlay with log output
    const overlay = document.createElement('div');
    overlay.className = 'confirm-modal-overlay';
    overlay.id = 'system-update-overlay';
    document.documentElement.style.setProperty('--scroll-y', `-${window.scrollY}px`);
    document.body.classList.add('modal-open');

    const dialog = document.createElement('div');
    dialog.className = 'confirm-modal-dialog system-update-dialog';

    const heading = document.createElement('h3');
    heading.className = 'confirm-modal-title';
    const titleText = heading_ || window.translations?.system_update || 'System Update';
    heading.innerHTML = `<img src="/static/icons/update.svg" alt="" class="modal-title-icon"> ${titleText}`;

    const phaseBar = document.createElement('div');
    phaseBar.className = 'system-update-phase';
    phaseBar.textContent = window.translations?.fetching_package_list || 'Fetching package list...';

    const progressBar = document.createElement('div');
    progressBar.className = 'update-progress-bar-container';
    progressBar.innerHTML = '<div class="update-progress-bar update-progress-bar-indeterminate"></div>';

    const statusBar = document.createElement('div');
    statusBar.className = 'system-update-status';
    statusBar.textContent = window.translations?.running || 'Running...';

    const detailsToggle = document.createElement('button');
    detailsToggle.className = 'update-details-toggle';
    detailsToggle.textContent = window.translations?.show_details || 'Show details';
    detailsToggle.addEventListener('click', () => {
        logArea.classList.toggle('update-log-visible');
        logArea.classList.toggle('update-log-hidden');
        detailsToggle.textContent = logArea.classList.contains('update-log-visible')
            ? (window.translations?.hide_details || 'Hide details')
            : (window.translations?.show_details || 'Show details');
    });

    const logArea = document.createElement('pre');
    logArea.className = 'system-update-log update-log-hidden';
    logArea.textContent = '';

    const closeBtn = document.createElement('button');
    closeBtn.className = 'confirm-modal-btn confirm';
    closeBtn.textContent = window.translations?.close || 'Close';
    closeBtn.style.display = 'none';

    const buttons = document.createElement('div');
    buttons.className = 'confirm-modal-buttons';
    buttons.appendChild(closeBtn);

    dialog.appendChild(heading);
    dialog.appendChild(phaseBar);
    dialog.appendChild(progressBar);
    dialog.appendChild(statusBar);
    dialog.appendChild(detailsToggle);
    dialog.appendChild(logArea);
    dialog.appendChild(buttons);
    overlay.appendChild(dialog);
    document.body.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('visible'));

    const mini = _createMinimizable(overlay, dialog, 'update', titleText);
    mini.report(phaseBar.textContent);
    closeBtn.addEventListener('click', mini.close);

    // Listen for SocketIO events
    const socket = window.configSocket;
    if (!socket) {
        logArea.textContent = 'Error: no socket connection';
        statusBar.textContent = 'Failed';
        closeBtn.style.display = '';
        btn.disabled = false;
        btn.textContent = window.translations?.update_packages || 'Update';
        _unlockAfterUpdate();
        mini.fail(statusBar.textContent);
        return;
    }
    _lockForUpdate(btn);

    function _stopAptProgressBar() {
        const bar = progressBar.querySelector('.update-progress-bar');
        if (bar) {
            bar.classList.remove('update-progress-bar-indeterminate');
            bar.classList.add('update-progress-bar-done');
        }
    }

    function onAptOutput(data) {
        if (data.header) {
            const b = document.createElement('strong');
            b.textContent = data.line;
            logArea.appendChild(b);
            logArea.appendChild(document.createTextNode('\n'));
        } else {
            logArea.appendChild(document.createTextNode(data.line + '\n'));
        }
        var atBottom = logArea.scrollHeight - logArea.scrollTop - logArea.clientHeight < 40;
        if (atBottom) logArea.scrollTop = logArea.scrollHeight;
        const phaseLabels = {
            prepare:  window.translations?.remounting_filesystem || 'Remounting filesystem\u2026',
            update:   window.translations?.fetching_package_list || 'Fetching package list (apt update)\u2026',
            upgrade:  window.translations?.installing_upgrades || 'Installing upgrades (apt upgrade)\u2026',
            deps:     window.translations?.installing_mempaper_deps || 'Installing mempaper dependencies\u2026',
            cleanup:  window.translations?.restoring_readonly || 'Restoring read-only filesystem\u2026',
            fullupgrade: window.translations?.running_full_upgrade || 'Running full upgrade (apt full-upgrade)\u2026',
            autoremove:  window.translations?.removing_orphans || 'Removing packages nothing needs any more\u2026',
            verify:      window.translations?.verifying_system || 'Verifying nothing is left to upgrade\u2026',
        };
        if (data.phase && phaseLabels[data.phase]) {
            phaseBar.textContent = phaseLabels[data.phase];
            mini.report(phaseBar.textContent);
        }
    }

    function onAptDone(data) {
        socket.off('apt_output', onAptOutput);
        socket.off('apt_done', onAptDone);
        _stopAptProgressBar();
        phaseBar.textContent = '';
        if (data.success) {
            statusBar.textContent = window.translations?.system_update_complete || 'System update complete!';
            statusBar.classList.add('system-update-success');
            mini.succeed(statusBar.textContent);
        } else {
            statusBar.textContent = (window.translations?.system_update_failed || 'Update failed') + ': ' + (data.error || '');
            statusBar.classList.add('system-update-error');
            mini.fail(statusBar.textContent);
            logArea.classList.remove('update-log-hidden');
            logArea.classList.add('update-log-visible');
            detailsToggle.textContent = window.translations?.hide_details || 'Hide details';
        }
        closeBtn.style.display = '';
        btn.disabled = false;
        btn.textContent = window.translations?.update_packages || 'Update';
        _unlockAfterUpdate();
    }

    socket.on('apt_output', onAptOutput);
    socket.on('apt_done', onAptDone);

    // Trigger the update
    fetch(url, { method: 'POST' })
        .then(r => r.json())
        .then(data => {
            if (!data.success) {
                _stopAptProgressBar();
                logArea.textContent = data.message || 'Failed to start update';
                logArea.classList.remove('update-log-hidden');
                logArea.classList.add('update-log-visible');
                detailsToggle.textContent = window.translations?.hide_details || 'Hide details';
                statusBar.textContent = data.message || 'Failed';
                statusBar.classList.add('system-update-error');
                mini.fail(statusBar.textContent);
                closeBtn.style.display = '';
                btn.disabled = false;
                btn.textContent = window.translations?.update_packages || 'Update';
                _unlockAfterUpdate();
                socket.off('apt_output', onAptOutput);
                socket.off('apt_done', onAptDone);
            }
        })
        .catch(err => {
            _stopAptProgressBar();
            logArea.textContent = 'Request failed: ' + err;
            logArea.classList.remove('update-log-hidden');
            logArea.classList.add('update-log-visible');
            detailsToggle.textContent = window.translations?.hide_details || 'Hide details';
            statusBar.textContent = 'Request failed';
            statusBar.classList.add('system-update-error');
            mini.fail(statusBar.textContent);
            closeBtn.style.display = '';
            btn.disabled = false;
            btn.textContent = window.translations?.update_packages || 'Update';
            _unlockAfterUpdate();
            socket.off('apt_output', onAptOutput);
            socket.off('apt_done', onAptDone);
        });
}

// ── Update Available Indicator ───────────────────────────────────────
function _showUpdateNavIndicator(hasUpdate, latestTag) {
    const pill = document.querySelector('.section-nav-pill[data-target="section-updates"]');
    if (!pill) return;

    // Remove existing indicator
    const existing = pill.querySelector('.nav-update-dot');
    if (existing) existing.remove();
    pill.removeAttribute('title');

    if (!hasUpdate) return;

    // Add pulsing dot
    const dot = document.createElement('span');
    dot.className = 'nav-update-dot';
    pill.appendChild(dot);

    // Tooltip
    const tooltip = (window.translations?.update_available_hint || 'Update {version} available').replace('{version}', latestTag);
    pill.dataset.tooltip = tooltip;
}
