// What the dashboard and the settings page share: the Socket.IO connection,
// noticing that the server restarted, and showing a mined block in every tab.

// Pinned to polling. The default client probes a WebSocket upgrade, which does
// not survive this server - a single cooperatively scheduled gevent worker -
// and takes the polling transport down with it.
function openSocket() {
    return io({
        transports: ['polling'],
        upgrade: false,
        rememberUpgrade: false,
        autoConnect: true,
        forceNew: false,
        timeout: 20000,
        reconnection: true,
        reconnectionAttempts: Infinity,
        reconnectionDelay: 1000,
        reconnectionDelayMax: 3000,
        withCredentials: false,
        pollingTimeout: 30000
    });
}

// ── Restarts ─────────────────────────────────────────────────────────────────

/** The answer of /api/health, or null while the server does not answer. */
async function fetchHealth() {
    try {
        const resp = await fetch('/api/health', { cache: 'no-store' });
        return resp.ok ? await resp.json() : null;
    } catch {
        return null;
    }
}

// The process this page was loaded from: a later start time means a restart,
// another boot_id a reboot. Restarts from a shell announce themselves no other way.
fetchHealth().then(health => {
    if (!health) return;
    window._pageLoadStarted = health.started;
    window._pageLoadBootId = health.boot_id;
});

/** Call onRestart(tag, isReboot) if the server restarted since the page loaded. */
async function checkForRestart(onRestart) {
    const oldStarted = window._restartPending?.oldStarted || window._pageLoadStarted;
    if (!oldStarted) return;
    const health = await fetchHealth();
    if (!health || health.started <= oldStarted) return;
    const tag = window._restartPending?.tag;
    const isReboot = Boolean(window._pageLoadBootId && health.boot_id
                             && health.boot_id !== window._pageLoadBootId);
    window._restartPending = null;
    onRestart(tag, isReboot);
}

function showSuccessToast(icon, title, body) {
    _buildLiveToast([_toastIcon(icon, 'success'), ` ${title}`], body, '#28a745', 8000);
}

/** After the reload that follows a software update, name the new version. */
function announceUpdateAfterReload() {
    const tag = sessionStorage.getItem('mempaper_updated_to');
    if (!tag) return;
    sessionStorage.removeItem('mempaper_updated_to');
    setTimeout(() => {
        const t = window.translations || {};
        const version = document.createElement('strong');
        version.textContent = tag;
        const body = document.createDocumentFragment();
        body.append(`${t.update_success_body || 'mempaper updated to'} `, version);
        showSuccessToast('update', t.update_success_title || 'Update successful', body);
    }, 800);
}

function announceAutoUpdate() {
    const t = window.translations || {};
    _buildLiveToast(
        [_toastIcon('update', 'accent'), ` ${t.auto_update_started || 'Auto-update started'}`],
        [t.auto_update_started_body || 'Checking for system and software updates...'],
        '#F7931A',
        10000
    );
}

// ── Mined blocks ─────────────────────────────────────────────────────────────

const _BLOCK_STATE_KEY = 'mempaper_notification_state';
const _SHARED_BLOCK_KEY = 'mempaper_block_notification';

function _lastBlockNotification() {
    try {
        return JSON.parse(localStorage.getItem(_BLOCK_STATE_KEY)) || {};
    } catch {
        return {};
    }
}

/** Show a mined block here and in the other tabs. Returns whether its height is new. */
function announceBlock(block) {
    const last = _lastBlockNotification();
    const now = Date.now();
    const isNew = last.lastBlockHeight !== block.block_height;
    // An enriched repeat adds data to the toast that is already up.
    if (!isNew && !block.enriched && now - last.lastNotification < 10000) return false;

    showBlockToast(block);
    try {
        if (isNew || !block.enriched) {
            localStorage.setItem(_BLOCK_STATE_KEY, JSON.stringify(
                { lastNotification: now, lastBlockHeight: block.block_height }));
        }
        // Writing the key is the message; the other tabs get a storage event.
        localStorage.setItem(_SHARED_BLOCK_KEY, JSON.stringify({ timestamp: now, data: block }));
        setTimeout(() => localStorage.removeItem(_SHARED_BLOCK_KEY), 1000);
    } catch (e) {
        console.warn('Could not share the block with other tabs:', e);
    }
    return isNew;
}

window.addEventListener('storage', (e) => {
    if (e.key !== _SHARED_BLOCK_KEY || !e.newValue) return;
    try {
        const { timestamp, data } = JSON.parse(e.newValue);
        if (timestamp > Date.now() - 5000) showBlockToast(data);
    } catch (error) {
        console.warn('Error parsing cross-page notification:', error);
    }
});

// ── Wallet and block changes ─────────────────────────────────────────────────

/**
 * Report each balance that differs from the one before it. New entries, and the
 * first balances after a start or a saved configuration, are not changes.
 */
function forEachBalanceChange(data, report) {
    if (data.startup_refresh || data.after_config_save) return;
    const before = new Map([...(data.prev_addresses || []), ...(data.prev_xpubs || [])]
        .map(entry => [entry.address || entry.xpub, entry.balance_btc || 0]));
    for (const entry of [...(data.addresses || []), ...(data.xpubs || [])]) {
        const previous = before.get(entry.address || entry.xpub);
        const balance = entry.balance_btc || 0;
        if (previous === undefined || previous < 0 || previous === balance) continue;
        report(entry.comment || entry.xpub_short || 'Wallet', previous, balance);
    }
}

function foundBlocksText({ label, count, prev_count: previous }) {
    const found = count - previous;
    return `${label}: ${found} new block${found > 1 ? 's' : ''} found! (total: ${count})`;
}
