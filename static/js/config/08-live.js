// The Socket.IO connection, live balances and the navigation buttons.
// Part 8 of the settings page. Load order matters: these run as classic
// scripts sharing one global scope.

async function loadCachedWalletBalances(tbody) {
    try {
        const configured = (window.currentConfig || currentConfig)?.wallet_balance_addresses_with_comments;
        if (configured) {
            // These come with the balances of the last scan.
            const entries = configured.filter(entry => entry.address);
            if (entries.length) await updateWalletTableWithEntries(tbody, entries);
            return;
        }
        const entries = [...tbody.querySelectorAll('tr')].map(row => {
            const address = row.querySelector('.wallet-address-input')?.value.trim() || '';
            const comment = row.querySelector('.wallet-comment-input')?.value.trim() || '';
            return { address, comment, type: detectAddressType(address) };
        }).filter(entry => entry.address);
        if (entries.length) await fetchAndUpdateBalances(tbody, entries);
    } catch (error) {
        console.error('Error loading cached wallet balances:', error);
    }
}

async function updateWalletTableWithEntries(tbody, walletEntries) {
    let currentRows = tbody.querySelectorAll('tr');

    while (currentRows.length < walletEntries.length) {
                addWalletTableRow(tbody, { address: '', comment: '', balance: 0 });
        currentRows = tbody.querySelectorAll('tr');
    }

    walletEntries.forEach((entry, index) => {
        if (index < currentRows.length) {
            const row = currentRows[index];

            // Update the form inputs with the entry data
            const addressInput = row.querySelector('.wallet-address-input');
            const commentInput = row.querySelector('.wallet-comment-input');
            if (addressInput && !addressInput.value) {
                addressInput.value = entry.address;
                if (addressInput._refreshAddressMask) addressInput._refreshAddressMask();
            }
            if (commentInput && !commentInput.value) {
                commentInput.value = entry.comment || '';
                            }

            const balanceDisplay = row.querySelector('.wallet-balance-display');
            if (balanceDisplay) {
                const balance = entry.cached_balance || 0.0;
                _setWalletBalanceText(balanceDisplay, `${balance.toFixed(8)}`);
                balanceDisplay.style.color = 'var(--accent)';
                if (balance > 0) {
                    balanceDisplay.style.opacity = '0.8';
                    balanceDisplay.title = 'Cached balance data from configuration';
                }
            }
        }
    });
}

async function fetchAndUpdateBalances(tbody, walletEntries) {
    const response = await fetch('/api/wallet_balance_cached', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        credentials: 'same-origin', // Include cookies for authentication
        body: JSON.stringify({ addresses: walletEntries })
    });

    if (response.ok) {
        const balanceData = await response.json();

        if (balanceData.balances) {
            walletEntries.forEach((entry, index) => {
                if (index < balanceData.balances.length) {
                    entry.cached_balance = balanceData.balances[index];
                }
            });
        }

        await updateWalletTableWithEntries(tbody, walletEntries);
    } else {
        // Still update table with entries (without balances)
        await updateWalletTableWithEntries(tbody, walletEntries);
    }
}

// ── Live updates ─────────────────────────────────────────────────────────────

// The page's one connection: Engine.IO expects a single request in flight per
// transport, and a second socket would double the polling traffic a one-worker
// server has to answer.
const configSocket = openSocket();
window.configSocket = configSocket;
let reconnectingConfig = false;
let previewedBlock = null;

/** The warning above the settings while the Tang server is away. */
function _showTangWarning(show) {
    const box = document.getElementById('tang-warning');
    if (box) box.hidden = !show;
}

async function _loadTangWarning() {
    try {
        const resp = await fetch('/api/tang/status', { cache: 'no-store' });
        if (resp.ok) _showTangWarning((await resp.json()).reachable === false);
    } catch {
        // Offline or restarting; the next connect asks again.
    }
}

/** Merge new data into what a preview card shows and redraw it. */
function _updatePreview(name, refresh, data) {
    window._previewData[name] = { ...window._previewData[name], ...data };
    window[refresh]?.(window._previewData[name]);
}

function _onConfigConnect() {
    reconnectingConfig = false;
    _loadTangWarning();
    subscribeToBlockNotifications();
    // After a short drop the cards are stale, and the next event that would
    // refresh them may be far off.
    if (window._previewData) _fetchPreviewData(1);
    checkForRestart(_reloadAfterRestart);
}

function _previewWallet(data) {
    if (window._suppressWalletUpdates) return;
    updateWalletBalancesFromWebSocket(data);
    if (typeof data?.total_btc !== 'number') return;
    const price = window._previewData.price?.price;
    _updatePreview('wallet', '_refreshWalletPreview', {
        total_btc: data.total_btc,
        ...(price && { fiat_value: data.total_btc * price }),
    });
}

function _previewPrice(data) {
    if (!data) return;
    const total = window._previewData.wallet?.total_btc;
    if (typeof total === 'number' && data.price) {
        _updatePreview('wallet', '_refreshWalletPreview', { fiat_value: total * data.price });
    }
    _updatePreview('price', '_refreshPricePreview', data);
}

function _previewCountdown(data) {
    if (data?.countdown) {
        _updatePreview('countdown', '_refreshCountdownPreview', data.countdown);
        // The block height sample follows the tip as well.
        if (data.countdown.block_height) {
            window._previewData.blockHeight = data.countdown.block_height;
            window._refreshBlockHeightPreview?.();
        }
    }
    if (data?.halving) _updatePreview('halving', '_refreshHalvingPreview', data.halving);
}

function _previewNetwork(data) {
    if (!data) return;
    _updatePreview('network', '_refreshNetworkPreview', data);
    const { remaining_blocks, change_percent } = data;
    if ((remaining_blocks ?? change_percent ?? null) !== null) {
        _updatePreview('difficulty', '_refreshDifficultyPreview', { remaining_blocks, change_percent });
    }
}

function _previewMiners(data) {
    if (!data?.miners) return;
    const miners = Object.values(data.miners);
    const last = window._previewData.bitaxe;
    _updatePreview('bitaxe', '_refreshBitaxePreview', {
        hashrate_ths: data.hashrate_ths ?? last?.hashrate_ths ?? 0,
        miners_online: miners.filter(m => m.online).length,
        miners_total: miners.length,
        best_difficulty: Math.max(0, ...miners.map(m => m.best_diff || 0)),
        valid_blocks: data.valid_blocks ?? last?.valid_blocks ?? 0,
    });
}

function _previewDonation(donation) {
    if (!donation) return;
    window._previewData.donation = { ...donation, header_text: donation.header_text || _donationHeader(donation) };
    window._refreshDonationPreview?.(window._previewData.donation);
}

function _donationHeader({ amount_sats: sats = 0, timestamp }) {
    const t = window.translations || {};
    const label = (window.currentConfig || {}).donation_display_mode === 'highest'
        ? (t.donation_mode_highest || 'Largest donation')
        : (t.donation_mode_latest || 'Latest donation');
    const when = timestamp ? ` (${new Date(timestamp).toLocaleString()})` : '';
    return `${label}: ${_fmtNum(sats)} ${sats === 1 ? 'Sat' : 'Sats'}${when}`;
}

function _onNewBlock(block) {
    const hash = block.block_hash_full || block.block_hash;
    if (hash) {
        window._previewData = window._previewData || {};
        window._previewData.latestBlockHash = hash;
        window._refreshDateHashPreview?.(hash);
        window._refreshHolidayHashPreview?.(hash);
    }
    // The block height preview is a picture of the tip: its height, its fee and
    // the median that fee is judged against all move with a new block. The
    // enriched repeat of a block adds nothing the scale is made of.
    if (block.block_height !== previewedBlock) {
        previewedBlock = block.block_height;
        _refreshBlockHeightScale(block.block_height);
    }
    announceBlock(block);
}

function attemptConfigReconnect() {
    // A device that was shut down is not coming back on its own.
    if (window._shuttingDown || reconnectingConfig) return;
    reconnectingConfig = true;
    setTimeout(() => {
        configSocket.connect();
        reconnectingConfig = false;
    }, 2000);
}

bindTableUpdates(configSocket);
configSocket.on('connect', _onConfigConnect);
configSocket.on('disconnect', attemptConfigReconnect);
configSocket.on('connect_error', (error) => {
    console.error('🚫 Config Socket.IO connection error:', error);
    attemptConfigReconnect();
});
configSocket.on('error', (error) => {
    console.error('⚠️ Config Socket.IO transport error:', error);
    attemptConfigReconnect();
});
configSocket.on('tang_status', (data) => _showTangWarning(data?.reachable === false));
configSocket.on('wallet_balance_updated', _previewWallet);
configSocket.on('price_stats_updated', _previewPrice);
configSocket.on('date_changed', () => window._refreshHolidayPreview?.());
configSocket.on('countdown_updated', _previewCountdown);
configSocket.on('network_stats_updated', _previewNetwork);
configSocket.on('bitaxe_stats_updated', _previewMiners);
configSocket.on('donation_received', _previewDonation);
configSocket.on('new_block_notification', _onNewBlock);
configSocket.on('block_notification_error', (data) => {
    console.error('❌ [CONFIG] Block notification error:', data.error);
});

function updateWalletBalancesFromWebSocket(balanceData) {
    if (!balanceData) return;
    document.querySelectorAll('.wallet-table tbody tr').forEach(row => {
        const address = row.querySelector('.wallet-address-input')?.value.trim();
        const display = row.querySelector('.wallet-balance-display');
        const balance = address && display ? _balanceOf(address, balanceData) : null;
        if (balance !== null) _flashWalletBalance(display, balance);
    });
}

/** The balance of an address or extended key, or null if the data has none. */
function _balanceOf(address, { xpubs, addresses }) {
    const entry = detectAddressType(address) === 'address'
        ? addresses?.find(e => e.address === address)
        : xpubs?.find(e => e.xpub === address);
    return entry ? entry.balance_btc || 0 : null;
}

function _flashWalletBalance(display, balance) {
    _setWalletBalanceText(display, balance.toFixed(8));
    display.style.color = 'var(--accent)';
    display.style.opacity = '1';
    display.title = 'Real-time balance data';
    display.style.transition = 'background-color 0.5s ease';
    display.style.backgroundColor = 'rgba(40, 167, 69, 0.2)';
    setTimeout(() => { display.style.backgroundColor = ''; }, 2000);
}

/** Call handler on a click on the desktop or the mobile version of a button. */
function _onNavClick(name, handler) {
    for (const size of ['desktop', 'mobile']) {
        document.getElementById(`${size}-${name}-button`)?.addEventListener('click', handler);
    }
}

async function _saveFromNav() {
    const buttons = document.querySelectorAll('#desktop-save-button, #mobile-save-button');
    buttons.forEach(btn => {
        btn.classList.remove('unsaved-changes');
        btn.classList.add('saving');
        btn.disabled = true;
    });
    if (await saveConfiguration()) {
        showNotification(window.translations?.configuration_saved || 'Configuration saved successfully!', 'success');
    }
    buttons.forEach(btn => {
        btn.classList.remove('saving');
        btn.disabled = false;
    });
    _checkDirty();
}

async function _logoutFromNav() {
    const t = window.translations || {};
    const confirmed = await showConfirmModal({
        title: t.logout || 'Logout',
        message: t.are_you_sure_logout || t.confirm_logout || 'Are you sure you want to logout?',
        confirmText: t.logout || 'Logout',
        cancelText: t.cancel || 'Cancel',
        danger: true,
        icon: '/static/icons/logout.svg'
    });
    // One navigation, not a fetch followed by one: clearing the session and
    // redirecting have to arrive in the same response, or a mobile browser can
    // start the navigation before it applies the Set-Cookie that clears it. The
    // destination is chosen server-side from public_dashboard.
    if (confirmed) window.location.href = '/api/logout-redirect';
}

function subscribeToBlockNotifications() {
    configSocket.emit('subscribe_block_notifications', { page: 'config' });
}

/** After the reload that follows a restart or reboot, say that it worked. */
function _announceRestartAfterReload() {
    const action = sessionStorage.getItem('mempaper_action_done');
    if (!action) return;
    sessionStorage.removeItem('mempaper_action_done');
    setTimeout(() => {
        const t = window.translations || {};
        if (action === 'reboot') {
            showSuccessToast('reboot', t.reboot_success_title || 'Device rebooted',
                [t.reboot_success_body || 'The device rebooted successfully.']);
        } else {
            showSuccessToast('restart', t.restart_success_title || 'Service restarted',
                [t.restart_success_body || 'The mempaper service restarted successfully.']);
        }
    }, 800);
}

document.addEventListener('DOMContentLoaded', () => {
    announceUpdateAfterReload();
    _announceRestartAfterReload();

    _onNavClick('back', () => { window.location.href = '/'; });
    _onNavClick('save', _saveFromNav);
    _onNavClick('logout', _logoutFromNav);
    _setupValidationClickInterceptor();
});

document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !window._shuttingDown) checkForRestart(_reloadAfterRestart);
});

// An open connection keeps the page out of the back/forward cache.
window.addEventListener('pagehide', () => configSocket.disconnect());
window.addEventListener('pageshow', async (event) => {
    // The page can come from a cache, so the session is checked every time.
    let authenticated = false;
    try {
        const resp = await fetch('/api/auth-check', { credentials: 'same-origin' });
        ({ authenticated } = await resp.json());
    } catch (e) {
        console.error('Could not check the session:', e);
    }
    if (!authenticated) window.location.replace('/login');
    else if (event.persisted && configSocket.disconnected) configSocket.connect();
});
