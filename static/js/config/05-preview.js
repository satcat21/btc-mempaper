// Section preview cards.
// Part 5 of 8, split from config.js. Load order matters:
// these run as classic scripts sharing one global scope.

// ── Section preview cards ──────────────────────────────────────────────────
// Cached preview data fetched from /api/config/preview-data after page load.
window._previewData = {};
// Live unsaved form values that affect preview structure (selects, toggles, etc.)
// Reset on each form render; accumulated as user edits without saving.
window._pendingConfigOverrides = {};

// Sets a preview-value element: animated dots when value is '…', plain text otherwise.
function _setPreviewValue(el, val) {
    if (val === '\u2026') {
        el.innerHTML = '<span class="mpa-dots"></span>';
    } else {
        el.textContent = val;
    }
}

// Build a single-theme info card matching the e-ink info block layout:
// two columns, each centered (label on top, large value below) with spacing.
// Uses the same Roboto font as the e-ink renderer (Regular for labels, Bold for values).
function _buildSingleThemeCard(leftLabel, leftVal, rightLabel, rightVal, dataColor, bg, labelColor) {
    const card = document.createElement('div');
    card.style.cssText = `flex:1;min-width:0;border:1px solid rgba(128,128,128,.2);border-radius:8px;background:${bg};color:${bg === '#fff' ? '#1a1a1e' : '#e8e8ec'};display:grid;grid-template-columns:1fr 1fr;font-family:'Roboto',Arial,sans-serif;`;
    const mkCell = (label, val) => {
        const cell = document.createElement('div');
        cell.style.cssText = 'display:flex;flex-direction:column;align-items:center;text-align:center;padding:12px 6px;';
        const lbl = document.createElement('div');
        lbl.style.cssText = `font-size:.72em;font-weight:400;color:${labelColor};margin-bottom:10px;line-height:1.3;`;
        lbl.textContent = label;
        const v = document.createElement('div');
        v.style.cssText = `font-size:1.12em;font-weight:700;color:${dataColor};`;
        v.className = 'preview-value';
        _setPreviewValue(v, val || '\u2014');
        cell.appendChild(lbl);
        cell.appendChild(v);
        return cell;
    };
    card.appendChild(mkCell(leftLabel, leftVal));
    card.appendChild(mkCell(rightLabel, rightVal));
    return card;
}

// Sections with a preview card per theme. `data` names the entry in
// _previewData, `refresh` the function on window that shows new data, and
// `color` the two color settings, followed by their defaults.
const PREVIEW_SECTIONS = {
    price_stats:       { data: 'price',      refresh: '_refreshPricePreview',      color: 'color_btc_price',    light: '#147A38', dark: '#22C55E' },
    countdown:         { data: 'countdown',  refresh: '_refreshCountdownPreview',  color: 'color_countdown',    light: '#C62828', dark: '#F02D2D' },
    halving:           { data: 'halving',    refresh: '_refreshHalvingPreview',    color: 'color_halving',      light: '#1565C0', dark: '#2979FF' },
    network_stats:     { data: 'network',    refresh: '_refreshNetworkPreview',    color: 'color_network',      light: '#6A1B9A', dark: '#B23CE8' },
    difficulty:        { data: 'difficulty', refresh: '_refreshDifficultyPreview', color: 'color_difficulty',   light: '#00796B', dark: '#4DB6AC' },
    bitaxe_stats:      { data: 'bitaxe',     refresh: '_refreshBitaxePreview',     color: 'color_bitaxe_stats', light: '#8C6D0F', dark: '#FFC400' },
    wallet_monitoring: { data: 'wallet',     refresh: '_refreshWalletPreview',     color: 'color_wallets',      light: '#00838F', dark: '#00BCD4' },
    donation:          { data: 'donation',   refresh: '_refreshDonationPreview',   color: 'color_donation',     light: '#B35C00', dark: '#F7931A' },
};

const _CURRENCY_SYMBOLS = {'USD':'$','EUR':'€','GBP':'£','CAD':'C$','CHF':'CHF','AUD':'A$','JPY':'¥'};

/**
 * The light and the dark card of a section, with the current data.
 *
 * Also replaces the section's refresh function, which fills in new data.
 */
function _buildSectionPreview(categoryId) {
    const section = PREVIEW_SECTIONS[categoryId];
    const cfg = { ...(window.currentConfig || {}), ...(window._pendingConfigOverrides || {}) };
    const describe = _PREVIEW_CARDS[categoryId];
    const { labels, values, selectors = ['.preview-value'], build = _buildSingleThemeCard } =
        describe(cfg, window.translations || {});

    const shown = values(window._previewData[section.data]);
    const cards = [['light', '#fff', '#6a6a78'], ['dark', '#111827', '#aaa']].map(([theme, background, labelColor]) => {
        const color = cfg[`${section.color}_${theme}`] || section[theme];
        const card = build(labels[0], shown[0], labels[1], shown[1], color, background, labelColor);
        card.classList.add(`preview-theme-${theme}`);
        return card;
    });
    window[section.refresh] = (data) => {
        const updated = values(data);
        cards.forEach(card => card.querySelectorAll(selectors.join()).forEach(
            (cell, i) => _setPreviewValue(cell, updated[i])));
    };
    return cards;
}

/** `value` in the first of the units it reaches, e.g. [[1e12, 'T'], [1e9, 'G']]. */
function _inUnit(value, units, baseUnit) {
    const [size, unit] = units.find(([size]) => value >= size) || [];
    return size ? `${_fmtFixed(value / size, 2)} ${unit}` : `${_fmtNum(value)}${baseUnit}`;
}

// What each section's card shows: two labels and, from the section's data, two
// values. Data that has not arrived yet shows as an ellipsis.
const _PREVIEW_CARDS = {
    price_stats(cfg, t) {
        const asHour = cfg.moscow_time_unit === 'hour';
        const currency = cfg.btc_price_currency || 'USD';
        const moscow = m => {
            if (m == null) return '…';
            if (!asHour) return `${_fmtNum(m)} sats`;
            return `${String(Math.floor(m / 100)).padStart(2, '0')}:${String(m % 100).padStart(2, '0')}`;
        };
        return {
            labels: [t.btc_price || 'BTC price', asHour ? (t.moscow_time || 'Moscow time') : `1 ${currency} =`],
            values: d => [
                d?.price == null ? '…' : `${_CURRENCY_SYMBOLS[currency] || currency} ${_fmtNum(d.price)}`,
                moscow(d?.moscow_time),
            ],
        };
    },

    bitaxe_stats(cfg, t) {
        const byDifficulty = cfg.bitaxe_display_mode === 'difficulty';
        const waiting = (cfg.bitaxe_miner_table || []).some(a => a.address?.trim());
        const hashrate = ths => {
            if (ths == null) return waiting ? '…' : `0${_decMark()}0 kH/s`;
            if (ths >= 1000) return `${_fmtFixed(ths / 1000, 2)} PH/s`;
            return ths >= 1 ? `${_fmtFixed(ths, 2)} TH/s` : `${_fmtFixed(ths * 1000, 1)} GH/s`;
        };
        const difficulty = d => d == null ? '0.0K' : formatBitaxeDifficulty(d);
        const result = d => {
            const value = byDifficulty ? d?.best_difficulty : d?.valid_blocks;
            if (value == null && waiting) return '…';
            return byDifficulty ? difficulty(value) : String(value ?? 0);
        };
        return {
            labels: [t.total_hashrate || 'Bitaxe Hashrate',
                     byDifficulty ? (t.best_difficulty || 'Best diff') : (t.valid_blocks || 'Found blocks')],
            values: d => [hashrate(d?.hashrate_ths), result(d)],
        };
    },

    wallet_monitoring(cfg, t) {
        const inSats = cfg.wallet_balance_unit === 'sats';
        const currency = cfg.wallet_balance_currency || 'EUR';
        const symbol = _CURRENCY_SYMBOLS[currency] || currency;
        const waiting = (cfg.wallet_balance_addresses_with_comments || []).some(a => a.address?.trim());
        const total = btc => {
            if (btc == null && waiting) return '…';
            return inSats ? _fmtNum((btc ?? 0) * 1e8) : _fmtFixed(btc ?? 0, 8);
        };
        const fiat = d => {
            if (d?.fiat_value != null) return `${_fmtNum(d.fiat_value)} ${symbol}`;
            // The server sends none where its price is in another currency.
            const price = window._previewData.price?.price;
            if (price && d?.total_btc != null) return `${_fmtNum(d.total_btc * price)} ${symbol}`;
            return waiting ? '…' : `${_fmtFixed(0, 2)} ${symbol}`;
        };
        return {
            labels: [inSats ? (t.wallet_balance_sats || 'Total (Sats)') : (t.total_balance || 'Total Balance'),
                     t.fiat_value || 'Fiat value'],
            values: d => [total(d?.total_btc), fiat(d)],
        };
    },

    donation(cfg, t) {
        const mode = cfg.donation_display_mode || 'latest';
        // Either one donation, as pushed by the server, or one per display mode.
        const pick = d => d && (d.latest !== undefined || d.highest !== undefined)
            ? d[mode] || d.auto || d.latest || d.highest
            : d;
        return {
            build: _buildDonationCard,
            selectors: ['.don-header', '.don-msg'],
            labels: [],
            values: d => [pick(d)?.header_text || t.donation_no_donations || 'No donations yet',
                          pick(d)?.message || '—'],
        };
    },

    countdown(cfg, t) {
        // As many decimals as it takes not to round up to 100 %.
        const percent = p => {
            let decimals = 2;
            while (decimals < 10 && p.toFixed(decimals) === (100).toFixed(decimals)) decimals++;
            return `${_fmtFixed(p, decimals)}%`;
        };
        return {
            labels: [t.btc_remaining || 'BTC Remaining', t.pct_mined || '% Mined'],
            values: d => [d?.remaining_btc == null ? '…' : `${_fmtNum(d.remaining_btc, 2)} BTC`,
                          d?.pct_mined == null ? '…' : percent(d.pct_mined)],
        };
    },

    halving(cfg, t) {
        const lang = window._pendingLanguage || cfg.language || 'en';
        const date = iso => {
            try { return iso ? _formatSpecificDate(new Date(iso), lang) : '…'; } catch (e) { return '…'; }
        };
        const left = d => {
            if (!d) return '…';
            return (d.hours_remaining ?? 0) < 24
                ? `${_fmtFixed(d.hours_remaining || 0, 1)}h`
                : `${Math.round(d.days_remaining || 0)}d`;
        };
        const inHours = (window._previewData.halving?.hours_remaining ?? 999) < 24;
        return {
            labels: [t.halving_date || 'Next Halving',
                     inHours ? (t.halving_hours_left || 'Hours Until Halving')
                             : (t.halving_days_left || 'Days Until Halving')],
            values: d => [date(d?.estimated_date), left(d)],
        };
    },

    network_stats(cfg, t) {
        const hashUnits = [[1e18, 'EH/s'], [1e15, 'PH/s'], [1e12, 'TH/s'], [1e9, 'GH/s']];
        return {
            labels: [t.network_hashrate || 'Network Hashrate', t.network_difficulty || 'Difficulty'],
            values: d => [d?.hashrate == null ? '…' : _inUnit(d.hashrate, hashUnits, ' H/s'),
                          d?.difficulty == null ? '…' : _inUnit(d.difficulty, [[1e12, 'T'], [1e9, 'G'], [1e6, 'M']], '')],
        };
    },

    difficulty(cfg, t) {
        return {
            labels: [t.difficulty_retarget || 'Retarget In', t.difficulty_change || 'Difficulty Change'],
            values: d => [
                d?.remaining_blocks == null ? '…' : `${_fmtNum(d.remaining_blocks)} ${t.blocks_unit || 'blocks'}`,
                // Signed, as on the panel: a retarget downwards must not read as one up.
                d?.change_percent == null ? '…' : `${d.change_percent >= 0 ? '+' : ''}${_fmtFixed(d.change_percent, 2)}%`,
            ],
        };
    },
};

function _buildDonationCard(_label, header, _label2, message, color, background, labelColor) {
    const card = document.createElement('div');
    card.style.cssText = `flex:1;min-width:0;border:1px solid rgba(128,128,128,.2);border-radius:8px;background:${background};display:flex;flex-direction:column;align-items:center;text-align:center;padding:12px 8px;gap:10px;font-family:'Roboto',Arial,sans-serif;`;
    const hdr = document.createElement('div');
    hdr.style.cssText = `font-size:.72em;font-weight:400;color:${labelColor};line-height:1.3;`;
    hdr.className = 'don-header';
    hdr.textContent = header;
    const msg = document.createElement('div');
    msg.style.cssText = `font-size:1.05em;font-weight:700;color:${color};`;
    msg.className = 'don-msg';
    msg.textContent = message;
    card.append(hdr, msg);
    return card;
}

// Fit a hash string into `span` without wrapping.
// Truncates symmetrically from the middle, inserting "…", using all available
// width inside the parent's padding.  Accounts for CSS letter-spacing.
function _fitHashSpan(span, fullHash) {
    if (!fullHash) return;
    span._fullHash = fullHash;
    const container = span.parentElement;
    if (!container) { span.textContent = fullHash; return; }

    // Subtract container padding so the hash stays within the visible frame
    const ccs = window.getComputedStyle(container);
    const hPad = parseFloat(ccs.paddingLeft || 0) + parseFloat(ccs.paddingRight || 0);
    const availWidth = container.clientWidth - hPad - 4; // 4px breathing room
    if (availWidth <= 0) { span.textContent = fullHash; return; }

    const canvas = (_fitHashSpan._cv = _fitHashSpan._cv || document.createElement('canvas'));
    const ctx = canvas.getContext('2d');
    const cs = window.getComputedStyle(span);
    ctx.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;

    // Mirror letter-spacing so canvas measureText matches the rendered width.
    // ctx.letterSpacing is supported in Chrome 99+/Firefox 104+; fall back to
    // manual addition of per-character spacing for older engines.
    const letterSpacingPx = parseFloat(cs.letterSpacing) || 0;
    if ('letterSpacing' in ctx) {
        ctx.letterSpacing = cs.letterSpacing;
    }
    const measure = (text) => {
        const w = ctx.measureText(text).width;
        return ('letterSpacing' in ctx) ? w : w + letterSpacingPx * Math.max(text.length - 1, 0);
    };

    if (measure(fullHash) <= availWidth) {
        span.textContent = fullHash;
        return;
    }
    const ellipsis = '…';
    const budget = availWidth - measure(ellipsis);
    let lo = 0, hi = Math.floor(fullHash.length / 2);
    while (lo < hi) {
        const mid = Math.ceil((lo + hi) / 2);
        if (measure(fullHash.slice(0, mid) + fullHash.slice(-mid)) <= budget) {
            lo = mid;
        } else {
            hi = mid - 1;
        }
    }
    span.textContent = lo > 0
        ? fullHash.slice(0, lo) + ellipsis + fullHash.slice(-lo)
        : ellipsis;
}

function createDateColorGroup() {
    const t = window.translations || {};
    const cfg = window.currentConfig || {};
    const lang = cfg['language'] || 'en';

    const lightStart = cfg['color_date_start_light'] || '#1c82c0';
    const lightEnd   = cfg['color_date_end_light']   || '#c040a8';
    const darkStart  = cfg['color_date_start_dark']  || '#4FC3F7';
    const darkEnd    = cfg['color_date_end_dark']    || '#BA68C8';

    const previewText = _formatDateForPreview(lang);

    const wrapper = document.createElement('div');
    wrapper.style.width = '100%';

    // Genesis block hash — fallback when no live block hash is available yet
    const SAMPLE_HASH = '000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f';

    function getDateHashChars() {
        return window._previewData?.latestBlockHash || SAMPLE_HASH;
    }

    function buildHashPreview(startVal, endVal) {
        const span = document.createElement('span');
        span.style.cssText = `font-family:'IBMPlexMono',monospace; font-size:0.58em; letter-spacing:0.02em; background:linear-gradient(90deg,${startVal},${endVal}); -webkit-background-clip:text; -webkit-text-fill-color:transparent; background-clip:text; margin-top:6px; display:block; white-space:nowrap; overflow:hidden;`;
        requestAnimationFrame(() => _fitHashSpan(span, getDateHashChars()));
        if (typeof ResizeObserver !== 'undefined') {
            const ro = new ResizeObserver(() => _fitHashSpan(span, span._fullHash || getDateHashChars()));
            requestAnimationFrame(() => { if (span.parentElement) ro.observe(span.parentElement); });
        }
        return span;
    }

    function buildRow(themeLabel, startKey, endKey, startVal, endVal, bgColor, previewBg, previewShadow) {
        const row = document.createElement('div');
        row.className = 'date-color-row';
        row.style.background = bgColor;

        const label = document.createElement('div');
        label.style.cssText = 'width:100%; font-weight:600; font-size:0.95em; margin-bottom:4px; color:var(--text-primary)';
        label.textContent = themeLabel;
        row.appendChild(label);

        const startGroup = document.createElement('div');
        startGroup.style.cssText = 'display:flex; flex-direction:column; gap:4px;';
        const startLabel = document.createElement('span');
        startLabel.style.cssText = 'font-size:0.8em; color:var(--text-secondary)';
        startLabel.textContent = t.holiday_color_start || 'Start Color';
        startGroup.appendChild(startLabel);
        const startInput = createColorInput(startVal);
        startInput.dataset.configKey = startKey;
        startGroup.appendChild(startInput);
        row.appendChild(startGroup);

        const endGroup = document.createElement('div');
        endGroup.style.cssText = 'display:flex; flex-direction:column; gap:4px;';
        const endLabel = document.createElement('span');
        endLabel.style.cssText = 'font-size:0.8em; color:var(--text-secondary)';
        endLabel.textContent = t.holiday_color_end || 'End Color';
        endGroup.appendChild(endLabel);
        const endInput = createColorInput(endVal);
        endInput.dataset.configKey = endKey;
        endGroup.appendChild(endInput);
        row.appendChild(endGroup);

        const preview = document.createElement('div');
        preview.className = 'date-color-preview';
        preview.style.cssText = `flex:1; min-width:160px; display:flex; flex-direction:column; align-items:center; justify-content:center; padding:10px 16px; border-radius:6px; background:${previewBg};`;
        if (previewShadow) preview.classList.add(previewShadow);
        const previewSpan = document.createElement('span');
        previewSpan.style.cssText = 'font-size:1.05em; font-weight:700; background:linear-gradient(90deg,' + startVal + ',' + endVal + '); -webkit-background-clip:text; -webkit-text-fill-color:transparent; background-clip:text;';
        previewSpan.textContent = previewText;
        preview.appendChild(previewSpan);
        const hashSpan = buildHashPreview(startVal, endVal);
        preview.appendChild(hashSpan);
        row.appendChild(preview);

        function updatePreview() {
            const s = startInput.getValue ? startInput.getValue() : startVal;
            const e = endInput.getValue ? endInput.getValue() : endVal;
            const grad = `linear-gradient(90deg,${s},${e})`;
            previewSpan.style.background = grad;
            previewSpan.style.webkitBackgroundClip = 'text';
            previewSpan.style.backgroundClip = 'text';
            hashSpan.style.background = grad;
            hashSpan.style.webkitBackgroundClip = 'text';
            hashSpan.style.backgroundClip = 'text';
        }
        startInput.addEventListener('input', updatePreview);
        endInput.addEventListener('input', updatePreview);

        return { row, hashSpan };
    }

    const { row: lightRow, hashSpan: lightDateHashSpan } = buildRow(
        t.holiday_color_light_theme || 'Light Theme',
        'color_date_start_light', 'color_date_end_light',
        lightStart, lightEnd,
        'rgba(255,255,255,.04)', '#ffffff', 'preview-card-light'
    );
    wrapper.appendChild(lightRow);

    const { row: darkRow, hashSpan: darkDateHashSpan } = buildRow(
        t.holiday_color_dark_theme || 'Dark Theme',
        'color_date_start_dark', 'color_date_end_dark',
        darkStart, darkEnd,
        'rgba(0,0,0,.04)', '#1a1a2e', 'preview-card-dark'
    );
    wrapper.appendChild(darkRow);

    window._refreshDateHashPreview = (blockHash) => {
        const chars = blockHash || getDateHashChars();
        _fitHashSpan(lightDateHashSpan, chars);
        _fitHashSpan(darkDateHashSpan,  chars);
    };

    return wrapper;
}

function createHolidayColorGroup() {
    const t = window.translations || {};
    const wrapper = document.createElement('div');
    wrapper.style.width = '100%';

    // Read current values from the already-loaded config
    const cfg = window.currentConfig || {};
    const lightStart = cfg['color_holiday_start_light'] || '#D17300';
    const lightEnd   = cfg['color_holiday_end_light'] || '#C62828';
    const darkStart  = cfg['color_holiday_start_dark'] || '#F7931A';
    const darkEnd    = cfg['color_holiday_end_dark'] || '#FF6F6F';

    const _hLang = (window.currentConfig || {})['language'] || 'en';
    const { dateStr: _hDateStr, title: _hTitle } = _getHolidayPreview(_hLang);
    const previewText = `${_hDateStr}  ${_hTitle}`;

    // Genesis block hash — fallback when no live block hash is available yet
    const GENESIS_HASH = '000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f';

    function getHashChars() {
        return window._previewData?.latestBlockHash || GENESIS_HASH;
    }

    function buildHashPreviewH(startVal, endVal) {
        const span = document.createElement('span');
        span.style.cssText = `font-family:'IBMPlexMono',monospace; font-size:0.58em; letter-spacing:0.02em; background:linear-gradient(90deg,${startVal},${endVal}); -webkit-background-clip:text; -webkit-text-fill-color:transparent; background-clip:text; margin-top:6px; display:block; white-space:nowrap; overflow:hidden;`;
        requestAnimationFrame(() => _fitHashSpan(span, getHashChars()));
        if (typeof ResizeObserver !== 'undefined') {
            const ro = new ResizeObserver(() => _fitHashSpan(span, span._fullHash || getHashChars()));
            requestAnimationFrame(() => { if (span.parentElement) ro.observe(span.parentElement); });
        }
        return span;
    }

    function buildRow(themeLabel, startKey, endKey, startVal, endVal, bgColor, previewBg, previewShadow) {
        const row = document.createElement('div');
        row.className = 'date-color-row';
        row.style.background = bgColor;

        const label = document.createElement('div');
        label.style.cssText = 'width:100%; font-weight:600; font-size:0.95em; margin-bottom:4px; color:var(--text-primary)';
        label.textContent = themeLabel;
        row.appendChild(label);

        const startGroup = document.createElement('div');
        startGroup.style.cssText = 'display:flex; flex-direction:column; gap:4px;';
        const startLabel = document.createElement('span');
        startLabel.style.cssText = 'font-size:0.8em; color:var(--text-secondary)';
        startLabel.textContent = t.holiday_color_start || 'Start Color';
        startGroup.appendChild(startLabel);
        const startInput = createColorInput(startVal);
        startInput.dataset.configKey = startKey;
        startGroup.appendChild(startInput);
        row.appendChild(startGroup);

        const endGroup = document.createElement('div');
        endGroup.style.cssText = 'display:flex; flex-direction:column; gap:4px;';
        const endLabel = document.createElement('span');
        endLabel.style.cssText = 'font-size:0.8em; color:var(--text-secondary)';
        endLabel.textContent = t.holiday_color_end || 'End Color';
        endGroup.appendChild(endLabel);
        const endInput = createColorInput(endVal);
        endInput.dataset.configKey = endKey;
        endGroup.appendChild(endInput);
        row.appendChild(endGroup);

        // Gradient preview (date/holiday text + hash sample line)
        const preview = document.createElement('div');
        preview.className = 'date-color-preview';
        preview.style.cssText = `flex:1; min-width:160px; display:flex; flex-direction:column; align-items:center; justify-content:center; padding:10px 16px; border-radius:6px; background:${previewBg};`;
        if (previewShadow) preview.classList.add(previewShadow);
        const previewSpan = document.createElement('span');
        previewSpan.style.cssText = 'font-size:1.1em; font-weight:700; background:linear-gradient(90deg,' + startVal + ',' + endVal + '); -webkit-background-clip:text; -webkit-text-fill-color:transparent; background-clip:text;';
        previewSpan.textContent = previewText;
        preview.appendChild(previewSpan);
        const hashSpan = buildHashPreviewH(startVal, endVal);
        preview.appendChild(hashSpan);
        row.appendChild(preview);

        // Live-update the gradient preview when colors change
        function updatePreview() {
            const s = startInput.getValue ? startInput.getValue() : startVal;
            const e = endInput.getValue ? endInput.getValue() : endVal;
            const grad = `linear-gradient(90deg,${s},${e})`;
            previewSpan.style.background = grad;
            previewSpan.style.webkitBackgroundClip = 'text';
            previewSpan.style.backgroundClip = 'text';
            hashSpan.style.background = grad;
            hashSpan.style.webkitBackgroundClip = 'text';
            hashSpan.style.backgroundClip = 'text';
        }
        startInput.addEventListener('input', updatePreview);
        endInput.addEventListener('input', updatePreview);

        return { row, previewSpan, hashSpan };
    }

    const { row: lightRow, previewSpan: lightSpan, hashSpan: lightHashSpan } = buildRow(
        t.holiday_color_light_theme || 'Light Theme',
        'color_holiday_start_light', 'color_holiday_end_light',
        lightStart, lightEnd,
        'rgba(255,255,255,.04)', '#ffffff', 'preview-card-light'
    );
    wrapper.appendChild(lightRow);

    const { row: darkRow, previewSpan: darkSpan, hashSpan: darkHashSpan } = buildRow(
        t.holiday_color_dark_theme || 'Dark Theme',
        'color_holiday_start_dark', 'color_holiday_end_dark',
        darkStart, darkEnd,
        'rgba(0,0,0,.04)', '#1a1a2e', 'preview-card-dark'
    );
    wrapper.appendChild(darkRow);

    // Hook language-change refresh so preview text stays in sync
    window._refreshHolidayPreview = (overrideLang) => {
        const l = overrideLang || window._pendingLanguage || (window.currentConfig || {})['language'] || 'en';
        const { dateStr, title } = _getHolidayPreview(l);
        const text = `${dateStr}  ${title}`;
        lightSpan.textContent = text;
        darkSpan.textContent  = text;
    };

    window._refreshHolidayHashPreview = (blockHash) => {
        const chars = blockHash || getHashChars();
        _fitHashSpan(lightHashSpan, chars);
        _fitHashSpan(darkHashSpan,  chars);
    };

    return wrapper;
}

function createBlockHeightColorGroup() {
    const t = window.translations || {};
    const cfg = window.currentConfig || {};

    // The scale comes from the server - the same stop tables, median, neutral
    // band and floor the renderer maps with - and the page walks it here. It has
    // to: the fee is chosen by a slider now, so no set of pre-colored samples
    // can answer for the value the reader lands on. The tables themselves stay
    // defined in one place, lib/render/formatting.py, and arrive as data.
    const data = window.blockHeightPreview || {};
    // The stop tables and the two tone amounts are properties of the scale, so
    // they are read once. Everything downstream of the tip - the medians, the
    // fee each tier is at, the height under the gradient - is read through
    // live() instead, because a block landing replaces the payload wholesale and
    // this panel outlives it.
    const live = () => window.blockHeightPreview || data;
    const LIGHTEN = typeof data.lighten === 'number' ? data.lighten : 0.45;
    const DEEPEN  = typeof data.deepen  === 'number' ? data.deepen  : 0.85;
    const BAND    = typeof data.neutral_band === 'number' ? data.neutral_band : 0.05;
    const UNKNOWN = data.unknown || '#787882';

    // ── The tier being colored ───────────────────────────────────────────────
    // "Fee Used for the Block Height" now sits in this same panel, one field
    // above, and it is not a label: each tier carries its own 30-day median, and
    // fastestFee's is several times minimumFee's. The same 3 sat/vB is therefore
    // cool against one and warm against the other, and a preview that answered
    // for the saved tier while the reader picked another would show a color the
    // device will never draw. All five arrive together, so switching costs
    // nothing and needs no save.
    //
    // Read from the pending overrides first: that is where the form records an
    // edit that has not been saved, which is exactly the state being previewed.
    const DEFAULT_TIER = 'minimumFee';
    const currentTier = () =>
        (window._pendingConfigOverrides || {}).fee_parameter
        || cfg.fee_parameter || DEFAULT_TIER;

    let BASELINE = null;         // the tier's 30-day median, or null when thin
    let BASELINE_STATS = null;   // how much history that median rests on
    let CHEAP_FLOOR = 0;         // the network minimum, shared by every tier
    let TIER_FEE = null;         // what this tier costs at the current tip
    let TIER_PREV_FEE = null;    // and what it cost at the block before it

    function readTier() {
        const d = live();
        // The flat keys are the saved tier's entry, kept as the fallback for a
        // payload from before `tiers` travelled.
        const rec = (d.tiers || {})[currentTier()] || {
            baseline: d.baseline, stats: d.baseline_stats, current_fee: d.current_fee,
        };
        BASELINE = (typeof rec.baseline === 'number' && rec.baseline > 0)
            ? rec.baseline : null;
        BASELINE_STATS = rec.stats || null;
        TIER_FEE = Number.isFinite(rec.current_fee) ? rec.current_fee : null;
        TIER_PREV_FEE = Number.isFinite(rec.previous_fee) ? rec.previous_fee : null;
        CHEAP_FLOOR = typeof d.cheap_floor === 'number' ? d.cheap_floor : 0;
    }
    readTier();

    const parseHex = (hex) => {
        const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
        if (!m) return null;
        const n = parseInt(m[1], 16);
        return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    };
    // Truncating, not rounding: Python's int() drops the fraction, and a channel
    // that disagrees by one is a channel that disagrees - the whole point of
    // shipping the tables rather than a lookalike is that the two agree exactly.
    const toHex = (rgb) => '#' + rgb
        .map(v => Math.trunc(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0'))
        .join('');
    const stopTable = (rows) => (rows || [])
        .map(([pos, hex]) => ({ pos, rgb: parseHex(hex) }))
        .filter(s => s.rgb);

    const COOL = stopTable((data.relative || {}).cool);
    const WARM = stopTable((data.relative || {}).warm);

    // Straight port of _interpolate: clamped at both ends, linear between the
    // two stops the position falls inside.
    const interpolate = (stops, pos) => {
        if (!stops.length) return parseHex(UNKNOWN);
        if (pos <= stops[0].pos) return stops[0].rgb;
        if (pos >= stops[stops.length - 1].pos) return stops[stops.length - 1].rgb;
        for (let i = 0; i < stops.length - 1; i++) {
            const a = stops[i], b = stops[i + 1];
            if (a.pos <= pos && pos <= b.pos) {
                const span = (b.pos - a.pos) || 1;
                const k = (pos - a.pos) / span;
                // Truncated here as well as in toHex, because the renderer
                // truncates at both steps too: an interpolated channel is an int
                // before it is ever lightened or deepened.
                return a.rgb.map((v, j) => Math.trunc(v + k * (b.rgb[j] - v)));
            }
        }
        return stops[stops.length - 1].rgb;
    };

    const MODE_HINTS = {
        constant: t.fee_mode_constant_desc ||
            'The block height always uses your color, as a gradient from top to bottom. Fees never change it.',
        relative: t.fee_mode_relative_desc ||
            'Compares the fee against what the same fee level has cost over the last 30 days. Cool means cheaper than usual, warm means dearer, your color means ordinary — so a cheap moment still looks cheap in a low-fee year.',
        manual: t.fee_mode_manual_desc ||
            'Fixed sat/vB thresholds you set yourself. No history involved, so the same fee always reads the same color.',
    };

    // Mode C's five thresholds. Only shown for that scale; they mean nothing to
    // the other two. The colors and defaults come from the server's own table,
    // so the swatch beside each field is the ink that field actually selects;
    // only the wording lives here. `hint` is shown on hover rather than under
    // the box: five sentences under five narrow number fields would crowd the
    // grid out of usefulness.
    const MANUAL_TEXT = {
        blue:   [t.fee_manual_blue   || 'Blue up to',
                 t.fee_manual_blue_desc   || 'Very cheap — a good moment for transactions and UTXO consolidation.'],
        green:  [t.fee_manual_green  || 'Green up to',
                 t.fee_manual_green_desc  || 'Cheap — comfortable for everyday transactions.'],
        yellow: [t.fee_manual_yellow || 'Yellow up to',
                 t.fee_manual_yellow_desc || 'Moderate — routine transactions are fine, consolidation can wait.'],
        orange: [t.fee_manual_orange || 'Orange up to',
                 t.fee_manual_orange_desc || 'Expensive — send only what cannot wait.'],
        red:    [t.fee_manual_red    || 'Red from',
                 t.fee_manual_red_desc    || 'Very expensive — wait unless it is urgent.'],
    };
    const MANUAL_ORDER = (data.manual_order && data.manual_order.length)
        ? data.manual_order
        : [['blue', '#005AFF', 0.5], ['green', '#00C846', 0.8],
           ['yellow', '#EBD700', 1.5], ['orange', '#FF8200', 3.0],
           ['red', '#D71919', 5.0]];
    const MANUAL_FIELDS = MANUAL_ORDER.map(([name, hex, dflt]) => {
        const [label, hint] = MANUAL_TEXT[name] || [name, ''];
        return { name, key: 'fee_manual_' + name, hex, dflt, label, hint };
    });

    // Declared here rather than beside the fields it collects: the theme rows
    // are built first and color themselves from these live values, so the
    // binding has to exist before the first paint.
    const manualInputs = {};

    const lighten = (hex) => {
        const rgb = parseHex(hex);
        if (!rgb) return hex;
        return toHex(rgb.map(v => v + LIGHTEN * (255 - v)));
    };
    const deepen = (hex) => {
        const rgb = parseHex(hex);
        if (!rgb) return hex;
        return toHex(rgb.map(v => v * DEEPEN));
    };

    // What the user has typed, right now — not what was last saved. The slider
    // is dragged while these are being edited, so reading the fields keeps the
    // color under the thumb answering to the numbers on screen.
    const manualThreshold = (f) => {
        const live = parseFloat(manualInputs[f.key] && manualInputs[f.key].value);
        if (Number.isFinite(live)) return Math.max(0, live);
        const saved = parseFloat(cfg[f.key]);
        return Math.max(0, Number.isFinite(saved) ? saved : f.dflt);
    };
    // Sorted, exactly as _manual_stops sorts: thresholds that cross over would
    // otherwise invert a section of the ramp, and a transposed digit should not
    // discard the other four numbers.
    const manualStops = () => MANUAL_FIELDS
        .map(f => ({ pos: manualThreshold(f), rgb: parseHex(f.hex) }))
        .filter(s => s.rgb)
        .sort((a, b) => a.pos - b.pos);

    // The port of _fee_color_for. null means "no signal" — the fee reads as
    // ordinary, or was never consulted — and the caller substitutes the picked
    // base color, which is precisely what the renderer does with its own null.
    const feeColorFor = (fee, mode) => {
        if (mode === 'constant') return null;
        if (fee === null || fee === undefined || !Number.isFinite(fee)) return UNKNOWN;
        if (mode === 'manual' || !BASELINE) return toHex(interpolate(manualStops(), fee));
        if (CHEAP_FLOOR && fee <= CHEAP_FLOOR && CHEAP_FLOOR < BASELINE) {
            return COOL.length ? toHex(COOL[0].rgb) : UNKNOWN;
        }
        const ratio = fee / BASELINE;
        if (ratio <= 0) return UNKNOWN;
        if (Math.abs(ratio - 1) <= BAND) return null;
        const pos = Math.log2(ratio);
        return toHex(interpolate(pos < 0 ? COOL : WARM, pos));
    };

    // ── Slider travel ────────────────────────────────────────────────────────
    // Two linear halves joined at the anchor, so the anchor sits under the
    // middle of the track whatever the range around it. Each scale needs a
    // different frame, and one linear sweep cannot serve them all: the constant
    // scale's 0-1000 sat/vB would put every fee ever paid in the first percent
    // of the travel, and 0-4x a median of 1.8 would give the whole cheap half of
    // the relative scale a quarter of it - the half that decides whether now is
    // a good moment to send. Where the two halves happen to be equal - the
    // manual scale - the mapping degenerates to linear on its own.
    const SLIDER_STEPS = 1000;
    const MANUAL_HEADROOM = typeof data.manual_headroom === 'number'
        ? data.manual_headroom : 1.1;
    // How far past the median the relative track runs. Four times it is log2 =
    // 2.0, the last stop of the warm ramp, so the track ends where the colors do.
    const SLIDER_HEADROOM = typeof data.slider_headroom === 'number'
        ? data.slider_headroom : 4.0;

    // The manual track is framed by the thresholds themselves, read live so it
    // re-frames while they are being typed rather than after a save: a tenth
    // past the top one, midpoint halfway, which leaves that track plain linear.
    // It can afford to be - it spans a handful of sat/vB rather than a thousand
    // - and above the top threshold the table has nothing further to say, so
    // travel spent up there could only show the same color again.
    const manualSliderRange = () => {
        const top = manualStops().reduce((a, s) => Math.max(a, s.pos), 0);
        if (!(top > 0)) return null;
        const max = top * MANUAL_HEADROOM;
        return { min: 0, anchor: max / 2, max };
    };

    const sliderRange = (mode) => {
        // The relative track is framed around the median of the tier currently
        // selected, computed here rather than taken from the payload: the server
        // can only frame the tier that was saved, and the dropdown beside this
        // slider changes which one that is without a save.
        if (mode === 'relative' && BASELINE) {
            return { min: 0, anchor: BASELINE, max: BASELINE * SLIDER_HEADROOM };
        }
        // Relative without a median colors from the manual table, so it takes
        // that table's frame too rather than a span around a median it does not
        // have.
        if (mode === 'manual' || mode === 'relative') {
            const framed = manualSliderRange();
            if (framed) return framed;
        }
        const r = (data.slider || {})[mode] || {};
        const min = Number.isFinite(r.min) ? r.min : 0;
        const max = Number.isFinite(r.max) && r.max > min ? r.max : 1000;
        const anchor = Number.isFinite(r.anchor) ? r.anchor : (min + max) / 2;
        return { min, max, anchor: Math.min(Math.max(anchor, min), max) };
    };
    const feeAtPosition = (pos, range) => {
        const half = SLIDER_STEPS / 2;
        return pos <= half
            ? range.min + (range.anchor - range.min) * (pos / half)
            : range.anchor + (range.max - range.anchor) * ((pos - half) / half);
    };
    const positionOfFee = (fee, range) => {
        const half = SLIDER_STEPS / 2;
        if (fee <= range.anchor) {
            const span = range.anchor - range.min;
            return span > 0 ? Math.round(((fee - range.min) / span) * half) : 0;
        }
        const span = range.max - range.anchor;
        return span > 0
            ? Math.round(half + ((fee - range.anchor) / span) * half)
            : SLIDER_STEPS;
    };

    // ── The track, painted in the scale it selects from ──────────────────────
    // The slider is the scale, so it may as well show it: every position is
    // already a fee, and every fee already has a color. Reading the ramp off
    // the track answers "where does green stop" without dragging to find out,
    // and makes the neutral band visible as the gap it is rather than something
    // the reader discovers by accident. It also exposes the shape of the travel
    // - the manual scale's five even bands look nothing like the relative
    // scale's long cool run into a short warm one.
    //
    // A range input's track can only be reached through vendor pseudo-elements,
    // which inline styles cannot set, so the ramp is handed over as a custom
    // property (those do inherit into pseudo-elements) and the rules are
    // injected once. Keeping them here rather than in config.css means the group
    // carries its own appearance, exactly as the rest of this panel does.
    const PANEL_STYLE_ID = 'fee-scale-slider-style';
    function ensurePanelStyles() {
        if (document.getElementById(PANEL_STYLE_ID)) return;
        const el = document.createElement('style');
        el.id = PANEL_STYLE_ID;
        el.textContent = `
.fee-scale-slider { -webkit-appearance:none; appearance:none; width:100%; height:20px;
    background:transparent; cursor:pointer; }
.fee-scale-slider:focus { outline:none; }
.fee-scale-slider::-webkit-slider-runnable-track { height:10px; border-radius:5px;
    background:var(--fee-scale-track,#888); border:1px solid rgba(127,127,127,.4); }
.fee-scale-slider::-moz-range-track { height:10px; border-radius:5px;
    background:var(--fee-scale-track,#888); border:1px solid rgba(127,127,127,.4); }
.fee-scale-slider::-webkit-slider-thumb { -webkit-appearance:none; width:18px; height:18px;
    margin-top:-5px; border-radius:50%; background:#fff; border:2px solid rgba(0,0,0,.6);
    box-shadow:0 1px 3px rgba(0,0,0,.45); }
.fee-scale-slider::-moz-range-thumb { width:18px; height:18px; border-radius:50%;
    background:#fff; border:2px solid rgba(0,0,0,.6); box-shadow:0 1px 3px rgba(0,0,0,.45); }
.fee-scale-slider:focus-visible::-webkit-slider-thumb { outline:2px solid var(--accent,#f7931a); outline-offset:2px; }
.fee-scale-slider:focus-visible::-moz-range-thumb { outline:2px solid var(--accent,#f7931a); outline-offset:2px; }

/* What each manual band means, on hover. Its own element rather than a title
   attribute: the browser holds a native tooltip back for about a second and
   pairs it with a help cursor, and neither is wanted on a label whose whole job
   is to be read. This one appears the moment the pointer arrives, leaves the
   cursor alone, and is real text in the DOM - so it reaches a screen reader,
   which a title attribute does not reliably do. :focus-within brings it up for
   the keyboard too, when the field beneath it is tabbed into. */
.fee-tip-host { position:relative; }
.fee-tip {
    position:absolute; left:50%; transform:translateX(-50%);
    bottom:calc(100% + 7px); z-index:40;
    width:max-content; max-width:min(260px,70vw); padding:7px 9px;
    border-radius:6px; font-size:0.95em; font-weight:400; line-height:1.35;
    text-align:left; white-space:normal;
    background:#22222c; color:#f2f2f6; border:1px solid rgba(255,255,255,.16);
    box-shadow:0 5px 16px rgba(0,0,0,.4);
    opacity:0; visibility:hidden; pointer-events:none; transition:none; }
.fee-tip::after {
    content:''; position:absolute; top:100%; left:50%; margin-left:-5px;
    border:5px solid transparent; border-top-color:#22222c; }
.fee-tip-host:hover > .fee-tip,
.fee-tip-host:focus-within > .fee-tip { opacity:1; visibility:visible; }`;
        document.head.appendChild(el);
    }

    // The picked color paints the stretch where the fee says nothing - the
    // neutral band, and the whole of the constant scale. Which of the two
    // pickers is the honest answer depends on the theme the *config page* is in,
    // since that is the background the track is being read against.
    const baseInputs = {};
    function neutralInk() {
        const key = document.body && document.body.classList.contains('dark-mode')
            ? 'dark' : 'light';
        const input = baseInputs[key] || baseInputs.light || baseInputs.dark;
        const picked = input && input.getValue ? input.getValue() : null;
        return parseHex(picked) ? picked : (key === 'dark' ? '#919191' : '#545454');
    }

    // Enough samples that the piecewise ramps read as continuous; both scales
    // are linear between stops, so nothing is lost between them.
    const TRACK_SAMPLES = 60;
    let sliderEl = null;
    function paintTrack() {
        if (!sliderEl) return;
        const mode = modeSelect.value;
        const range = sliderRange(mode);
        const neutral = neutralInk();
        const stops = [];
        for (let i = 0; i <= TRACK_SAMPLES; i++) {
            const pct = i / TRACK_SAMPLES;
            const fee = feeAtPosition(pct * SLIDER_STEPS, range);
            stops.push(`${feeColorFor(fee, mode) || neutral} ${(pct * 100).toFixed(2)}%`);
        }
        sliderEl.style.setProperty('--fee-scale-track',
            `linear-gradient(90deg,${stops.join(',')})`);
    }

    // The tip the device is actually on, from the same fee cache the colors are
    // read out of. The literal below is a last resort for a page opened before
    // the first block has been seen - a preview of a real height is the only one
    // whose digit count matches what the panel will draw.
    //
    // Grouped by the number_format setting, exactly as the renderer groups it.
    // Read at paint time rather than captured once, so switching the setting
    // repunctuates the sample instead of leaving it on the old separator.
    const sampleHeight = () => _fmtNum(
        live().block_height || window._previewData?.blockHeight
        || cfg.__block_height || 914427);

    const wrapper = document.createElement('div');
    wrapper.style.width = '100%';

    // ── Scale selector, above both theme rows ────────────────────────────────
    // No label of its own: the group is already headed "Block Height Color &
    // Scale", and a "Block Height Color Scale" caption under it said the same
    // thing twice before the reader reached the dropdown.
    const modeWrap = document.createElement('div');
    modeWrap.style.cssText = 'display:flex; flex-direction:column; gap:4px; margin-bottom:12px;';

    const modeSelect = document.createElement('select');
    modeSelect.className = 'form-select';
    modeSelect.dataset.configKey = 'fee_color_mode';
    [
        ['constant', t.fee_mode_constant || 'Constant — always your color'],
        // Marked in the option rather than the description: this is the choice
        // being made, so the steer belongs where the choosing happens.
        ['relative', (t.fee_mode_relative || 'Relative — cheap or dear (right now)')
                     + ' ' + (t.recommended || '(recommended)')],
        ['manual',   t.fee_mode_manual   || 'Manual — your own sat/vB thresholds'],
    ].forEach(([val, label]) => {
        const o = document.createElement('option');
        o.value = val;
        o.textContent = label;
        if ((cfg.fee_color_mode || 'relative') === val) o.selected = true;
        modeSelect.appendChild(o);
    });
    modeWrap.appendChild(modeSelect);

    const modeHint = document.createElement('span');
    modeHint.style.cssText = 'font-size:0.78em; color:var(--text-secondary); opacity:.8;';
    // Text is set per scale by syncMode() below, so the guidance always
    // describes the option actually selected rather than the feature at large.
    modeWrap.appendChild(modeHint);
    wrapper.appendChild(modeWrap);

    const rowUpdaters = [];

    // ── What the slider is showing ───────────────────────────────────────────
    // `curr` is where the thumb is; `prev` is where it was when the drag began.
    // The renderer's gradient is a move between two blocks - previous fee on
    // top, current underneath - so a preview that fed one fee to both ends would
    // draw the one thing the real digits never are: a flat fill. Holding the
    // drag's starting point at the top turns the slider into that move, and
    // letting go settles both ends together, which is what a quiet network
    // genuinely looks like.
    // Where the slider opens, and where it returns to whenever the tier changes
    // or a block lands: the two fees the device is drawing between right now.
    // Seating both from the payload rather than flattening them means the panel
    // opens on the gradient actually on the display, move and all.
    const seatFee = () => Number.isFinite(TIER_FEE) ? TIER_FEE : (BASELINE || 1);
    const seatPrevFee = () => Number.isFinite(TIER_PREV_FEE) ? TIER_PREV_FEE : seatFee();
    let currFee = seatFee();
    let prevFee = seatPrevFee();

    // The tier being colored, named as the panel names it under the digits.
    // A function, not a constant: the dropdown that decides it is in this same
    // panel, so the label has to follow it between renders.
    const TIER_LABELS = {
        fastestFee: t.fastest, halfHourFee: t.half_hour, hourFee: t.hour,
        economyFee: t.economy, minimumFee: t.minimum,
    };
    const feeTierLabel = () =>
        TIER_LABELS[currentTier()] || (t.minimum || 'Minimum');

    // The line under the digits: what this fee reads as on the selected scale.
    // Says why the digits look the way they do, which a color alone cannot.
    function readingFor(fee, mode) {
        if (mode === 'constant') return t.block_height_reading_constant || 'The fee is never consulted';
        if (mode === 'relative' && !BASELINE) {
            return t.block_height_median_pending
                || 'No 30-day median yet — falling back to the manual thresholds';
        }
        if (mode === 'manual') {
            // The band the fee has reached: the last threshold at or below it,
            // or the lowest one when it sits under them all. Sorted first, for
            // the same reason manualStops() sorts - a transposed pair of numbers
            // should not name a band the color did not come from.
            const ranked = MANUAL_FIELDS
                .map(f => ({ f, at: manualThreshold(f) }))
                .sort((a, b) => a.at - b.at);
            if (!ranked.length) return '';
            const hit = (ranked.filter(r => r.at <= fee).pop() || ranked[0]).f;
            return (MANUAL_TEXT[hit.name] || [hit.name])[0];
        }
        if (CHEAP_FLOOR && fee <= CHEAP_FLOOR && CHEAP_FLOOR < BASELINE) {
            return t.block_height_reading_floor
                || 'At the network minimum — nothing cheaper to wait for';
        }
        const ratio = fee / BASELINE;
        if (ratio <= 0) return '';
        if (Math.abs(ratio - 1) <= BAND) {
            return t.block_height_reading_ordinary || 'Ordinary — your base color';
        }
        return `${_fmtFee(Math.round(ratio * 100) / 100)}${t.block_height_reading_times || '× the median'}`;
    }

    function buildRow(themeLabel, themeKey, colorKey, colorVal, rowBg, previewBg, slotClass) {
        const row = document.createElement('div');
        row.className = 'date-color-row';
        row.style.background = rowBg;

        const label = document.createElement('div');
        label.style.cssText = 'width:100%; font-weight:600; font-size:0.95em; margin-bottom:4px; color:var(--text-primary)';
        label.textContent = themeLabel;
        row.appendChild(label);

        const pickGroup = document.createElement('div');
        pickGroup.style.cssText = 'display:flex; flex-direction:column; gap:4px;';
        const pickLabel = document.createElement('span');
        pickLabel.style.cssText = 'font-size:0.8em; color:var(--text-secondary)';
        pickLabel.textContent = t.block_height_base_color || 'Base Color';
        pickGroup.appendChild(pickLabel);
        const colorInput = createColorInput(colorVal);
        colorInput.dataset.configKey = colorKey;
        pickGroup.appendChild(colorInput);
        row.appendChild(pickGroup);
        // Registered so the slider can paint its neutral stretch in whichever of
        // the two the config page's own theme calls for.
        baseInputs[themeKey] = colorInput;

        const preview = document.createElement('div');
        preview.className = 'date-color-preview';
        preview.style.cssText = `flex:1; min-width:220px; display:flex; flex-direction:column; align-items:center; gap:2px; padding:12px 14px; border-radius:6px; background:${previewBg};`;
        if (slotClass) preview.classList.add(slotClass);

        // One sample rather than a row of scenarios: the slider is the thing
        // that varies now, so a second sample beside it would only show the same
        // fee twice. Laid out as the panel lays it out - digits, then the fee
        // label beneath them - because that pairing is the point. The label
        // color tracks the bottom of the gradient exactly as it does on the
        // device, where the two are read together.
        const cap = `font-size:0.7em; line-height:1.3; text-align:center; color:${themeKey === 'dark' ? '#c8c8d0' : '#4a4a55'};`;
        const digits = document.createElement('span');
        // background-clip:text over a vertical gradient is the browser's
        // equivalent of draw_vertical_gradient_text.
        digits.style.cssText = "font-family:'RobotoCondensed','Roboto Condensed','Arial Narrow',sans-serif; font-weight:800; font-size:2.6em; line-height:1.02; -webkit-background-clip:text; -webkit-text-fill-color:transparent; background-clip:text; color:transparent;";
        digits.textContent = sampleHeight();
        // Tagged so a new block can repaint the sample without rebuilding the
        // panel. Only the digits change with height - the gradient is a function
        // of the fee - so replacing the text is the whole repaint. Both theme
        // rows are built in this scope and share sampleHeight, so registering
        // from here resolves the same closure either time.
        digits.classList.add('bh-preview-digits');
        window._refreshBlockHeightPreview = () => {
            const next = sampleHeight();
            document.querySelectorAll('.bh-preview-digits')
                .forEach(el => { el.textContent = next; });
        };
        const feeLine = document.createElement('span');
        feeLine.style.cssText = 'font-size:0.78em; font-weight:600; line-height:1.3; text-align:center;';
        const reading = document.createElement('span');
        reading.style.cssText = cap + 'opacity:.7; margin-top:2px;';
        preview.appendChild(digits);
        preview.appendChild(feeLine);
        preview.appendChild(reading);
        row.appendChild(preview);

        function update() {
            const mode = modeSelect.value;
            const base = (colorInput.getValue ? colorInput.getValue() : colorVal) || colorVal;
            // The base color is the whole of the constant scale and the neutral
            // reading of the relative one, but says nothing in manual mode -
            // every band there has its own color - so the picker goes away.
            pickGroup.style.display = mode === 'manual' ? 'none' : 'flex';
            // null from feeColorFor means the fee reads as normal, or was never
            // consulted, so the picked color takes that end. Tone follows the
            // theme exactly as fee_to_colors tones it: on dark the top is raw and
            // the bottom lightened; on light the top is lightened and the bottom
            // deepened - except a neutral bottom, which is the anchor end and
            // renders the picked color exactly rather than an approximation.
            const isDark = themeKey === 'dark';
            const topRaw = feeColorFor(prevFee, mode);
            const botRaw = feeColorFor(currFee, mode);
            const top = topRaw === null
                ? (isDark ? base : lighten(base))
                : (isDark ? topRaw : lighten(topRaw));
            const bottom = botRaw === null
                ? (isDark ? lighten(base) : base)
                : (isDark ? lighten(botRaw) : deepen(botRaw));

            digits.textContent = sampleHeight();
            digits.style.background = `linear-gradient(180deg,${top},${bottom})`;
            digits.style.webkitBackgroundClip = 'text';
            digits.style.backgroundClip = 'text';
            feeLine.textContent = `${feeTierLabel()}: ${_fmtFee(currFee)} sat/vB`;
            feeLine.style.color = bottom;
            reading.textContent = readingFor(currFee, mode);
        }
        colorInput.addEventListener('input', () => { update(); paintTrack(); });
        rowUpdaters.push(update);
        update();

        return row;
    }

    wrapper.appendChild(buildRow(
        t.holiday_color_light_theme || 'Light Theme', 'light',
        'color_block_height_light', cfg.color_block_height_light || '#545454',
        'rgba(255,255,255,.04)', '#ffffff', 'preview-card-light'
    ));
    wrapper.appendChild(buildRow(
        t.holiday_color_dark_theme || 'Dark Theme', 'dark',
        'color_block_height_dark', cfg.color_block_height_dark || '#919191',
        'rgba(0,0,0,.04)', '#1a1a2e', 'preview-card-dark'
    ));

    // The group's own appearance - the painted slider track and the manual-band
    // tooltips - neither of which can be expressed as an inline style. Injected
    // here, before the first element that needs it.
    ensurePanelStyles();

    // ── The fee slider, driving both previews ────────────────────────────────
    // One control for both themes: it is the same fee either way, and a slider
    // per row would invite the reader to compare two different numbers.
    const sliderWrap = document.createElement('div');
    sliderWrap.style.cssText = 'display:flex; flex-direction:column; gap:5px; margin-top:14px;';

    const sliderHead = document.createElement('div');
    sliderHead.style.cssText = 'display:flex; justify-content:space-between; align-items:baseline; gap:10px; font-size:0.8em; color:var(--text-secondary);';
    const sliderLabel = document.createElement('span');
    sliderLabel.style.fontWeight = '600';
    sliderLabel.textContent = t.block_height_fee_slider || 'Try a fee';
    const sliderValue = document.createElement('span');
    sliderValue.style.cssText = 'font-variant-numeric:tabular-nums; color:var(--text-primary); font-weight:600;';
    sliderHead.appendChild(sliderLabel);
    sliderHead.appendChild(sliderValue);
    sliderWrap.appendChild(sliderHead);

    const slider = document.createElement('input');
    slider.type = 'range';
    slider.min = '0';
    slider.max = String(SLIDER_STEPS);
    slider.step = '1';
    slider.className = 'fee-scale-slider';
    slider.setAttribute('aria-label', t.block_height_fee_slider || 'Try a fee');
    // Not a setting: it asks the scale a question, it does not answer one. The
    // flag keeps its events out of unsaved-change tracking, which otherwise
    // treats any input inside the form as a reason to re-check and - on a phone,
    // where a drag emits a long run of them - to light the Save button up over a
    // fee that was never going to be saved.
    slider.dataset.previewOnly = '1';
    sliderWrap.appendChild(slider);
    sliderEl = slider;

    // The two ends and the anchor, printed under the track so the travel is
    // readable without dragging it. The middle mark is the median on the
    // relative scale and the top threshold's neighbourhood on the manual one.
    const sliderScale = document.createElement('div');
    sliderScale.style.cssText = 'display:flex; justify-content:space-between; font-size:0.7em; color:var(--text-secondary); opacity:.65; font-variant-numeric:tabular-nums;';
    const scaleMin = document.createElement('span');
    const scaleMid = document.createElement('span');
    const scaleMax = document.createElement('span');
    sliderScale.appendChild(scaleMin);
    sliderScale.appendChild(scaleMid);
    sliderScale.appendChild(scaleMax);
    sliderWrap.appendChild(sliderScale);

    const sliderHint = document.createElement('span');
    sliderHint.style.cssText = 'font-size:0.76em; color:var(--text-secondary); opacity:.8;';
    sliderHint.textContent = t.block_height_slider_hint ||
        'Drag to try a fee. The top of the digits holds the fee you started from, so the gradient shows the move — the same way the panel shows one block against the last.';
    sliderWrap.appendChild(sliderHint);

    // Where the median actually is, and how much history it rests on: the
    // color is judged against this number.
    const medianLine = document.createElement('span');
    medianLine.style.cssText = 'font-size:0.76em; color:var(--text-secondary); opacity:.8;';
    sliderWrap.appendChild(medianLine);

    wrapper.appendChild(sliderWrap);

    function syncSliderScale() {
        const range = sliderRange(modeSelect.value);
        scaleMin.textContent = `${_fmtFee(range.min)} sat/vB`;
        scaleMid.textContent = _fmtFee(range.anchor);
        scaleMax.textContent = `${_fmtFee(range.max)} sat/vB`;
        // The fee is kept and its position recomputed, not the other way round:
        // switching scale should not silently move the fee being previewed.
        slider.value = String(Math.min(SLIDER_STEPS, Math.max(0,
            positionOfFee(currFee, range))));
        sliderValue.textContent = `${_fmtFee(currFee)} sat/vB`;
        // The track is the scale, so it is repainted whenever the scale moves:
        // a new mode, a new range, or an edited threshold.
        paintTrack();
    }

    function syncMedianLine() {
        const stats = BASELINE_STATS || {};
        if (!BASELINE) {
            medianLine.textContent = t.block_height_median_pending
                || 'No 30-day median yet — falling back to the manual thresholds';
            medianLine.style.display = modeSelect.value === 'relative' ? '' : 'none';
            return;
        }
        const days = Number(stats.days) || 0;
        const window = Number(stats.window_days) || 30;
        medianLine.textContent =
            `${t.block_height_median || '30-day median'}: ${_fmtFee(BASELINE)} sat/vB`
            + ` · ${days}/${window} ${t.block_height_median_days || 'days collected'}`;
        medianLine.style.display = modeSelect.value === 'relative' ? '' : 'none';
    }

    slider.addEventListener('input', () => {
        const range = sliderRange(modeSelect.value);
        currFee = feeAtPosition(Number(slider.value), range);
        sliderValue.textContent = `${_fmtFee(currFee)} sat/vB`;
        rowUpdaters.forEach(fn => fn());
    });
    // Letting go settles the move: the fee you landed on becomes the fee the
    // next drag departs from, so both ends agree and the digits render flat -
    // which is exactly what a network that has stopped moving looks like.
    ['change', 'pointerup', 'keyup'].forEach(ev =>
        slider.addEventListener(ev, () => {
            prevFee = currFee;
            rowUpdaters.forEach(fn => fn());
        }));

    // ── Manual thresholds, shown only for that scale ─────────────────────────
    const manualWrap = document.createElement('div');
    manualWrap.style.cssText = 'display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:8px; margin-top:12px;';
    MANUAL_FIELDS.forEach(({ key, label, hex, dflt, hint }) => {
        // The whole box is the hover target - swatch, words and field alike - so
        // the explanation is there wherever the pointer lands rather than only
        // over the four words that happen to carry it.
        const box = document.createElement('div');
        box.className = 'fee-tip-host';
        box.style.cssText = 'display:flex; flex-direction:column; gap:3px;';
        const tip = document.createElement('span');
        tip.className = 'fee-tip';
        tip.textContent = hint;
        box.appendChild(tip);
        const lab = document.createElement('span');
        lab.style.cssText = 'font-size:0.78em; font-weight:600; color:var(--text-secondary); display:flex; align-items:center; gap:6px;';
        const dot = document.createElement('span');
        dot.style.cssText = `width:10px; height:10px; border-radius:2px; background:${hex}; flex:none;`;
        lab.appendChild(dot);
        lab.appendChild(document.createTextNode(label));
        const input = document.createElement('input');
        input.type = 'number';
        input.className = 'form-input';
        input.step = '0.1';
        input.min = '0';
        input.dataset.configKey = key;
        input.value = (cfg[key] !== undefined && cfg[key] !== null) ? cfg[key] : dflt;
        manualInputs[key] = input;
        box.appendChild(lab);
        box.appendChild(input);
        manualWrap.appendChild(box);
    });
    const manualHint = document.createElement('span');
    manualHint.style.cssText = 'grid-column:1/-1; font-size:0.78em; color:var(--text-secondary); opacity:.8;';
    manualHint.textContent = t.fee_manual_hint ||
        'Each value is the fee, in sat/vB, at which that color takes over. The preview above follows whatever you type here.';
    manualWrap.appendChild(manualHint);
    wrapper.appendChild(manualWrap);

    // Typing a threshold recolors the sample immediately - manualStops() reads
    // the fields, not the saved config - and re-frames the slider, whose travel
    // is scaled to the bands being defined.
    Object.values(manualInputs).forEach(input => {
        input.addEventListener('input', () => {
            syncSliderScale();
            rowUpdaters.forEach(fn => fn());
        });
    });

    function syncMode() {
        const mode = modeSelect.value;
        manualWrap.style.display = mode === 'manual' ? 'grid' : 'none';
        modeHint.textContent = MODE_HINTS[mode] || '';
        // A scale change moves the ends of the track without moving the fee, so
        // both previews keep showing the same number under the new rules - which
        // is the comparison the dropdown is there to make.
        syncSliderScale();
        syncMedianLine();
        rowUpdaters.forEach(fn => fn());
    }
    modeSelect.addEventListener('change', syncMode);
    syncMode();

    // Refreshes without rebuilding the panel, which would discard color edits
    // the user has made but not yet saved.
    //
    // Plain call: repunctuate. That is a number_format change - the sample
    // height, the slider readout and the fee figures all regroup, nothing else
    // moves.
    //
    // `{reseat: true}`: the scale itself has changed under the panel - a
    // different fee tier was picked, or a block landed and brought new fees and
    // possibly a new median with it. The tier is re-read and both ends of the
    // gradient are put back on the fees that tier is now between.
    window._refreshBlockHeightPreview = (opts) => {
        if (opts && opts.reseat) {
            readTier();
            currFee = seatFee();
            prevFee = seatPrevFee();
        }
        syncSliderScale();
        syncMedianLine();
        rowUpdaters.forEach(fn => fn());
    };

    return wrapper;
}

function createColorSelect(value) {
    const container = document.createElement('div');
    container.className = 'color-select-container';
    
    const selectButton = document.createElement('div');
    selectButton.className = 'form-select color-select-trigger';
    selectButton.style.cursor = 'pointer';
    selectButton.style.userSelect = 'none';
    selectButton.style.display = 'flex';
    selectButton.style.alignItems = 'center';
    selectButton.style.gap = '8px';
    
    const dropdownList = document.createElement('div');
    dropdownList.className = 'color-select-options';
    dropdownList.style.display = 'none';
    dropdownList.style.position = 'absolute';
    dropdownList.style.top = '100%';
    dropdownList.style.left = '0';
    dropdownList.style.right = '0';
    dropdownList.style.backgroundColor = '#fff';
    dropdownList.style.border = '1px solid #ddd';
    dropdownList.style.borderRadius = '4px';
    dropdownList.style.boxShadow = '0 2px 8px rgba(0,0,0,0.1)';
    dropdownList.style.zIndex = '1000';
    dropdownList.style.maxHeight = '300px';
    dropdownList.style.overflowY = 'auto';
    
    container.style.position = 'relative';
    
    let currentOption = colorOptions.find(opt => opt.value === value) || colorOptions[0];
    
    // Set initial button content
    function updateButtonDisplay(option) {
        if (option) {
            const colorDot = document.createElement('div');
            colorDot.style.width = '16px';
            colorDot.style.height = '16px';
            colorDot.style.borderRadius = '50%';
            colorDot.style.backgroundColor = option.preview_color;
            colorDot.style.border = '1px solid #ccc';
            colorDot.style.flexShrink = '0';
            
            const label = document.createElement('span');
            label.textContent = option.label;
            
            selectButton.innerHTML = '';
            selectButton.appendChild(colorDot);
            selectButton.appendChild(label);
        }
    }
    
    updateButtonDisplay(currentOption);
    
    const colorsByCategory = {};
    colorOptions.forEach(option => {
        if (!colorsByCategory[option.category]) {
            colorsByCategory[option.category] = [];
        }
        colorsByCategory[option.category].push(option);
    });
    
    Object.keys(colorsByCategory).forEach(category => {
        const categoryHeader = document.createElement('div');
        categoryHeader.className = 'color-category-header';
        categoryHeader.textContent = category;
        categoryHeader.style.padding = '8px 12px';
        categoryHeader.style.fontWeight = 'bold';
        categoryHeader.style.fontSize = '0.9em';
        categoryHeader.style.color = '#666';
        categoryHeader.style.backgroundColor = '#f5f5f5';
        categoryHeader.style.borderBottom = '1px solid #eee';
        dropdownList.appendChild(categoryHeader);
        
        colorsByCategory[category].forEach(option => {
            const optionDiv = document.createElement('div');
            optionDiv.className = 'color-select-option';
            optionDiv.style.cursor = 'pointer';
            optionDiv.style.padding = '8px 12px';
            optionDiv.style.display = 'flex';
            optionDiv.style.alignItems = 'center';
            optionDiv.style.gap = '8px';
            optionDiv.style.borderBottom = '1px solid var(--border-color)';
            optionDiv.setAttribute('data-value', option.value);
            
            const colorDot = document.createElement('div');
            colorDot.style.width = '16px';
            colorDot.style.height = '16px';
            colorDot.style.borderRadius = '50%';
            colorDot.style.backgroundColor = option.preview_color;
            colorDot.style.border = '1px solid #ccc';
            colorDot.style.flexShrink = '0';
            
            const label = document.createElement('span');
            label.textContent = option.label;
            
            optionDiv.appendChild(colorDot);
            optionDiv.appendChild(label);
            
            if (option.value === value) {
                optionDiv.classList.add('selected');
                optionDiv.style.backgroundColor = '#e3f2fd';
            }
            
            // Add hover effect
            optionDiv.addEventListener('mouseenter', function() {
                if (!this.classList.contains('selected')) {
                    this.style.backgroundColor = '#f5f5f5';
                }
            });
            
            optionDiv.addEventListener('mouseleave', function() {
                if (!this.classList.contains('selected')) {
                    this.style.backgroundColor = '';
                }
            });
            
            optionDiv.addEventListener('click', function(e) {
                e.stopPropagation();
                
                dropdownList.querySelectorAll('.color-select-option').forEach(opt => {
                    opt.classList.remove('selected');
                    opt.style.backgroundColor = '';
                });
                
                optionDiv.classList.add('selected');
                optionDiv.style.backgroundColor = '#e3f2fd';
                
                updateButtonDisplay(option);
                
                hiddenInput.value = option.value;
                currentOption = option;
                
                dropdownList.style.display = 'none';
                container.classList.remove('open');
                
                // Trigger change event
                const event = new Event('change', { bubbles: true });
                hiddenInput.dispatchEvent(event);
            });
            
            dropdownList.appendChild(optionDiv);
        });
    });
    
    const hiddenInput = document.createElement('input');
    hiddenInput.type = 'hidden';
    hiddenInput.value = value || (colorOptions[0] ? colorOptions[0].value : '');
    
    selectButton.addEventListener('click', function(e) {
        e.stopPropagation();
        
        const isOpen = dropdownList.style.display === 'block';
        
        // Close all other dropdowns
        document.querySelectorAll('.color-select-options').forEach(dropdown => {
            if (dropdown !== dropdownList) {
                dropdown.style.display = 'none';
                dropdown.parentNode.classList.remove('open');
            }
        });
        
        if (isOpen) {
            dropdownList.style.display = 'none';
            container.classList.remove('open');
        } else {
            dropdownList.style.display = 'block';
            container.classList.add('open');
        }
    });
    
    document.addEventListener('click', function() {
        dropdownList.style.display = 'none';
        container.classList.remove('open');
    });
    
    container.appendChild(selectButton);
    container.appendChild(dropdownList);
    container.appendChild(hiddenInput);
    
    // Add getValue method for form collection
    container.getValue = () => hiddenInput.value;
    
    return container;
}

function _checkRebootWindowConflict(input) {
    const rw = window._rebootWindow;
    const existing = input.parentNode?.querySelector('.reboot-window-warning');
    if (!rw || !input.value) {
        if (existing) existing.remove();
        input.classList.remove('input-invalid');
        _invalidInputs.delete(input);
        _updateFormValidity();
        return;
    }
    const [h, m] = input.value.split(':').map(Number);
    const candidate  = h * 60 + m;
    const reboot     = rw.hour * 60 + rw.minute;
    const blockStart = (reboot - 120 + 1440) % 1440;
    const blockEnd   = (reboot + 15) % 1440;
    const inWindow   = blockStart <= blockEnd
        ? candidate >= blockStart && candidate < blockEnd
        : candidate >= blockStart || candidate < blockEnd;
    if (inWindow) {
        const fmt = n => `${String(Math.floor(n/60)).padStart(2,'0')}:${String(n%60).padStart(2,'0')}`;
        const msg = (window.translations?.reboot_window_conflict
            || 'Conflicts with OS auto-reboot window ({start}–{end})')
            .replace('{start}', fmt(blockStart))
            .replace('{end}',   fmt(blockEnd));
        if (!existing) {
            const w = document.createElement('div');
            w.className = 'reboot-window-warning';
            w.style.cssText = 'color:#dc3545;font-size:12px;margin-top:4px;';
            w.textContent = msg;
            input.parentNode.appendChild(w);
        } else {
            existing.textContent = msg;
        }
        input.classList.add('input-invalid');
        _invalidInputs.add(input);
    } else {
        if (existing) existing.remove();
        input.classList.remove('input-invalid');
        _invalidInputs.delete(input);
    }
    _updateFormValidity();
}

function createBooleanSwitch(value) {
    const container = document.createElement('div');
    container.className = 'boolean-switch';
    
    // Ensure value is properly converted to boolean
    const boolValue = typeof value === 'string' ? (value.toLowerCase() === 'true' || value === '1') : Boolean(value);
    
    const switchEl = document.createElement('div');
    switchEl.className = `switch ${boolValue ? 'active' : ''}`;
    
    const thumb = document.createElement('div');
    thumb.className = 'switch-thumb';
    switchEl.appendChild(thumb);
    
    const label = document.createElement('span');
    label.textContent = boolValue ? (window.translations?.enabled || 'Enabled') : (window.translations?.disabled || 'Disabled');
    
    switchEl.addEventListener('click', () => {
        const isActive = switchEl.classList.toggle('active');
        label.textContent = isActive ? (window.translations?.enabled || 'Enabled') : (window.translations?.disabled || 'Disabled');
    });
    
    container.appendChild(switchEl);
    container.appendChild(label);
    
    container.getValue = () => {
        return switchEl.classList.contains('active');
    };
    
    // Add setter for value (useful for programmatic updates)
    container.setValue = (newValue) => {
        const boolValue = Boolean(newValue);
        if (boolValue) {
            switchEl.classList.add('active');
        } else {
            switchEl.classList.remove('active');
        }
        label.textContent = boolValue ? (window.translations?.enabled || 'Enabled') : (window.translations?.disabled || 'Disabled');
    };
    
    return container;
}

function createToggleGroup(options, value) {
    const container = document.createElement('div');
    container.className = 'toggle-group';

    options.forEach(option => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `toggle-option ${value === option.value ? 'active' : ''}`;

        // Tooltip from _tk key (looked up in current translations)
        const tooltipText = option._tk ? (window.translations?.[option._tk] || '') : '';
        if (tooltipText) button.title = tooltipText;

        if (option.icon) {
            const iconImg = document.createElement('img');
            iconImg.src = option.icon;
            iconImg.alt = option.label;

            button.appendChild(iconImg);
            button.appendChild(document.createTextNode(option.label));
        } else {
            button.textContent = option.label;
        }
        
        button.addEventListener('click', () => {
            container.querySelectorAll('.toggle-option').forEach(btn => 
                btn.classList.remove('active'));
            button.classList.add('active');
        });
        
        container.appendChild(button);
    });
    
    // Add getter for value
    container.getValue = () => {
        const active = container.querySelector('.toggle-option.active');
        const index = Array.from(container.children).indexOf(active);
        return options[index]?.value;
    };

    // Programmatic counterpart, so code can drive a toggle the way a click
    // would. Returns false for an unknown value rather than clearing the
    // selection, which would leave getValue() returning undefined.
    container.setValue = (v) => {
        const index = options.findIndex(o => o.value === v);
        if (index < 0) return false;
        Array.from(container.children).forEach((btn, i) =>
            btn.classList.toggle('active', i === index));
        return true;
    };

    return container;
}

function createTagsInput(values, placeholder) {
    const container = document.createElement('div');
    container.className = 'tags-input';
    
    values.forEach(value => addTag(container, value));
    
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'tag-input';
    input.placeholder = placeholder || 'Add item...';
    
    // Handle keyboard events
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ',') {
            e.preventDefault();
            const value = input.value.trim();
            if (value) {
                addTag(container, value);
                input.value = '';
                // Trigger change event to notify form system
                container.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
        // Handle backspace to remove last tag when input is empty
        else if (e.key === 'Backspace' && input.value === '') {
            const tags = container.querySelectorAll('.tag');
            if (tags.length > 0) {
                tags[tags.length - 1].remove();
                container.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
    });
    
    // Handle mobile keyboard events - different approach for mobile "Go", "Done", "Next" buttons
    input.addEventListener('keyup', (e) => {
        // Mobile keyboards might use different key codes
        if (e.key === 'Enter' || e.keyCode === 13) {
            e.preventDefault();
            const value = input.value.trim();
            if (value) {
                addTag(container, value);
                input.value = '';
                container.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
    });
    
    // Auto-add tag when user types comma or semicolon (good for mobile)
    input.addEventListener('input', (e) => {
        const {value} = input;
        if (value.includes(',') || value.includes(';')) {
            const parts = value.split(/[,;]+/);
            const lastPart = parts.pop(); // Keep the last part in input
            
            parts.forEach(part => {
                const trimmed = part.trim();
                if (trimmed) {
                    addTag(container, trimmed);
                }
            });
            
            input.value = lastPart.trim();
            if (parts.length > 0) {
                container.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
    });
    
    // Handle blur event (when user clicks outside)
    input.addEventListener('blur', (e) => {
        const value = input.value.trim();
        if (value) {
            addTag(container, value);
            input.value = '';
            container.dispatchEvent(new Event('change', { bubbles: true }));
        }
    });
    
    // Handle paste events
    input.addEventListener('paste', (e) => {
        e.preventDefault();
        const pastedText = (e.clipboardData || window.clipboardData).getData('text');
        const items = pastedText.split(/[,\n\r]+/).map(item => item.trim()).filter(item => item);
        
        items.forEach(item => {
            if (item) {
                addTag(container, item);
            }
        });
        
        if (items.length > 0) {
            container.dispatchEvent(new Event('change', { bubbles: true }));
        }
    });
    
    container.appendChild(input);
    
    const addButton = document.createElement('button');
    addButton.type = 'button';
    addButton.className = 'tag-add-button';
    addButton.title = (window.translations && window.translations.add_tag) || 'Add tag';
    addButton.disabled = true;
    const addIcon = document.createElement('span');
    addIcon.className = 'tag-add-icon';
    addIcon.setAttribute('aria-hidden', 'true');
    addButton.appendChild(addIcon);

    input.addEventListener('input', () => {
        addButton.disabled = !input.value.trim();
    });

    addButton.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const value = input.value.trim();
        if (value) {
            addTag(container, value);
            input.value = '';
            addButton.disabled = true;
            container.dispatchEvent(new Event('change', { bubbles: true }));
            input.focus(); // Keep focus on input for continuous adding
        }
    });
    
    container.appendChild(addButton);
    
    // Add getter for value (used by form system)
    container.getValue = () => {
        return Array.from(container.querySelectorAll('.tag'))
            .map(tag => tag.textContent.replace('×', '').trim())
            .filter(tag => tag); // Remove empty strings
    };
    
    Object.defineProperty(container, 'value', {
        get: () => container.getValue(),
        set: (newValues) => {
            // Clear existing tags
            container.querySelectorAll('.tag').forEach(tag => tag.remove());
            if (Array.isArray(newValues)) {
                newValues.forEach(value => addTag(container, value));
            }
        }
    });
    
    container.addEventListener = function(event, handler) {
        container.addEventListener(event, handler);
    };
    
    return container;
}

function addTag(container, value) {
    // Case-insensitive duplicate check against existing tags in the input
    const valueLower = value.toLowerCase();
    const existingTags = Array.from(container.querySelectorAll('.tag'))
        .map(tag => tag.textContent.replace('×', '').trim());

    if (existingTags.some(t => t.toLowerCase() === valueLower)) {
        return; // Don't add duplicate tags
    }

    // Also check against API tags (read-only pills rendered outside this input)
    if (container.dataset.apiTags) {
        try {
            const apiTags = JSON.parse(container.dataset.apiTags);
            if (apiTags.some(t => t.toLowerCase() === valueLower)) {
                return; // Already exists as an API tag
            }
        } catch (e) { /* ignore */ }
    }
    
    const tag = document.createElement('div');
    tag.className = 'tag';
    // `value` is user-entered. append() with a string creates a text node, so
    // it is never parsed as HTML.
    tag.append(value + ' ');
    const tagRemoveBtn = document.createElement('button');
    tagRemoveBtn.type = 'button';
    tagRemoveBtn.className = 'tag-remove';
    tagRemoveBtn.textContent = '×';
    tag.appendChild(tagRemoveBtn);
    
    tag.querySelector('.tag-remove').addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        tag.remove();
        // Trigger change event when tag is removed
        container.dispatchEvent(new Event('change', { bubbles: true }));
    });
    
    const input = container.querySelector('.tag-input');
    container.insertBefore(tag, input);
}

// A standing note for an instance the user has not marked as their own. The
// privacy warning modal is shown once, when monitoring is first set up; this
// stays visible, because the consequence is ongoing: lookups there are spaced
// apart and taken a few per block on purpose, so a balance settles over
// several blocks rather than within one.
function _appendPublicInstanceNote(container) {
    if (typeof _isPublicMempool !== 'function' || !_isPublicMempool()) return;
    const t = window.translations || {};
    const note = document.createElement('div');
    note.className = 'wallet-public-instance-note';
    note.textContent = t.wallet_public_instance_note
        || 'This Mempool instance is not marked as your own, so address lookups are '
         + 'spread out and spaced apart to keep them from being read as one wallet. '
         + 'Balances stay accurate but take several blocks to settle after a payment.';
    container.appendChild(note);
}

// ── Address tables (wallets, miners, block rewards) ────────────────────────

function _tableCell(content, style) {
    const cell = document.createElement('td');
    Object.assign(cell.style, { padding: '8px', border: '1px solid var(--border-subtle)' }, style);
    cell.append(content);
    return cell;
}

function _tableInput(className, value, placeholder, style) {
    const input = document.createElement('input');
    input.type = 'text';
    input.className = className;
    input.value = value || '';
    input.placeholder = placeholder;
    Object.assign(input.style, { width: '100%' }, style);
    return input;
}

/** A centered figure, such as a balance or a hashrate. */
function _tableFigure(className, color) {
    const figure = document.createElement('span');
    figure.className = className;
    Object.assign(figure.style, {
        fontFamily: 'var(--font-mono)', fontSize: '0.9em', fontWeight: 'bold', color,
    });
    return figure;
}

/** The cell with the button that removes its row. `onRemoved` runs after that. */
function _removeRowCell(row, className, title, onRemoved) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = className;
    button.innerHTML = '<img src="/static/icons/delete.svg" alt="Delete" class="table-delete-icon" />';
    button.title = title || 'Remove';
    Object.assign(button.style, {
        background: 'none', border: 'none', padding: '4px', color: 'white', cursor: 'pointer',
        borderRadius: '4px', transition: 'color 0.2s, background-color 0.2s',
    });
    button.addEventListener('mouseenter', () => { button.style.backgroundColor = 'rgba(220, 53, 69, 0.8)'; });
    button.addEventListener('mouseleave', () => { button.style.backgroundColor = 'transparent'; });
    button.addEventListener('click', (e) => {
        e.preventDefault();
        const container = row.closest('[data-config-key]') || row.closest('table').parentElement;
        row.remove();
        _updateFormValidity();
        container._updateTableVisibility?.();
        onRemoved?.();
        container.dispatchEvent(new Event('change', { bubbles: true }));
    });
    return _tableCell(button, { textAlign: 'center' });
}

/** [{address, comment}] of the rows that have an address. */
function _readAddressRows(tbody, prefix) {
    return [...tbody.querySelectorAll('tr')].map(row => ({
        address: row.querySelector(`.${prefix}-address-input`).value.trim(),
        comment: row.querySelector(`.${prefix}-comment-input`).value.trim(),
    })).filter(entry => entry.address);
}

/** Let the form read the rows of a table. */
function _bindAddressRows(container, read) {
    container.getValue = read;
    Object.defineProperty(container, 'value', { get: read });
}

function createWalletTableInput(values, field) {
    const container = document.createElement('div');
    container.className = 'wallet-table-container';
    
    const table = document.createElement('table');
    table.className = 'wallet-table';
    table.style.width = '100%';
    table.style.borderCollapse = 'collapse';
    table.style.marginBottom = '15px';
    
    const thead = document.createElement('thead');
    const headerRow = document.createElement('tr');
    
    const addressHeader = document.createElement('th');
    addressHeader.textContent = window.translations?.wallet_table_address || 'Address/XPUB/ZPUB';
    addressHeader.style.padding = '10px';
    addressHeader.style.border = '1px solid var(--border-subtle)';
    addressHeader.style.backgroundColor = '#2a2d3e';
    addressHeader.style.color = '#ffffff';
    addressHeader.style.width = '35%';
    
    const commentHeader = document.createElement('th');
    commentHeader.innerHTML = (window.translations?.wallet_table_comment || 'Comment/Label').replace('/', '/<br>');
    commentHeader.style.padding = '10px';
    commentHeader.style.border = '1px solid var(--border-subtle)';
    commentHeader.style.backgroundColor = '#2a2d3e';
    commentHeader.style.color = '#ffffff';
    commentHeader.style.width = '35%';
    
    const balanceHeader = document.createElement('th');
    balanceHeader.style.padding = '10px';
    balanceHeader.style.border = '1px solid var(--border-subtle)';
    balanceHeader.style.backgroundColor = '#2a2d3e';
    balanceHeader.style.color = '#ffffff';
    balanceHeader.style.width = '20%';
    balanceHeader.style.textAlign = 'center';

    const balanceHeaderInner = document.createElement('div');
    balanceHeaderInner.style.cssText = 'display:flex; align-items:center; justify-content:center; gap:6px;';

    const balanceHeaderLabel = document.createElement('span');
    balanceHeaderLabel.textContent = window.translations?.wallet_table_balance || 'Balance (BTC)';

    const balanceVisibilityBtn = document.createElement('button');
    balanceVisibilityBtn.type = 'button';
    balanceVisibilityBtn.className = 'wallet-balance-visibility-toggle';
    balanceVisibilityBtn.style.cssText = 'background:none; border:none; padding:2px; margin:0; cursor:pointer; display:flex; align-items:center; border-radius:4px;';
    const balanceVisibilityIcon = _createMaskIcon(
        window._walletBalancesHidden ? '/static/icons/visibility_off.svg' : '/static/icons/visibility.svg'
    );
    balanceVisibilityIcon.title = window._walletBalancesHidden
        ? (window.translations?.show_balances || 'Show balances')
        : (window.translations?.hide_balances || 'Hide balances');
    balanceVisibilityBtn.appendChild(balanceVisibilityIcon);
    balanceVisibilityBtn.addEventListener('click', () => _toggleWalletBalanceVisibility(balanceVisibilityIcon));

    balanceHeaderInner.appendChild(balanceHeaderLabel);
    balanceHeaderInner.appendChild(balanceVisibilityBtn);
    balanceHeader.appendChild(balanceHeaderInner);

    const actionsHeader = document.createElement('th');
    actionsHeader.textContent = '';
    actionsHeader.style.padding = '10px';
    actionsHeader.style.border = '1px solid var(--border-subtle)';
    actionsHeader.style.backgroundColor = '#2a2d3e';
    actionsHeader.style.color = '#ffffff';
    actionsHeader.style.width = '10%';
    
    headerRow.appendChild(addressHeader);
    headerRow.appendChild(commentHeader);
    headerRow.appendChild(balanceHeader);
    headerRow.appendChild(actionsHeader);
    thead.appendChild(headerRow);
    table.appendChild(thead);
    
    const tbody = document.createElement('tbody');
    table.appendChild(tbody);
    
    values.forEach(entry => addWalletTableRow(tbody, entry));
    
    function updateTableVisibility() {
        const hasRows = tbody.querySelectorAll('tr').length > 0;
        table.style.display = hasRows ? 'table' : 'none';
    }
    
    // Store reference for row removal callback
    container._updateTableVisibility = updateTableVisibility;
    
    updateTableVisibility();
    
    container.appendChild(table);
    
    const addButton = document.createElement('button');
    addButton.type = 'button';
    addButton.className = 'btn btn-outline-primary wallet-add-btn';
    addButton.textContent = window.translations?.wallet_table_add || 'Add Wallet';
    
    addButton.addEventListener('click', async (e) => {
        e.preventDefault();
        // Privacy gate: warn when adding wallet addresses with public mempool
        if (_isPublicMempool()) {
            const accepted = await _showPrivacyWarning();
            if (!accepted) return;
        }
        addWalletTableRow(tbody, { address: '', comment: '', balance: 0 });
        updateTableVisibility();
        container.dispatchEvent(new Event('change', { bubbles: true }));
    });

    // Force a fresh scan, keeping the configured keys
    const rescanButton = document.createElement('button');
    rescanButton.type = 'button';
    rescanButton.className = 'btn btn-outline-primary wallet-rescan-btn';
    rescanButton.textContent = window.translations?.wallet_rescan || 'Re-scan Wallets';
    rescanButton.title = window.translations?.wallet_rescan_hint
        || 'Ask the network again for every watched address, ignoring what was cached.';

    rescanButton.addEventListener('click', async (e) => {
        e.preventDefault();
        const t = window.translations || {};
        // Only rows holding a key get scanned, so only those get an indicator.
        const rows = Array.from(tbody.querySelectorAll('tr')).filter(row => {
            const input = row.querySelector('.wallet-address-input');
            return input && input.value.trim();
        });
        if (!rows.length) return;

        // A scan against an instance that is not the user's own is paced, so
        // it runs for minutes rather than seconds. Saying so before it starts
        // is the difference between a slow control and a broken-looking one.
        if (_isPublicMempool()) {
            const ok = await showConfirmModal({
                title: t.wallet_rescan || 'Re-scan Wallets',
                message: t.wallet_rescan_public_confirm
                    || 'This Mempool instance is not marked as your own, so every address is '
                     + 'looked up slowly and spaced apart to keep the set from being read as '
                     + 'one wallet. A full re-scan will take several minutes. Continue?',
                confirmText: t.wallet_rescan_start || 'Re-scan',
                cancelText: t.cancel || 'Cancel'
            });
            if (!ok) return;
        }

        rescanButton.disabled = true;
        try {
            const resp = await fetch('/api/wallet/rescan', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });
            const result = await resp.json().catch(() => ({}));
            if (resp.ok && result.started) {
                // The scan reports its own progress per key over the socket.
                // Marking the rows here covers the gap before the first event,
                // which against a paced instance is not a short one.
                rows.forEach(row => {
                    if (typeof _beginWalletRowScan === 'function') {
                        _beginWalletRowScan(row);
                    }
                });
                showNotification(t.wallet_rescan_started || 'Re-scan started', 'success');
            } else if (resp.status === 409) {
                showNotification(t.wallet_rescan_busy || 'A wallet scan is already running', 'info');
            } else {
                showNotification(result.message || t.wallet_rescan_failed || 'Could not start re-scan', 'error');
            }
        } catch (err) {
            showNotification(t.wallet_rescan_failed || 'Could not start re-scan', 'error');
        } finally {
            // Re-enabled straight away rather than on completion: the button
            // only starts a scan, and the backend refuses a second one while
            // the first is running, so it cannot be used to pile them up.
            rescanButton.disabled = false;
        }
    });

    const clearCacheButton = document.createElement('button');
    clearCacheButton.type = 'button';
    clearCacheButton.className = 'btn btn-outline-primary wallet-clear-cache-btn';
    clearCacheButton.textContent = window.translations?.clear_wallet_cache || 'Clear Wallet Data';
    clearCacheButton.addEventListener('click', async (e) => {
        e.preventDefault();
        const t = window.translations || {};
        const ok = await showConfirmModal({
            title: t.clear_wallet_cache || 'Clear Wallet Data',
            message: t.clear_wallet_cache_confirm || 'This will permanently delete all cached wallet data and remove all configured wallet addresses. Continue?',
            confirmText: t.delete || 'Delete',
            cancelText: t.cancel || 'Cancel',
            danger: true
        });
        if (!ok) return;
        try {
            const resp = await fetch('/api/clear_wallet_cache', { method: 'POST', headers: { 'Content-Type': 'application/json' } });
            const result = await resp.json();
            if (result.success) {
                // Suppress incoming wallet socket updates while clearing
                window._suppressWalletUpdates = true;
                try {
                    tbody.innerHTML = '';
                    updateTableVisibility();
                    if (currentConfig) currentConfig.wallet_balance_addresses_with_comments = [];
                    if (!await postConfig({ wallet_balance_addresses_with_comments: [] })) return;
                    // Clear again in case a socket event repopulated rows during save
                    tbody.innerHTML = '';
                    updateTableVisibility();
                    // Drop the cached balance too. Removing a single row already
                    // does this; without it here, clearing *everything* leaves the
                    // preview showing the last fetched total and its fiat value,
                    // and nothing corrects it — wallet socket updates are
                    // suppressed for the next few seconds precisely so they cannot
                    // repopulate the table.
                    window._previewData.wallet = null;
                    if (window._refreshWalletPreview) window._refreshWalletPreview(null);
                    showNotification(t.clear_wallet_cache_success || 'Wallet data cleared successfully', 'success');
                    _markClean();
                } finally {
                    // Re-enable wallet updates once the backend has settled.
                    // Released in a finally because the flag silences every
                    // wallet update there is: a throw above would otherwise
                    // leave the table and the preview frozen until a reload.
                    setTimeout(() => { window._suppressWalletUpdates = false; }, 3000);
                }
            } else {
                showNotification(result.message || 'Failed to clear wallet data', 'error');
            }
        } catch (err) {
            showNotification('Failed to clear wallet data', 'error');
        }
    });

    const buttonContainer = document.createElement('div');
    buttonContainer.style.display = 'flex';
    buttonContainer.style.gap = '10px';
    buttonContainer.appendChild(addButton);
    buttonContainer.appendChild(rescanButton);
    buttonContainer.appendChild(clearCacheButton);
    container.appendChild(buttonContainer);
    
    _bindAddressRows(container, () => _readAddressRows(tbody, 'wallet').map(
        entry => ({ ...entry, type: detectAddressType(entry.address) })));

    _appendPublicInstanceNote(container);

    return container;
}

function addWalletTableRow(tbody, entry) {
    const t = window.translations || {};
    const row = document.createElement('tr');
    const changed = () => tbody.parentElement.parentElement.dispatchEvent(new Event('change', { bubbles: true }));
    const style = { border: 'none', padding: '5px' };

    const addressInput = _tableInput('form-control wallet-address-input', entry.address,
        t.wallet_table_placeholder_address || 'Enter BTC address, XPUB or ZPUB', style);
    addressInput.addEventListener('input', () => {
        _validateInput(addressInput, _isValidBtcAddressOrXpub, true);
        changed();
    });
    _trimOnBlur(addressInput);

    const commentInput = _tableInput('form-control wallet-comment-input', entry.comment,
        t.wallet_table_placeholder_comment || 'Enter description or label', style);
    commentInput.addEventListener('input', changed);

    const balance = _tableFigure('wallet-balance-display', 'var(--accent)');
    _setWalletBalanceText(balance, (entry.cached_balance || 0).toFixed(8));

    row.append(
        _tableCell(addressInput), _tableCell(commentInput), _tableCell(balance, { textAlign: 'center' }),
        _removeRowCell(row, 'wallet-remove-icon', t.wallet_table_remove, () => {
            // The balance preview is of the address list as it was at the last
            // fetch: without this it would keep showing the old total.
            window._previewData.wallet = null;
            window._refreshWalletPreview?.(null);
        }));
    if (addressInput.value) _validateInput(addressInput, _isValidBtcAddressOrXpub, true);
    _addAddressMaskOverlay(addressInput);
    tbody.appendChild(row);
}

function detectAddressType(address) {
    if (!address) return 'address';
    
    const trimmed = address.trim();
    if (trimmed.startsWith('xpub')) return 'xpub';
    if (trimmed.startsWith('zpub')) return 'zpub';
    if (trimmed.startsWith('ypub')) return 'ypub';
    return 'address';
}

function createBitaxeTableInput(values, field) {
    const container = document.createElement('div');
    container.className = 'bitaxe-table-container';
    
    const table = document.createElement('table');
    table.className = 'wallet-table'; // Reuse wallet table styling
    table.style.width = '100%';
    table.style.borderCollapse = 'collapse';
    table.style.marginBottom = '15px';
    
    const thead = document.createElement('thead');
    const headerRow = document.createElement('tr');
    
    const addressHeader = document.createElement('th');
    addressHeader.textContent = window.translations?.bitaxe_table_address || 'IP Address';
    addressHeader.style.padding = '10px';
    addressHeader.style.border = '1px solid var(--border-subtle)';
    addressHeader.style.backgroundColor = '#2a2d3e';
    addressHeader.style.color = '#ffffff';
    addressHeader.style.width = '28%';

    const linkHeader = document.createElement('th');
    linkHeader.textContent = '';
    linkHeader.style.padding = '10px';
    linkHeader.style.border = '1px solid var(--border-subtle)';
    linkHeader.style.backgroundColor = '#2a2d3e';
    linkHeader.style.width = '4%';

    const commentHeader = document.createElement('th');
    commentHeader.innerHTML = (window.translations?.bitaxe_table_comment || 'Comment/Label').replace('/', '/<br>');
    commentHeader.style.padding = '10px';
    commentHeader.style.border = '1px solid var(--border-subtle)';
    commentHeader.style.backgroundColor = '#2a2d3e';
    commentHeader.style.color = '#ffffff';
    commentHeader.style.width = '22%';

    const hashrateHeader = document.createElement('th');
    hashrateHeader.className = 'bitaxe-hashrate-header';
    hashrateHeader.textContent = window.translations?.bitaxe_table_hashrate || 'Hashrate';
    hashrateHeader.style.padding = '10px';
    hashrateHeader.style.border = '1px solid var(--border-subtle)';
    hashrateHeader.style.backgroundColor = '#2a2d3e';
    hashrateHeader.style.color = '#ffffff';
    hashrateHeader.style.width = '20%';
    hashrateHeader.style.textAlign = 'center';

    const bestDiffHeader = document.createElement('th');
    bestDiffHeader.textContent = window.translations?.bitaxe_table_best_diff || 'Best Difficulty';
    bestDiffHeader.style.padding = '10px';
    bestDiffHeader.style.border = '1px solid var(--border-subtle)';
    bestDiffHeader.style.backgroundColor = '#2a2d3e';
    bestDiffHeader.style.color = '#ffffff';
    bestDiffHeader.style.width = '18%';
    bestDiffHeader.style.textAlign = 'center';

    const actionsHeader = document.createElement('th');
    actionsHeader.textContent = '';
    actionsHeader.style.padding = '10px';
    actionsHeader.style.border = '1px solid var(--border-subtle)';
    actionsHeader.style.backgroundColor = '#2a2d3e';
    actionsHeader.style.color = '#ffffff';
    actionsHeader.style.width = '8%';

    headerRow.appendChild(addressHeader);
    headerRow.appendChild(linkHeader);
    headerRow.appendChild(commentHeader);
    headerRow.appendChild(hashrateHeader);
    headerRow.appendChild(bestDiffHeader);
    headerRow.appendChild(actionsHeader);
    thead.appendChild(headerRow);
    table.appendChild(thead);
    
    const tbody = document.createElement('tbody');
    table.appendChild(tbody);
    
    values.forEach(entry => addBitaxeTableRow(tbody, entry));
    
    function updateTableVisibility() {
        const hasRows = tbody.querySelectorAll('tr').length > 0;
        table.style.display = hasRows ? 'table' : 'none';
    }
    
    // Store reference for row removal callback
    container._updateTableVisibility = updateTableVisibility;
    
    updateTableVisibility();
    
    container.appendChild(table);
    
    const addButton = document.createElement('button');
    addButton.type = 'button';
    addButton.className = 'btn btn-outline-primary bitaxe-add-btn';
    addButton.textContent = window.translations?.bitaxe_table_add || 'Add Miner';
    
    addButton.addEventListener('click', (e) => {
        e.preventDefault();
        addBitaxeTableRow(tbody, { address: '', comment: '' });
        updateTableVisibility();
        container.dispatchEvent(new Event('change', { bubbles: true }));
    });
    
    const buttonContainer = document.createElement('div');
    buttonContainer.appendChild(addButton);
    container.appendChild(buttonContainer);
    
    _bindAddressRows(container, () => _readAddressRows(tbody, 'bitaxe'));

    return container;
}

function addBitaxeTableRow(tbody, entry) {
    const row = document.createElement('tr');
    const centered = { textAlign: 'center' };
    const addressInput = _tableInput('bitaxe-address-input', entry.address,
        window.translations?.bitaxe_table_placeholder_address || 'Enter IP address (e.g., 192.168.1.100)',
        { fontSize: '0.9em' });
    const commentInput = _tableInput('bitaxe-comment-input', entry.comment,
        'Miner name/description', { fontSize: '0.9em' });

    // Opens the miner's own page in a new tab.
    const link = document.createElement('a');
    link.className = 'bitaxe-open-link';
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.style.display = 'inline-flex';
    const linkIcon = _createMaskIcon('/static/icons/open.svg');
    linkIcon.classList.add('bitaxe-open-link-icon');
    linkIcon.title = 'Open';
    link.appendChild(linkIcon);
    const showLink = (ip) => {
        if (ip) link.href = `http://${sanitizeHost(ip)}`;
        else link.removeAttribute('href');
        link.style.opacity = ip ? '1' : '0.3';
        link.style.pointerEvents = ip ? 'auto' : 'none';
    };

    const hashrate = _tableFigure('bitaxe-hashrate-display', 'var(--text-muted)');
    const bestDiff = _tableFigure('bitaxe-best-diff-display', 'var(--text-muted)');
    const showFigures = (text) => {
        for (const figure of [hashrate, bestDiff]) {
            figure.textContent = text;
            figure.style.color = 'var(--text-muted)';
        }
    };
    const fetchFigures = (ip) => {
        showFigures('...');
        fetchBitaxeMinerInfo(ip, bestDiff, hashrate);
    };

    let debounce = null;
    addressInput.addEventListener('input', () => {
        const ip = addressInput.value.trim();
        showLink(ip);
        _validateInput(addressInput, _RE_IPV4, true);
        clearTimeout(debounce);
        if (!ip) showFigures('-');
        else if (_RE_IPV4.test(ip)) debounce = setTimeout(() => fetchFigures(ip), 1000);
    });
    _trimOnBlur(addressInput);
    showLink(entry.address);
    if (entry.address) fetchFigures(entry.address);
    else showFigures('-');

    row.append(
        _tableCell(addressInput), _tableCell(link, { textAlign: 'center', verticalAlign: 'middle' }),
        _tableCell(commentInput), _tableCell(hashrate, centered), _tableCell(bestDiff, centered),
        _removeRowCell(row, 'bitaxe-remove-icon', window.translations?.bitaxe_table_remove, () => {
            // The preview is of the miner list as it was at the last fetch.
            window._previewData.bitaxe = null;
            window._refreshBitaxePreview?.(null);
        }));
    if (addressInput.value) _validateInput(addressInput, _RE_IPV4, true);
    tbody.appendChild(row);
}

function createBlockRewardTableInput(values, field) {
    const container = document.createElement('div');
    container.className = 'block-reward-table-container';
    
    const table = document.createElement('table');
    table.className = 'wallet-table'; // Reuse wallet table styling
    table.style.width = '100%';
    table.style.borderCollapse = 'collapse';
    table.style.marginBottom = '15px';
    
    const thead = document.createElement('thead');
    const headerRow = document.createElement('tr');
    
    const addressHeader = document.createElement('th');
    addressHeader.textContent = window.translations?.block_reward_table_address || 'BTC Address';
    addressHeader.style.padding = '10px';
    addressHeader.style.border = '1px solid var(--border-subtle)';
    addressHeader.style.backgroundColor = '#2a2d3e';
    addressHeader.style.color = '#ffffff';
    addressHeader.style.width = '40%';
    
    const commentHeader = document.createElement('th');
    commentHeader.innerHTML = (window.translations?.block_reward_table_comment || 'Comment/Label').replace('/', '/<br>');
    commentHeader.style.padding = '10px';
    commentHeader.style.border = '1px solid var(--border-subtle)';
    commentHeader.style.backgroundColor = '#2a2d3e';
    commentHeader.style.color = '#ffffff';
    commentHeader.style.width = '30%';
    
    const foundBlocksHeader = document.createElement('th');
    foundBlocksHeader.textContent = window.translations?.block_reward_table_found_blocks || 'Found Blocks';
    foundBlocksHeader.style.padding = '10px';
    foundBlocksHeader.style.border = '1px solid var(--border-subtle)';
    foundBlocksHeader.style.backgroundColor = '#2a2d3e';
    foundBlocksHeader.style.color = '#ffffff';
    foundBlocksHeader.style.width = '20%';
    foundBlocksHeader.style.textAlign = 'center';
    
    const actionsHeader = document.createElement('th');
    actionsHeader.textContent = '';
    actionsHeader.style.padding = '10px';
    actionsHeader.style.border = '1px solid var(--border-subtle)';
    actionsHeader.style.backgroundColor = '#2a2d3e';
    actionsHeader.style.color = '#ffffff';
    actionsHeader.style.width = '10%';
    
    headerRow.appendChild(addressHeader);
    headerRow.appendChild(commentHeader);
    headerRow.appendChild(foundBlocksHeader);
    headerRow.appendChild(actionsHeader);
    thead.appendChild(headerRow);
    
    const tbody = document.createElement('tbody');
    
    values.forEach(entry => {
        addBlockRewardTableRow(tbody, entry);
    });
    
    function updateTableVisibility() {
        const hasRows = tbody.querySelectorAll('tr').length > 0;
        table.style.display = hasRows ? 'table' : 'none';
    }
    
    // Store reference for row removal callback
    container._updateTableVisibility = updateTableVisibility;
    
    updateTableVisibility();
    
    table.appendChild(thead);
    table.appendChild(tbody);
    
    const addButton = document.createElement('button');
    addButton.type = 'button';
    addButton.className = 'btn btn-outline-success block-reward-add-btn';
    addButton.textContent = window.translations?.block_reward_table_add || 'Add Address';
    addButton.style.marginRight = '10px';

    addButton.addEventListener('click', async () => {
        // Privacy gate: warn when adding addresses with public mempool
        if (_isPublicMempool()) {
            const accepted = await _showPrivacyWarning();
            if (!accepted) return;
        }
        addBlockRewardTableRow(tbody, { address: '', comment: '' });
        updateTableVisibility();
    });
    
    const clearRewardButton = document.createElement('button');
    clearRewardButton.type = 'button';
    clearRewardButton.className = 'btn btn-outline-primary wallet-clear-cache-btn';
    clearRewardButton.textContent = window.translations?.clear_block_reward_data || 'Clear Block Reward Data';
    clearRewardButton.addEventListener('click', async (e) => {
        e.preventDefault();
        const t = window.translations || {};
        const ok = await showConfirmModal({
            title: t.clear_block_reward_data || 'Clear Block Reward Data',
            message: t.clear_block_reward_data_confirm || 'This will remove all configured block reward monitoring addresses. Continue?',
            confirmText: t.delete || 'Delete',
            cancelText: t.cancel || 'Cancel',
            danger: true
        });
        if (!ok) return;
        tbody.innerHTML = '';
        updateTableVisibility();
        if (currentConfig) currentConfig.block_reward_addresses_table = [];
        if (!await postConfig({ block_reward_addresses_table: [] })) return;
        showNotification(t.clear_block_reward_data_success || 'Block reward data cleared successfully', 'success');
        _markClean();
    });

    container.appendChild(table);
    const buttonContainer = document.createElement('div');
    buttonContainer.style.display = 'flex';
    buttonContainer.style.gap = '10px';
    buttonContainer.appendChild(addButton);
    buttonContainer.appendChild(clearRewardButton);
    container.appendChild(buttonContainer);

    _bindAddressRows(container, () => _readAddressRows(tbody, 'block-reward').map(
        ({ address, comment }) => ({ address, comment: comment || 'Block Reward Address' })));

    return container;
}

function addBlockRewardTableRow(tbody, entry) {
    const t = window.translations || {};
    const row = document.createElement('tr');
    const style = {
        padding: '5px', border: 'none', background: 'transparent',
        color: 'var(--text-primary)', fontSize: '14px',
    };
    const addressInput = _tableInput('block-reward-address-input', entry.address,
        t.block_reward_table_placeholder_address || 'Enter BTC address (e.g., bc1q...)', style);
    const commentInput = _tableInput('block-reward-comment-input', entry.comment, 'Optional comment', style);

    const foundBlocks = _tableCell('-', {
        textAlign: 'center', color: 'var(--accent)', fontFamily: 'var(--font-mono)', fontWeight: 'bold',
    });
    const showFoundBlocks = (address) => {
        foundBlocks.dataset.address = address;
        foundBlocks.textContent = address ? '...' : '-';
        if (address) fetchFoundBlocksCount(address, foundBlocks);
    };
    showFoundBlocks(entry.address || '');

    addressInput.addEventListener('input', () => {
        _validateInput(addressInput, _isValidBtcAddress, true);
        showFoundBlocks(addressInput.value.trim());
    });
    _trimOnBlur(addressInput);

    row.append(
        _tableCell(addressInput), _tableCell(commentInput), foundBlocks,
        _removeRowCell(row, 'block-reward-remove-icon', t.block_reward_table_remove));
    if (addressInput.value) _validateInput(addressInput, _isValidBtcAddress, true);
    _addAddressMaskOverlay(addressInput);
    tbody.appendChild(row);
}

async function fetchFoundBlocksCount(address, cell) {
    try {
        const response = await fetch(`/api/block-rewards/${encodeURIComponent(address)}/found-blocks`);
        if (response.ok) {
            const data = await response.json();
            cell.textContent = data.found_blocks || '0';
            cell.style.color = 'var(--accent)';
        } else {
            cell.textContent = 'Error';
            cell.style.color = '#ff6b6b';
        }
    } catch (error) {
        console.error('Error fetching found blocks count:', error);
        cell.textContent = 'Error';
        cell.style.color = '#ff6b6b';
    }
}

function formatBitaxeDifficulty(value) {
    if (!value || value === 0) return '-';
    if (value >= 1e12) return `${(value / 1e12).toFixed(2)}T`;
    if (value >= 1e9) return `${(value / 1e9).toFixed(2)}G`;
    if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
    if (value >= 1e3) return `${(value / 1e3).toFixed(2)}k`;
    return `${Math.round(value)}`;
}

function formatBitaxeHashrate(ghs) {
    if (!ghs || ghs === 0) return '-';
    if (ghs >= 1000) return `${(ghs / 1000).toFixed(2)} TH/s`;
    if (ghs >= 1)    return `${ghs.toFixed(2)} GH/s`;
    return `${(ghs * 1000).toFixed(2)} MH/s`;
}

async function fetchBitaxeMinerInfo(ip, bestDiffCell, hashrateCell) {
    const show = (bestDiff, hashrate, color) => {
        bestDiffCell.textContent = bestDiff;
        hashrateCell.textContent = hashrate;
        bestDiffCell.style.color = hashrateCell.style.color = color;
    };
    try {
        const response = await fetch(`/api/bitaxe/${encodeURIComponent(ip)}/best-diff`);
        if (!response.ok) {
            show('Error', 'Error', '#ff6b6b');
            return;
        }
        const data = await response.json();
        if (data.online) {
            show(formatBitaxeDifficulty(data.best_diff), formatBitaxeHashrate(data.hashrate_avg_ghs), 'var(--accent)');
        } else {
            show('Offline', 'Offline', '#ff6b6b');
        }
    } catch (error) {
        console.error('Error fetching Bitaxe miner info:', error);
        show('Error', 'Error', '#ff6b6b');
    }
}

function createMemeManagementInterface(field) {
    const container = document.createElement('div');
    container.className = 'meme-management-container';
    
    const uploadSection = document.createElement('div');
    uploadSection.className = 'form-group';
    uploadSection.style.marginBottom = '30px';
    
    const uploadLabel = document.createElement('label');
    uploadLabel.className = 'form-label';
    uploadLabel.textContent = window.translations?.upload_new_meme || 'Upload New Meme';
    uploadSection.appendChild(uploadLabel);
    
    const uploadArea = document.createElement('div');
    uploadArea.className = 'upload-area';
    uploadArea.id = 'upload-area';
    uploadArea.innerHTML = `
        <input type="file" id="file-input" accept="image/*" multiple style="display: none;">
        <div class="upload-placeholder">
            <img src="/static/icons/add_meme.svg" alt="Add Meme" class="upload-icon" style="width: 2rem; height: 2rem; margin-bottom: 10px;" />
            <p>${window.translations?.upload_placeholder || 'Click to select image(s) or drag & drop'}</p>
            <p style="font-size: 0.8rem; color: var(--accent);">${window.translations?.upload_formats || 'Supported: PNG, JPG, JPEG, GIF, WebP (Multiple files allowed)'}</p>
        </div>
    `;
    
    const uploadProgress = document.createElement('div');
    uploadProgress.id = 'upload-progress';
    uploadProgress.style.display = 'none';
    uploadProgress.style.marginTop = '10px';
    uploadProgress.innerHTML = `
        <div style="background: var(--bg-input); border-radius: 10px; overflow: hidden;">
            <div id="progress-bar" style="height: 8px; background: #F7931A; width: 100%; transform: scaleX(0); transform-origin: left; transition: transform 0.3s;"></div>
        </div>
        <p id="upload-status" style="margin-top: 5px; font-size: 0.9rem;"></p>
    `;
    
    uploadSection.appendChild(uploadArea);
    uploadSection.appendChild(uploadProgress);
    
    const memesSection = document.createElement('div');
    memesSection.className = 'form-group';
    
    const memesLabel = document.createElement('label');
    memesLabel.className = 'form-label';
    memesLabel.innerHTML = `${window.translations?.current_memes || 'Current Memes'} <span id="meme-image-count" style="color: var(--text-secondary); font-weight: 400;"></span>`;
    memesSection.appendChild(memesLabel);

    const searchInput = document.createElement('input');
    searchInput.type = 'text';
    searchInput.className = 'form-input';
    searchInput.id = 'meme-search-input';
    searchInput.placeholder = window.translations?.search_memes || 'Search by tag or filename...';
    searchInput.style.cssText = 'margin-bottom: 10px; font-size: 0.85rem;';
    let memeSearchTimeout = null;
    searchInput.addEventListener('input', () => {
        clearTimeout(memeSearchTimeout);
        memeSearchTimeout = setTimeout(() => {
            const term = searchInput.value.trim();
            loadMemes(term);
        }, 350);
    });
    memesSection.appendChild(searchInput);

    // Untagged memes are invisible to holiday and tag matching - they appear in
    // the ordinary rotation and nowhere else. This is how you find them in a
    // library of thousands in order to tag them by hand.
    const untaggedRow = document.createElement('label');
    untaggedRow.className = 'meme-untagged-filter';

    const untaggedBox = document.createElement('input');
    untaggedBox.type = 'checkbox';
    untaggedBox.id = 'meme-untagged-only';
    untaggedBox.checked = window.memeUntaggedOnly === true;
    untaggedBox.addEventListener('change', () => {
        window.memeUntaggedOnly = untaggedBox.checked;
        loadMemes(searchInput.value.trim());
    });

    const untaggedText = document.createElement('span');
    untaggedText.textContent = window.translations?.memes_untagged_only
        || 'Only memes without tags';

    untaggedRow.append(untaggedBox, untaggedText);
    memesSection.appendChild(untaggedRow);
    
    const memesList = document.createElement('div');
    memesList.id = 'memes-list';
    memesList.style.display = 'grid';
    memesList.style.gridTemplateColumns = 'repeat(auto-fill, minmax(100px, 1fr))';
    memesList.style.gap = '10px';
    memesList.style.marginTop = '10px';

    // Wrap in scrollable container so user can scroll past the section
    const memesScrollContainer = document.createElement('div');
    memesScrollContainer.className = 'memes-scroll-container';
    memesScrollContainer.appendChild(memesList);
    memesSection.appendChild(memesScrollContainer);

    container.appendChild(uploadSection);
    container.appendChild(memesSection);

    // Initialize the meme management functionality
    setTimeout(() => {
        setupModals();
        setupUpload();
        loadMemes();
    }, 100);
    
    // Return a dummy getValue function since this isn't a form input
    container.getValue = () => null;
    
    return container;
}

