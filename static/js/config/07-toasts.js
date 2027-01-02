// Live toasts, unsaved-changes tracking, saving, and the donation history.
// Part 7 of the settings page. Load order matters: these run as classic
// scripts sharing one global scope.

// ── Live toast helpers ────────────────────────────────────────────────────────

// Resolve the configured section color for the current theme
function _getLiveToastColor(keyBase) {
    const isDark = document.body.classList.contains('dark-mode');
    const cfg = window.currentConfig || {};
    return cfg[isDark ? keyBase + '_dark' : keyBase + '_light'] || '#F7931A';
}

// _getLiveToastContainer and _buildLiveToast are provided by toast.js

function showDonationToast(donation) {
    const sats     = _fmtNum(donation.amount_sats || 0);
    const satLabel = donation.amount_sats === 1 ? 'sat' : 'sats';

    const amountEl = document.createElement('strong');
    amountEl.textContent = `${sats} ${satLabel}`;
    const lines = [amountEl];

    if (donation.message) {
        const msgEl = document.createElement('span');
        msgEl.style.cssText = 'opacity:0.7;font-size:12px;';
        msgEl.textContent = `"${donation.message}"`;
        lines.push(msgEl);
    }

    const title = window.translations?.donation_toast_title || 'Lightning Donation';
    _buildLiveToast(title, lines, _getLiveToastColor('color_donation'), 8000);
}

// title    — short section label shown in the configured color (e.g. "Wallet", "Bitaxe")
// message  — detail text (user data — rendered as text, never as markup)
// colorKey — config key base (e.g. 'color_wallets', 'color_bitaxe_stats')
function showLiveToast(title, message, colorKey) {
    _buildLiveToast(title, [message], _getLiveToastColor(colorKey));
}

// ── Unsaved-changes tracking ─────────────────────────────────────────────────
let _savedSnapshot = '';

// Controls that drive a preview rather than a setting - the fee slider in the
// block-height panel is the only one so far. They carry no config key, so they
// never reach the snapshot; this marks them so their events do not run the
// check either. Moving one cannot change what would be saved, and a check it
// triggers can only report a difference it had nothing to do with.
function _isPreviewOnly(el) {
    return !!(el && el.closest && el.closest('[data-preview-only]'));
}

function _checkDirty() {
    const sshDirty = typeof window._sshIsDirty === 'function' && window._sshIsDirty();
    const nameDirty = typeof window._usernameIsDirty === 'function' && window._usernameIsDirty();
    const dirty = JSON.stringify(_collectFormValues()) !== _savedSnapshot || sshDirty || nameDirty;
    document.querySelectorAll('#desktop-save-button, #mobile-save-button').forEach(btn => {
        btn.classList.toggle('unsaved-changes', dirty);
    });
}

function _markClean() {
    _savedSnapshot = JSON.stringify(_collectFormValues());
    _checkDirty();
}

function _initDirtyTracking() {
    _savedSnapshot = JSON.stringify(_collectFormValues());
    const form = document.getElementById('config-form') || document.getElementById('config-container');
    const onActivity = (e) => { if (!_isPreviewOnly(e.target)) _checkDirty(); };
    if (form) {
        form.addEventListener('input', onActivity);
        form.addEventListener('change', onActivity);
    }
    // Also listen for custom toggle clicks (boolean switches fire click, not change)
    document.addEventListener('click', (e) => {
        if (_isPreviewOnly(e.target)) return;
        if (e.target.closest('.boolean-switch, .toggle-switch, [data-config-key]')) {
            setTimeout(_checkDirty, 50);
        }
    });
}

/** The value of a form field, or undefined for an empty number. */
function _fieldValue(element) {
    if (element.getValue) return element.getValue();
    if (element.type === 'checkbox') return element.checked;
    return element.type === 'number' ? _numFieldValue(element) : element.value;
}

/** Values of all settings on the page. Empty number fields are left out. */
function _collectFormValues() {
    const values = {};
    document.querySelectorAll('[data-config-key]').forEach(element => {
        const value = _fieldValue(element);
        if (value !== undefined) values[element.dataset.configKey] = value;
    });
    return values;
}

/** Whether these values may be sent. Shows the reason if not. */
async function _maySave(values) {
    // Tor routing and .onion hosts travel together.
    const transportError = mempoolTransportError(values);
    if (transportError) {
        showNotification(transportError, 'error');
        return false;
    }
    // Warn before addresses go to a new host that is not marked as private.
    const savedHost = (currentConfig.mempool_host || '').trim().toLowerCase();
    const newHost = (values.mempool_host || '').trim().toLowerCase();
    return !newHost || newHost === savedHost || values.mempool_is_private || _showPrivacyWarning();
}

/** Post settings. Returns the server's answer, or null after showing an error. */
async function postConfig(values) {
    const t = window.translations || {};
    const fail = message => { showNotification(message, 'error'); return null; };
    const failed = t.failed_to_save_configuration || 'Failed to save configuration';
    try {
        const response = await fetch('/api/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(values)
        });
        if (response.status === 401) {
            setTimeout(() => { window.location.href = '/login'; }, 2000);
            return fail(t.session_expired || 'Session expired. Redirecting to login...');
        }
        const result = await response.json();
        if (response.status === 429) {
            const message = t.rate_limit_exceeded || 'Rate limit exceeded. Please wait {seconds} seconds before trying again.';
            return fail(message.replace('{seconds}', result.retry_after || 60));
        }
        return result.success ? result : fail(result.message || failed);
    } catch (error) {
        console.error('Error saving configuration:', error);
        return fail(failed);
    }
}

// The public settings were written but the encrypted ones could not be. A modal
// rather than a toast: it names what was left unchanged and has to be
// acknowledged.
function _showPartialSave(skipped) {
    const t = window.translations || {};
    window.showAlertModal({
        title: t.configuration_saved_partial_title || 'Partially saved',
        message: (t.configuration_saved_partial
                  || 'General settings were saved. Encrypted storage is currently unavailable, so these were left unchanged:')
            + '\n\n• ' + skipped.join('\n• ')
            + '\n\n' + (t.tang_retry_hint
                        || 'Their existing values on the device are untouched. Restore the Tang server and save again to apply your changes.'),
    });
}

/**
 * Save the whole form, plus `extra` values that it does not hold.
 *
 * Shows every error itself. Returns whether all of it was stored.
 */
async function saveConfiguration(extra = {}) {
    const values = { ..._collectFormValues(), ...extra };
    if (pendingLanguageChange) values.language = pendingLanguageChange;
    if (!await _maySave(values)) return false;

    const result = await postConfig(values);
    if (!result) return false;

    currentConfig = { ...currentConfig, ...values };
    window.currentConfig = currentConfig;
    pendingLanguageChange = null;

    // Before _markClean(), or the SSH keys and a changed username would still
    // count as unsaved. Both hooks show their own errors.
    for (const hook of [window._sshSaveHook, window._usernameSaveHook]) {
        try { await hook?.(); } catch (error) { console.error('Error saving:', error); }
    }
    // A save of the Nostr settings starts a fetch: reload the posts after it.
    window._nostrSaveHook?.();
    _markClean();

    if (result.partial && result.skipped_sensitive?.length) {
        _showPartialSave(result.skipped_sensitive);
        return false;
    }
    return true;
}

// ── Donation history ─────────────────────────────────────────────────────────

function _donationRowHtml(donation) {
    const mono = 'padding:5px 8px; text-align:right; font-family:var(--font-mono);';
    return `<tr style="border-bottom:1px solid var(--border-color);">
        <td style="padding:5px 8px; white-space:nowrap;">${_formatDonationTime(donation.timestamp)}</td>
        <td style="${mono} color:var(--text-secondary);">${_fmtNum(donation.block_height)}</td>
        <td style="${mono} font-weight:bold; color:var(--accent);">${_fmtNum(donation.amount_sats || 0)}</td>
        <td style="padding:5px 8px;">${donation.message ? escapeHtml(donation.message) : '<em style="color: var(--text-muted);">—</em>'}</td>
    </tr>`;
}

function createDonationHistoryInterface() {
    const container = document.createElement('div');
    container.className = 'donation-history-container';
    container.style.cssText = 'margin-top: 12px;';

    const t = window.translations || {};
    const title = document.createElement('h2');
    title.textContent = t.recent_donations || 'Recent Donations';
    title.style.cssText = 'margin: 0 0 10px 0; font-size: 15px;';
    container.appendChild(title);

    const tableWrapper = document.createElement('div');
    tableWrapper.style.cssText = 'overflow-x: auto; overflow-y: auto; max-height: 210px; border: 1px solid var(--border-color); border-radius: 6px;';

    const table = document.createElement('table');
    table.style.cssText = 'width: 100%; border-collapse: collapse; font-size: 13px;';
    table.innerHTML = `
        <thead>
            <tr style="border-bottom: 1px solid var(--border-color);">
                <th style="text-align:left; padding: 6px 8px; position: sticky; top: 0; background: var(--bg-card); z-index: 1; color: var(--text-secondary);">${t.donation_col_time || 'Time'}</th>
                <th style="text-align:right; padding: 6px 8px; position: sticky; top: 0; background: var(--bg-card); z-index: 1; color: var(--text-secondary); white-space:nowrap;">${t.donation_col_block || 'Block'}</th>
                <th style="text-align:right; padding: 6px 8px; position: sticky; top: 0; background: var(--bg-card); z-index: 1; color: var(--text-secondary);">Sats</th>
                <th style="text-align:left; padding: 6px 8px; position: sticky; top: 0; background: var(--bg-card); z-index: 1; color: var(--text-secondary);">${t.donation_col_message || 'Message'}</th>
            </tr>
        </thead>
        <tbody id="donation-history-tbody"><tr><td colspan="4" style="padding:8px; color: var(--text-muted);">${t.loading || 'Loading…'}</td></tr></tbody>
    `;
    tableWrapper.appendChild(table);
    container.appendChild(tableWrapper);

    // Fixed total row (outside the scrollable wrapper)
    const totalRow = document.createElement('div');
    totalRow.id = 'donation-total-row';
    totalRow.style.cssText = 'display:flex; justify-content:space-between; align-items:center; padding: 6px 10px; border: 1px solid var(--border-color); border-top: none; border-radius: 0 0 6px 6px; font-size:13px; background: var(--bg-card);';
    totalRow.innerHTML = `<span style="color:var(--text-secondary);">${t.donation_total || 'Total received'}</span><span id="donation-total-sats" style="font-weight:bold; color:var(--accent); font-family:var(--font-mono);">—</span>`;
    container.appendChild(totalRow);

    // Load donations from API
    fetch('/api/donations')
        .then(r => r.json())
        .then(data => {
            const tbody = table.querySelector('#donation-history-tbody');
            const donations = data.donations || [];
            if (donations.length === 0) {
                tbody.innerHTML = `<tr><td colspan="4" style="padding:8px; color: var(--text-muted);">${t.no_donations_yet || 'No donations yet.'}</td></tr>`;
                return;
            }
            tbody.innerHTML = donations.map(_donationRowHtml).join('');
            const total = donations.reduce((sum, d) => sum + (d.amount_sats || 0), 0);
            const totalEl = container.querySelector('#donation-total-sats');
            if (totalEl) {
                totalEl.dataset.total = total;
                totalEl.textContent = _fmtNum(total) + ' sats';
            }
        })
        .catch(() => {
            const tbody = table.querySelector('#donation-history-tbody');
            tbody.innerHTML = `<tr><td colspan="4" style="padding:8px; color: var(--text-muted);">${t.could_not_load_donations || 'Could not load donations.'}</td></tr>`;
        });

    container.getValue = () => null;
    return container;
}
