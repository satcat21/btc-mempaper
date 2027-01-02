const RECONNECT_DELAY_MS = 2000;
const IMAGE_MAX_AGE_MS = 600000;

const socket = openSocket();
let reconnecting = false;
let lastImageUpdate = null;

function requestLatestImage() {
    socket.emit('request_latest_image');
}

function attemptReconnect() {
    if (reconnecting) return;
    reconnecting = true;
    setTimeout(() => {
        socket.connect();
        reconnecting = false;
    }, RECONNECT_DELAY_MS);
}

function reloadAfterRestart(tag) {
    if (tag) sessionStorage.setItem('mempaper_updated_to', tag);
    location.reload();
}

/** A toast about the figures on the dashboard, for the signed-in owner only. */
function showDashboardToast(feature, icon, message) {
    if (window.isAuthenticated && window.featureFlags?.[feature]) {
        _buildLiveToast(icon, [message], '#F7931A', 6000);
    }
}

function _formatDiff(value) {
    if (!value) return '-';
    for (const [size, unit] of [[1e12, 'T'], [1e9, 'G'], [1e6, 'M'], [1e3, 'k']]) {
        if (value >= size) return `${_fmtFixed(value / size, 2)}${unit}`;
    }
    return `${Math.round(value)}`;
}

socket.on('connect', () => {
    reconnecting = false;
    // The page may come from the browser cache, and blocks may have been mined
    // while the connection was down. The server answers from memory.
    requestLatestImage();
    socket.emit('subscribe_block_notifications', { page: 'dashboard' });
    checkForRestart(reloadAfterRestart);
});

socket.on('disconnect', attemptReconnect);

socket.on('connect_error', (error) => {
    console.error('🚫 Socket.IO connection error:', error);
    attemptReconnect();
});

socket.on('error', (error) => {
    console.error('⚠️ Socket.IO transport error:', error);
    attemptReconnect();
});

socket.on('new_image', ({ image }) => {
    if (!image?.startsWith('data:image/png;base64,') || image.length < 100) {
        console.error('❌ Invalid image data received');
        return;
    }
    // Loaded in full first, so the shown image is never blank.
    const loaded = new Image();
    loaded.onload = () => {
        document.getElementById('dashboard').src = image;
        lastImageUpdate = Date.now();
    };
    loaded.onerror = () => console.error('❌ Failed to load new image');
    loaded.src = image;
});

socket.on('donation_received', ({ amount_sats: amount, message }) => {
    const sats = amount ? _fmtNum(amount) : '?';
    const quote = message ? ` — "${message}"` : '';
    showDashboardToast('donations', '⚡', `Donation: ${sats} ${amount === 1 ? 'sat' : 'sats'}${quote}`);
    requestLatestImage();
});

socket.on('wallet_balance_updated', (data) => {
    if (!window.isAuthenticated || !window.featureFlags?.wallet) return;
    forEachBalanceChange(data, (label, before, after) => showDashboardToast(
        'wallet', '💰', `Wallet '${label}' balance: ${_fmtFixed(before, 8)} → ${_fmtFixed(after, 8)} BTC`));
    requestLatestImage();
});

socket.on('bitaxe_stats_updated', (data) => {
    for (const [ip, miner] of Object.entries(data?.miners || {})) {
        const label = miner.label || ip;
        if (miner.best_diff > 0 && miner.best_diff !== miner.prev_best_diff) {
            showDashboardToast('bitaxe', '⛏️', `New best diff for ${label}: ${_formatDiff(miner.best_diff)}`);
        }
        if (miner.online !== miner.prev_online) {
            showDashboardToast('bitaxe', miner.online ? '🟢' : '🔴',
                `${label} ${miner.online ? 'is back online' : 'went offline'}`);
        }
    }
});

socket.on('found_blocks_updated', (data) => {
    for (const blocks of Object.values(data?.blocks || {})) {
        if (blocks.count > blocks.prev_count) {
            showDashboardToast('bitaxe', '🏆', foundBlocksText(blocks));
        }
    }
});

socket.on('auto_update_started', () => {
    if (window.isAuthenticated) announceAutoUpdate();
});

// The page reloads once the server is back with a later start time.
socket.on('service_restarting', async ({ tag }) => {
    if (!window.isAuthenticated) return;
    const health = await fetchHealth();
    window._restartPending = { oldStarted: health?.started || null, tag };
});

socket.on('new_block_notification', (block) => {
    if (!block.page || block.page === 'dashboard') announceBlock(block);
});

socket.on('config_reloaded', () => setTimeout(requestLatestImage, 500));

socket.on('background_error', (data) => {
    console.warn('⚠️ Background processing error', data);
    showNotification(`Background processing failed: ${data.message}`, 'error');
});

setInterval(() => {
    const isStale = lastImageUpdate && Date.now() - lastImageUpdate > IMAGE_MAX_AGE_MS;
    if (socket.connected && isStale) requestLatestImage();
}, 10000);

document.addEventListener('visibilitychange', () => {
    if (!document.hidden && window._restartPending) checkForRestart(reloadAfterRestart);
});

// An open connection keeps the page out of the back/forward cache.
window.addEventListener('pagehide', () => socket.disconnect());
window.addEventListener('pageshow', (event) => {
    if (event.persisted && socket.disconnected) socket.connect();
});

announceUpdateAfterReload();
