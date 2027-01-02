// The package rebuild: a toast while it runs, and its log in a modal.
// Loaded after 08-live.js, whose socket it listens on.

// A rebuild runs for hours, so it needs somewhere to be watched and somewhere
// to be ignored. The toast is the ambient signal; the log modal opens from it,
// and closing the modal changes nothing about the run. Lines are buffered so
// opening it late still shows what already happened.
let _wheelToast = null;
let _wheelLog = [];
let _wheelProgress = { index: 0, total: 0, current: null };

function _renderWheelProgress() {
    const modal = document.getElementById('wheel-rebuild-modal');
    if (!modal) return;
    const { index, total, current } = _wheelProgress;
    const pct = total ? Math.round((index / total) * 100) : 0;
    const fill = modal.querySelector('.wheel-progress-fill');
    const label = modal.querySelector('.wheel-progress-label');
    if (fill) fill.style.width = pct + '%';
    if (label) {
        label.textContent = `${index} / ${total} (${pct}%)`
            + (current ? ' \u2014 ' + current : '');
    }
}

function _appendWheelLog(line) {
    _wheelLog.push(line);
    if (_wheelLog.length > 200) _wheelLog = _wheelLog.slice(-200);
    const log = document.querySelector('#wheel-rebuild-modal .system-update-log');
    if (!log) return;
    // Follow the tail only while the reader has not scrolled away.
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
    const el = document.createElement('div');
    el.textContent = line;
    log.appendChild(el);
    if (atBottom) log.scrollTop = log.scrollHeight;
}

function openWheelRebuildModal() {
    const t = window.translations || {};
    document.getElementById('wheel-rebuild-modal')?.remove();

    const overlay = document.createElement('div');
    overlay.id = 'wheel-rebuild-modal';
    overlay.className = 'modal';
    overlay.style.display = 'flex';

    const box = document.createElement('div');
    box.className = 'modal-content system-update-dialog';

    const title = document.createElement('h3');
    const icon = document.createElement('img');
    icon.src = '/static/icons/update.svg';
    icon.alt = '';
    icon.className = 'modal-title-icon';
    const titleText = document.createElement('span');
    titleText.textContent = t.wheel_rebuild_title || 'Rebuilding packages';
    title.append(icon, ' ', titleText);

    // The package count is known up front, so the bar measures something
    // real rather than animating to look busy. Packages differ wildly in
    // build time, so it tracks packages completed, not elapsed time.
    const bar = document.createElement('div');
    bar.className = 'wheel-progress-bar';
    const fill = document.createElement('div');
    fill.className = 'wheel-progress-fill';
    bar.appendChild(fill);
    const label = document.createElement('div');
    label.className = 'wheel-progress-label system-update-hint';

    const log = document.createElement('div');
    log.className = 'system-update-log';
    log.setAttribute('aria-live', 'polite');
    _wheelLog.forEach(line => {
        const el = document.createElement('div');
        el.textContent = line;
        log.appendChild(el);
    });

    const note = document.createElement('div');
    note.className = 'system-update-status';
    note.textContent = t.wheel_rebuild_close_hint
        || 'You can close this and keep using the dashboard - the rebuild continues and you will be notified when it finishes.';

    const actions = document.createElement('div');
    actions.className = 'modal-actions';

    // Closing this changes nothing about the run, so a way to actually end
    // one belongs here: without it the only exit from a build measured in
    // hours is an SSH session and the name of a queue file.
    const stopBtn = document.createElement('button');
    stopBtn.type = 'button';
    stopBtn.className = 'update-details-toggle wheel-stop-btn';
    stopBtn.textContent = t.wheel_rebuild_stop || 'Stop rebuilding';
    stopBtn.addEventListener('click', () => _stopWheelRebuild(stopBtn));
    actions.appendChild(stopBtn);

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'update-install-btn';
    closeBtn.textContent = t.close || 'Close';
    closeBtn.addEventListener('click', () => overlay.remove());
    actions.appendChild(closeBtn);

    box.append(title, bar, label, log, note, actions);
    overlay.appendChild(box);
    overlay.addEventListener('click', (e) => {
        if (e.target === overlay) overlay.remove();
    });
    document.body.appendChild(overlay);
    _renderWheelProgress();
    log.scrollTop = log.scrollHeight;
}
window.openWheelRebuildModal = openWheelRebuildModal;

function _showWheelToast(total) {
    const t = window.translations || {};
    if (_wheelToast) _wheelToast.remove();

    // Three nodes, because progress rewrites only the first. One node would
    // wipe the power-off warning on the first update, which is exactly when
    // it starts to matter.
    const progressLine = document.createElement('div');
    progressLine.className = 'wheel-progress-line';
    progressLine.textContent = (t.wheel_rebuild_body || 'Update installed. {count} package(s) are being rebuilt for this device in the background - this can take hours. The dashboard stays available.')
        .replace('{count}', total);

    const warnLine = document.createElement('div');
    warnLine.style.cssText = 'margin-top:6px;font-weight:600;';
    warnLine.textContent = t.wheel_rebuild_keep_powered
        || 'Please leave the device powered on. After an interruption you have to start the rebuild again here, and the package that was being built starts over.';

    const details = document.createElement('button');
    details.type = 'button';
    details.className = 'update-details-toggle';
    details.style.cssText = 'margin-top:8px;';
    details.textContent = t.show_details || 'Show details';
    // A click anywhere on a toast dismisses it, so opening the log must not
    // reach it - the toast is the only handle on a run lasting hours.
    details.addEventListener('click', (e) => {
        e.stopPropagation();
        openWheelRebuildModal();
    });

    _wheelToast = _buildLiveToast(
        [_toastIcon('update', 'accent'), ' ' + (t.wheel_rebuild_title || 'Rebuilding packages')],
        [progressLine, warnLine, details],
        '#f7931a',
        0
    );
}

function _setWheelProgressLine(name, index, total) {
    const t = window.translations || {};
    const line = _wheelToast?.querySelector('.wheel-progress-line');
    if (!line) return;
    line.textContent = (t.wheel_rebuild_progress || 'Rebuilding {name} ({index}/{total})...')
        .replace('{name}', name)
        .replace('{index}', index)
        .replace('{total}', total);
}

// Every log line is worded here, from the structured event, so a live
// listener and a page replaying a rebuild already under way produce the
// same text - and produce it in the reader's language, rather than showing
// whatever the server happened to write to its journal.
function _renderWheelEvent(evt) {
    if (!evt) return;
    const t = window.translations || {};

    // Events from the build unit. It runs as its own process and cannot
    // reach a socket, so these arrive by polling its status file - but they
    // are worded here exactly as the live ones are, and `text` is the
    // server's own prose, kept as the fallback for a kind added later than
    // this code.
    const intro = () => {
        _wheelProgress = { index: 0, total: evt.total || 0, current: null };
        return (t.wheel_rebuild_intro
                || 'Rebuilding {count} package(s) for {target}. This can take hours; leave the device powered on.')
            .replace('{count}', evt.total).replace('{target}', evt.target || _wheelTarget || '');
    };
    const about = text => `${evt.spec}: ${text}`;
    const wording = {
        intro,
        wheel_rebuild_started: intro,
        skip: () => about(t.wheel_rebuild_skipped || 'already built for this device'),
        wheel_ok: () => about(t.wheel_rebuild_wheel_ok || 'installed a wheel for this device'),
        wheel_rejected: () => about(t.wheel_rebuild_wheel_rejected || 'the published wheel does not suit this device either'),
        source: () => about(t.wheel_rebuild_from_source || 'building from source, this can take hours'),
        built: () => about(t.wheel_rebuild_ok || 'rebuilt'),
        failed: () => about(t.wheel_rebuild_fail || 'could not be built') + (evt.detail ? ' - ' + evt.detail : ''),
        stopped: () => t.wheel_rebuild_stopped || 'Stopped. What is left is kept for next time.',
        finished: () => (t.wheel_rebuild_summary || '{done} done, {failed} failed')
            .replace('{done}', evt.done).replace('{failed}', evt.failed),
        // Compiler and pip output: nothing here to translate or reword.
        output: () => evt.line || evt.text || '',
        wheel_rebuild_output: () => evt.line,
        wheel_rebuild_progress: () => _wheelProgressText(evt, t),
    };
    const text = Object.hasOwn(wording, evt.kind) ? wording[evt.kind]() : evt.text;
    if (text) _appendWheelLog(text);
}

// `building` announces the start of a package; the completion event for the
// same package carries ok/skipped. Only the latter advances the bar.
function _wheelProgressText(evt, t) {
    if (evt.building) {
        _wheelProgress = { index: evt.index - 1, total: evt.total, current: evt.name };
        return (t.wheel_rebuild_progress || 'Rebuilding {name} ({index}/{total})...')
            .replace('{name}', evt.name).replace('{index}', evt.index).replace('{total}', evt.total);
    }
    _wheelProgress = { index: evt.index, total: evt.total, current: null };
    let outcome = t.wheel_rebuild_fail || 'could not be built';
    if (evt.skipped) outcome = t.wheel_rebuild_skipped || 'already built for this device';
    else if (evt.ok) outcome = t.wheel_rebuild_ok || 'rebuilt';
    return `${evt.name}: ${outcome}`;
}

// The build runs in a unit of its own, so there are no events to receive -
// its progress is a file, and this is what reads it. Polling also covers the
// page being opened hours into a run, which no socket could.
let _wheelPollTimer = null;
let _wheelSeen = 0;
let _wheelTarget = null;
// A rebuild just asked for takes a while to report. Until then the status
// still describes the run before it.
const WHEEL_START_GRACE_MS = 60000;
let _wheelStartDeadline = 0;
let _wheelRunWatched = false;

async function _fetchWheelStatus() {
    try {
        const r = await fetch('/api/wheels/rebuild-status');
        const d = r.ok ? await r.json() : null;
        return d?.success ? d : null;
    } catch {
        return null;   // the dashboard is mid-restart; the next tick will do
    }
}

async function _pollWheelStatus() {
    const d = await _fetchWheelStatus();
    if (!d) return;
    if (d.running) _wheelStartDeadline = 0;
    else if (Date.now() < _wheelStartDeadline) return;

    const events = d.events || [];
    if (events.length < _wheelSeen) _wheelSeen = 0;   // a new run started
    if (_wheelSeen === 0) _wheelLog = [];
    _wheelTarget = d.target || _wheelTarget;
    events.slice(_wheelSeen).forEach(_renderWheelEvent);
    _wheelSeen = events.length;

    // `completed`, not `index`: the latter names the job in flight.
    const inFlight = d.current ? 1 : 0;
    _wheelProgress = {
        index: d.completed ?? Math.max(0, (d.index || 0) - inFlight),
        total: d.total || 0,
        current: d.current,
    };
    if (d.running) {
        _wheelRunWatched = true;
        if (!_wheelToast) _showWheelToast(d.total || 0);
        if (d.current) _setWheelProgressLine(d.current, d.index, d.total);
    } else {
        _stopWatchingWheels();
    }
    _renderWheelProgress();
    _setWheelStopEnabled(!!d.running);
}

// Once nothing is running there is nothing left to watch. A run started
// later re-arms this from the socket event the app sends.
function _stopWatchingWheels() {
    _wheelToast?.remove();
    _wheelToast = null;
    clearInterval(_wheelPollTimer);
    _wheelPollTimer = null;
    if (_wheelRunWatched) _refreshRebuildNotice();
    _wheelRunWatched = false;
}

function _startWheelPolling() {
    if (_wheelPollTimer) return;
    _pollWheelStatus();
    _wheelPollTimer = setInterval(_pollWheelStatus, 5000);
}

window.watchStartedRebuild = () => {
    _wheelSeen = 0;
    _wheelLog = [];
    _wheelProgress = { index: 0, total: 0, current: null };
    _wheelRunWatched = true;
    _wheelStartDeadline = Date.now() + WHEEL_START_GRACE_MS;
    openWheelRebuildModal();
    _startWheelPolling();
};

function _setWheelStopEnabled(on) {
    const btn = document.querySelector('#wheel-rebuild-modal .wheel-stop-btn');
    if (btn) btn.disabled = !on;
}

async function _stopWheelRebuild(btn) {
    const t = window.translations || {};
    btn.disabled = true;
    try {
        _appendWheelLog(t.wheel_rebuild_stopping || 'Stopping...');
        const resp = await fetch('/api/wheels/stop', { method: 'POST' });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        _wheelStartDeadline = 0;
    } catch (e) {
        _appendWheelLog(`${t.wheel_stop_failed || 'Could not stop the rebuild'}: ${e.message}`);
        btn.disabled = false;
    }
    _pollWheelStatus();
}

_startWheelPolling();

configSocket.on('wheel_rebuild_started', (data) => {
    if (!data) return;
    _startWheelPolling();
    _wheelLog = [];
    _renderWheelEvent({ ...data, kind: 'wheel_rebuild_started' });
    _showWheelToast(data.total);
    _renderWheelProgress();
});

// Raw build output, throttled by the server. It is the only sign of life
// during a package that takes an hour.
configSocket.on('wheel_rebuild_output', (data) => {
    if (!data) return;
    _renderWheelEvent({ ...data, kind: 'wheel_rebuild_output' });
});

configSocket.on('wheel_rebuild_progress', (data) => {
    if (!data) return;
    _renderWheelEvent({ ...data, kind: 'wheel_rebuild_progress' });
    _setWheelProgressLine(data.name, data.index, data.total);
    _renderWheelProgress();
});

configSocket.on('wheel_rebuild_done', (data) => {
    if (!data) return;
    const t = window.translations || {};
    if (_wheelToast) { _wheelToast.remove(); _wheelToast = null; }

    const ok = (data.rebuilt || []).length;
    const bad = (data.failed || []).length;
    const lines = [(t.wheel_rebuild_done_body || '{count} package(s) rebuilt for this device.')
        .replace('{count}', ok)];
    if (bad) {
        lines.push(' ' + (t.wheel_rebuild_failed || 'Could not build: {names}')
            .replace('{names}', (data.failed || []).join(', ')));
    }
    if (data.restarting) {
        lines.push(' ' + (t.wheel_rebuild_restarting || 'Restarting the service to load them...'));
    }
    _buildLiveToast(
        [_toastIcon('update', bad ? 'accent' : 'success'), ' ' +
            (t.wheel_rebuild_done_title || 'Packages rebuilt')],
        lines,
        bad ? '#f7931a' : '#28a745',
        12000
    );
});
