// Stored images: the memes and the OPSec covers.
// Part 6 of the settings page. Load order matters: these run as classic
// scripts sharing one global scope.

window.memeFilenameSet = new Set();   // the names that the meme grid has shown

const MEDIA_UPLOAD = {
    memes: {
        idPrefix: '',                 // of the upload area and the delete dialog
        modalPrefix: 'meme',
        uploadUrl: '/api/upload-meme',
        downloadPrefix: '/api/download-meme/',
        deletePrefix: '/api/delete-meme/',
        thumbPrefix: '/api/thumb/',
        urlPrefix: '/static/memes/',
        renameUrl: '/api/rename-meme',
        listUrl: '/api/memes',
        listKey: 'memes',
        countId: 'meme-image-count',
        gridId: 'memes-list',
        scrollClass: 'memes-scroll-container',
        texts: {
            upload: ['upload_new_meme', 'Upload New Meme'],
            stored: ['current_memes', 'Current Memes'],
            empty: ['no_memes_uploaded', 'No memes uploaded yet'],
            preview: ['meme_preview', 'Meme Preview'],
            deleteFailed: ['meme_delete_failed', 'Failed to delete meme'],
            renamed: ['meme_renamed_successfully', 'Meme renamed successfully'],
            renameFailed: ['meme_rename_failed', 'Failed to rename meme'],
        },
        createTile: image => _createMemeTile(image),
        open: (name, url) => openMemeModal(name, url, currentModalMeme?.tags, currentModalMeme?.apiTags),
        current: () => currentModalMeme,
        isTaken: name => window.memeFilenameSet.has(name),
        onStored: name => window.memeFilenameSet.add(name),
        onDeleted: name => window.memeFilenameSet.delete(name),
    },
    opsec: {
        idPrefix: 'opsec-',
        modalPrefix: 'opsec',
        uploadUrl: '/api/upload-opsec',
        downloadPrefix: '/api/download-opsec/',
        deletePrefix: '/api/delete-opsec/',
        thumbPrefix: '/api/opsec-thumb/',
        urlPrefix: '/static/opsec/',
        renameUrl: '/api/rename-opsec',
        listUrl: '/api/opsec-images',
        listKey: 'images',
        countId: 'opsec-image-count',
        gridId: 'opsec-images-list',
        scrollClass: 'opsec-scroll-container',
        texts: {
            upload: ['upload_opsec_image', 'Upload OPSec Cover Image'],
            stored: ['current_opsec_images', 'Current OPSec Images'],
            empty: ['no_opsec_images', 'No OPSec images uploaded yet'],
            preview: ['opsec_image_preview', 'OPSec Image Preview'],
            deleteFailed: ['opsec_image_delete_failed', 'Failed to delete OPSec image'],
            renamed: ['opsec_image_renamed_successfully', 'OPSec image renamed successfully'],
            renameFailed: ['opsec_image_rename_failed', 'Failed to rename OPSec image'],
        },
        createTile: image => _createOpsecTile(image),
        open: (name, url) => openOpsecModal(name, url),
        current: () => currentModalOpsec,
        isTaken: () => false,
        onStored: () => {},
        onDeleted: () => {},
    },
};

function _mediaText(kind, name) {
    const [key, fallback] = MEDIA_UPLOAD[kind].texts[name];
    return window.translations?.[key] || fallback;
}

/** The grid's image for a stored file and the tile around it, if it is loaded. */
function _findTile(kind, filename) {
    const img = document.querySelector(
        `#${MEDIA_UPLOAD[kind].gridId} img[data-filename="${CSS.escape(filename)}"]`);
    return { img, tile: img?.closest('.meme-thumbnail') };
}

function _tileButtons(kind, filename) {
    return [
        buildActionButton('download', window.translations?.download_meme || 'Download', '',
            () => downloadImage(kind, filename)),
        buildActionButton('delete', window.translations?.delete_meme || 'Delete', 'delete',
            () => askDeleteImage(kind, filename)),
    ];
}

async function fetchStoredFilenames(kind) {
    const response = await fetch(`/api/media-filenames/${kind}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    return data.filenames || [];
}

async function findUploadedDuplicates(kind, filenames) {
    const response = await fetch(`/api/media-duplicates/${kind}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filenames }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    return data.duplicates || [];
}

function suggestFreeName(filename, taken) {
    const dot = filename.lastIndexOf('.');
    const base = dot > 0 ? filename.slice(0, dot) : filename;
    const ext = dot > 0 ? filename.slice(dot) : '';
    let counter = 1;
    while (taken.has(`${base}_${counter}${ext}`)) counter++;
    return `${base}_${counter}${ext}`;
}

const COMPARE_W = 160;
const COMPARE_H = 120;

// A picked file is decoded and painted rather than given a blob: URL, so
// nothing derived from the file picker is ever assigned to an element URL.
function drawFilePreview(canvas, file) {
    const ratio = window.devicePixelRatio || 1;
    canvas.width = COMPARE_W * ratio;
    canvas.height = COMPARE_H * ratio;
    createImageBitmap(file).then((bitmap) => {
        const scale = Math.min(COMPARE_W / bitmap.width, COMPARE_H / bitmap.height);
        const w = bitmap.width * scale;
        const h = bitmap.height * scale;
        const ctx = canvas.getContext('2d');
        ctx.scale(ratio, ratio);
        ctx.drawImage(bitmap, (COMPARE_W - w) / 2, (COMPARE_H - h) / 2, w, h);
        bitmap.close();
    }).catch((error) => console.warn('Could not preview', file.name, error));
}

// source is { url } for a stored image (a server-side name passed through
// assetUrl), { file } for a picked file, or null when there is nothing to show.
function buildComparePane(labelText, source, caption) {
    const pane = document.createElement('figure');
    pane.style.cssText = 'flex: 1; min-width: 0; margin: 0; text-align: center;';

    const label = document.createElement('div');
    label.style.cssText = 'font-size: 0.8rem; font-weight: 600; margin-bottom: 4px; color: var(--text-secondary, #6a6a78);';
    label.textContent = labelText;

    let visual;
    if (source && source.url) {
        visual = document.createElement('img');
        visual.src = source.url;
        visual.alt = caption || labelText;
        visual.loading = 'lazy';
        visual.style.objectFit = 'contain';
    } else {
        visual = document.createElement('canvas');
        visual.setAttribute('role', 'img');
        visual.setAttribute('aria-label', caption || labelText);
        if (source && source.file) drawFilePreview(visual, source.file);
    }
    visual.style.cssText += `display: inline-block; width: 100%; max-width: ${COMPARE_W}px; aspect-ratio: ${COMPARE_W} / ${COMPARE_H}; height: auto; border-radius: 6px; border: 1px solid var(--border-color, #ddd); background: var(--bg-secondary, transparent);`;

    pane.append(label, visual);
    if (caption) {
        const text = document.createElement('figcaption');
        text.style.cssText = 'font-size: 0.75rem; margin-top: 4px; overflow-wrap: anywhere;';
        text.textContent = caption;
        pane.appendChild(text);
    }
    return pane;
}

function buildCompareRow(existingSource, existingCaption, newSource, newCaption) {
    const t = window.translations || {};
    const row = document.createElement('div');
    row.style.cssText = 'display: flex; gap: 12px; align-items: flex-start;';
    row.append(
        buildComparePane(t.upload_compare_existing || 'Already stored', existingSource, existingCaption),
        buildComparePane(t.upload_compare_new || 'New file', newSource, newCaption),
    );
    return row;
}

// Resolves to the name to upload the file under, or null to skip it.
function showNameConflictDialog(file, existingSource, suggestedName, taken) {
    const t = window.translations || {};
    const dot = suggestedName.lastIndexOf('.');
    const extension = dot > 0 ? suggestedName.slice(dot) : '';

    return new Promise((resolve) => {
        const modal = document.createElement('div');
        modal.className = 'modal';
        modal.style.display = 'flex';

        const content = document.createElement('div');
        content.className = 'modal-content';
        content.style.maxWidth = '440px';

        const heading = document.createElement('h3');
        heading.textContent = t.upload_conflict_title || 'File name already exists';

        const info = document.createElement('p');
        info.style.cssText = 'margin-bottom: 12px; color: var(--text-secondary, #6a6a78); overflow-wrap: anywhere;';
        const nameEl = document.createElement('strong');
        nameEl.textContent = file.name;
        info.append(
            (t.rename_conflict_info || 'A file named') + ' ',
            nameEl,
            ' ' + (t.rename_conflict_exists || 'already exists.')
        );

        const compare = buildCompareRow(existingSource, null, { file }, null);
        compare.style.marginBottom = '14px';

        const label = document.createElement('label');
        label.style.cssText = 'display: block; margin-bottom: 5px; font-weight: 600;';
        label.textContent = t.rename_new_name || 'New name (without extension):';

        const input = document.createElement('input');
        input.type = 'text';
        input.className = 'form-input';
        input.value = dot > 0 ? suggestedName.slice(0, dot) : suggestedName;
        input.style.marginBottom = '5px';

        const warning = document.createElement('p');
        warning.style.cssText = 'font-size: 0.85rem; color: #e53e3e; margin-bottom: 5px; display: none;';
        warning.textContent = t.rename_name_in_use || 'This name is already in use. Please choose a different name.';

        const extNote = document.createElement('p');
        extNote.style.cssText = 'font-size: 0.85rem; color: #F7931A; margin-bottom: 15px;';
        extNote.textContent = (t.rename_extension_preserved || 'Extension {ext} will be preserved')
            .replace('{ext}', extension);

        const buttons = document.createElement('div');
        buttons.className = 'confirm-modal-buttons';
        const skipBtn = document.createElement('button');
        skipBtn.className = 'confirm-modal-btn cancel';
        skipBtn.textContent = t.upload_conflict_skip || 'Skip file';
        const confirmBtn = document.createElement('button');
        confirmBtn.className = 'confirm-modal-btn confirm';
        confirmBtn.textContent = t.upload_conflict_upload || 'Upload with this name';
        buttons.append(skipBtn, confirmBtn);

        content.append(heading, info, compare, label, input, warning, extNote, buttons);
        modal.appendChild(content);
        document.body.appendChild(modal);

        const candidate = () => input.value.trim() + extension;
        const validate = () => {
            const conflict = taken.has(candidate());
            warning.style.display = conflict ? 'block' : 'none';
            confirmBtn.disabled = conflict || !input.value.trim();
            confirmBtn.style.opacity = confirmBtn.disabled ? '0.5' : '';
            confirmBtn.style.cursor = confirmBtn.disabled ? 'not-allowed' : '';
        };
        const finish = (result) => {
            modal.remove();
            resolve(result);
        };

        input.addEventListener('input', validate);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') confirmBtn.click();
            else if (e.key === 'Escape') skipBtn.click();
        });
        confirmBtn.addEventListener('click', () => { if (!confirmBtn.disabled) finish(candidate()); });
        skipBtn.addEventListener('click', () => finish(null));

        validate();
        input.focus();
        input.select();
    });
}

// Lists each uploaded copy next to the image it duplicates and deletes the
// ones left ticked. Resolves once the dialog is closed.
function showDuplicateReview(kind, duplicates, localFiles) {
    const cfg = MEDIA_UPLOAD[kind];
    const t = window.translations || {};

    return new Promise((resolve) => {
        const modal = document.createElement('div');
        modal.className = 'modal';
        modal.style.display = 'flex';

        const content = document.createElement('div');
        content.className = 'modal-content';
        content.style.maxWidth = '520px';

        const heading = document.createElement('h3');
        heading.textContent = t.upload_duplicates_title || 'Duplicates found';

        const intro = document.createElement('p');
        intro.style.cssText = 'margin-bottom: 10px; color: var(--text-secondary, #6a6a78);';
        intro.textContent = t.upload_duplicates_intro
            || 'These uploaded files are identical to images that were already stored. Select the copies to delete.';

        const list = document.createElement('div');
        list.style.cssText = 'max-height: 55vh; overflow-y: auto; margin-bottom: 14px;';

        const rows = duplicates.map((dup) => {
            const item = document.createElement('label');
            item.style.cssText = 'display: flex; gap: 10px; align-items: center; padding: 10px 0; border-top: 1px solid var(--border-color, #e2e2e8); cursor: pointer;';

            const box = document.createElement('input');
            box.type = 'checkbox';
            box.checked = true;
            box.style.flexShrink = '0';

            const file = localFiles.get(dup.filename);
            const original = dup.matches[0];
            const extra = dup.matches.length - 1;
            const compare = buildCompareRow(
                { url: assetUrl(cfg.thumbPrefix, original) },
                extra > 0 ? `${original} (+${extra})` : original,
                file ? { file } : { url: assetUrl(cfg.thumbPrefix, dup.filename) },
                dup.filename
            );
            compare.style.flex = '1';

            item.append(box, compare);
            list.appendChild(item);
            return { box, filename: dup.filename };
        });

        const buttons = document.createElement('div');
        buttons.className = 'confirm-modal-buttons';
        const keepBtn = document.createElement('button');
        keepBtn.className = 'confirm-modal-btn cancel';
        keepBtn.textContent = t.upload_duplicates_keep || 'Keep all';
        const deleteBtn = document.createElement('button');
        deleteBtn.className = 'confirm-modal-btn danger';
        buttons.append(keepBtn, deleteBtn);

        content.append(heading, intro, list, buttons);
        modal.appendChild(content);
        document.body.appendChild(modal);

        const selected = () => rows.filter(r => r.box.checked).map(r => r.filename);
        const updateDeleteButton = () => {
            const count = selected().length;
            deleteBtn.textContent = (t.upload_duplicates_delete || 'Delete selected ({count})').replace('{count}', count);
            deleteBtn.disabled = count === 0;
        };
        rows.forEach(r => r.box.addEventListener('change', updateDeleteButton));
        updateDeleteButton();

        const finish = () => {
            modal.remove();
            resolve();
        };

        keepBtn.addEventListener('click', finish);
        deleteBtn.addEventListener('click', async () => {
            keepBtn.disabled = true;
            deleteBtn.disabled = true;
            let deleted = 0;
            let failed = 0;
            for (const name of selected()) {
                try {
                    const response = await fetch(assetUrl(cfg.deletePrefix, name), { method: 'DELETE' });
                    const result = await response.json();
                    if (result.success) {
                        deleted++;
                        cfg.onDeleted(name);
                        _adjustImageCount(cfg.countId, -1);
                    } else {
                        failed++;
                        console.error(`Failed to delete ${name}:`, result.message);
                    }
                } catch (error) {
                    failed++;
                    console.error(`Error deleting ${name}:`, error);
                }
            }
            if (deleted > 0) {
                loadImageGrid(kind);
                showNotification((t.upload_duplicates_deleted || '{count} duplicate(s) deleted').replace('{count}', deleted), 'success');
            }
            if (failed > 0) {
                showNotification((t.upload_duplicates_delete_failed || 'Could not delete {count} file(s)').replace('{count}', failed), 'error');
            }
            finish();
        });
    });
}

/** The files to upload under free names, asking about each name already taken. */
async function _settleNames(files, storedNames, cfg) {
    const taken = new Set(storedNames);
    const queue = [];
    for (const file of files) {
        let name = file.name;
        if (taken.has(name)) {
            // The thumbnail URL is built from the server's own copy of the name;
            // a clash with an earlier file of this batch has no thumbnail yet.
            const storedMatch = storedNames.find(n => n === file.name);
            const existingSource = storedMatch ? { url: assetUrl(cfg.thumbPrefix, storedMatch) } : null;
            name = await showNameConflictDialog(
                file, existingSource, suggestFreeName(file.name, taken), taken);
            if (name === null) continue;
        }
        taken.add(name);
        queue.push(name === file.name ? file : new File([file], name, { type: file.type }));
    }
    return { queue, skipped: files.length - queue.length };
}

/** Upload one file. Returns the name it was stored under, or null if it failed. */
async function _uploadImage(url, file) {
    const formData = new FormData();
    formData.append('file', file);
    try {
        const result = await (await fetch(url, { method: 'POST', body: formData })).json();
        if (result.success) return result.filename;
        console.error(`Failed to upload ${file.name}:`, result.message);
    } catch (error) {
        console.error(`Error uploading ${file.name}:`, error);
    }
    return null;
}

// Name conflicts are settled before uploading, while the user still has the
// file in hand. Content duplicates need a hash of every stored image, which is
// slow on a Pi, so the files are uploaded first and duplicates are offered for
// deletion afterwards.
async function uploadImageBatch(kind, files) {
    const cfg = MEDIA_UPLOAD[kind];
    const t = window.translations || {};
    const progressDiv = document.getElementById(`${cfg.idPrefix}upload-progress`);
    const progressBar = document.getElementById(`${cfg.idPrefix}progress-bar`);
    const statusText = document.getElementById(`${cfg.idPrefix}upload-status`);
    const setStatus = (text) => {
        if (!statusText) return;
        statusText.textContent = text;
        statusText.style.color = '#F7931A';
    };
    const setProgress = (fraction) => {
        if (progressBar) progressBar.style.transform = `scaleX(${fraction})`;
    };

    if (!files || files.length === 0) return;
    const imageFiles = files.filter(f => f.type.startsWith('image/'));
    if (imageFiles.length === 0) {
        showNotification(t.upload_images_only || 'Please select image files only', 'error');
        return;
    }

    if (progressDiv) progressDiv.style.display = 'block';
    setProgress(0);
    setStatus(t.upload_checking_names || 'Checking file names...');

    const storedNames = await fetchStoredFilenames(kind).catch(error => {
        // The server never overwrites a stored file, so uploading without the
        // check only loses the chance to pick a name; clashes get a _1 suffix.
        console.warn('Could not load stored file names:', error);
        return [];
    });
    const { queue, skipped } = await _settleNames(imageFiles, storedNames, cfg);

    // Keyed by the name the server stored each file under, which can differ
    // from the requested one after sanitising.
    const stored = new Map();
    for (let i = 0; i < queue.length; i++) {
        const file = queue[i];
        setStatus((t.upload_uploading_progress || 'Uploading {current}/{total}: {filename}...')
            .replace('{current}', i + 1).replace('{total}', queue.length).replace('{filename}', file.name));
        setProgress(i / queue.length);

        const storedName = await _uploadImage(cfg.uploadUrl, file);
        if (storedName) {
            stored.set(storedName, file);
            cfg.onStored(storedName);
            _adjustImageCount(cfg.countId, +1);
        }
    }
    const failed = queue.length - stored.size;
    setProgress(1);

    let duplicates = [];
    if (stored.size > 0) {
        loadImageGrid(kind);
        setStatus(t.upload_checking_duplicates || 'Checking for duplicates...');
        duplicates = await findUploadedDuplicates(kind, [...stored.keys()]).catch(error => {
            console.warn('Duplicate check failed:', error);
            return [];
        });
    }

    if (statusText) _renderUploadSummary(statusText, stored.size, failed, skipped);
    if (stored.size > 0) {
        showNotification((t.upload_success_notification || 'Successfully uploaded {count} file(s)').replace('{count}', stored.size), 'success');
    }
    if (failed > 0) {
        showNotification((t.upload_fail_notification || 'Failed to upload {count} file(s)').replace('{count}', failed), 'error');
    }
    setTimeout(() => { if (progressDiv) progressDiv.style.display = 'none'; }, 4000);

    if (duplicates.length > 0) {
        await showDuplicateReview(kind, duplicates, stored);
    }
}

// Nudge the '(n)' beside a gallery heading. It is otherwise only written when
// a page of results loads, so a change made in place has to move it by hand.
function _adjustImageCount(labelId, delta) {
    const label = document.getElementById(labelId);
    const n = parseInt((label?.textContent || '').replace(/\D/g, ''), 10);
    if (!label || !Number.isFinite(n)) return;
    const next = Math.max(0, n + delta);
    label.textContent = `(${typeof _fmtNum === 'function' ? _fmtNum(next) : next})`;
}

// The line under an upload's progress bar: one entry per outcome, each led by
// its Material icon in the entry's own color. Shared by the meme and OPSec
// uploads. The icons are masks filled with currentColor, so they follow the
// text color in both themes instead of being whatever an emoji font draws.
function _renderUploadSummary(statusEl, uploaded, failed, skipped) {
    const t = window.translations || {};
    const entries = [
        [uploaded, 'check', '#38a169', t.upload_count_uploaded || '{count} uploaded'],
        [failed,   'error', '#e53e3e', t.upload_count_failed || '{count} failed'],
        [skipped,  'copy',  'var(--text-secondary)', t.upload_count_skipped || '{count} skipped'],
    ];
    statusEl.textContent = '';
    statusEl.style.color = '';
    entries.filter(([count]) => count > 0).forEach(([count, icon, color, text], i) => {
        if (i > 0) statusEl.append(' | ');
        const entry = document.createElement('span');
        entry.style.cssText = `color:${color};white-space:nowrap;`;
        const mark = document.createElement('span');
        mark.setAttribute('aria-hidden', 'true');
        mark.style.cssText = 'display:inline-block;width:1em;height:1em;margin-right:4px;vertical-align:-0.15em;'
            + 'background-color:currentColor;'
            + `-webkit-mask:url('/static/icons/${icon}.svg') center/contain no-repeat;`
            + `mask:url('/static/icons/${icon}.svg') center/contain no-repeat;`;
        entry.append(mark, text.replace('{count}', count));
        statusEl.append(entry);
    });
}

// The thumbnail disappears the moment the delete is confirmed - that is the
// confirmation, so success raises no toast. It is hidden rather than removed
// until the server answers, so a failed delete can put it back exactly where
// it was, with an error toast saying why.
async function deleteImage(kind, filename) {
    const cfg = MEDIA_UPLOAD[kind];
    const { tile } = _findTile(kind, filename);
    if (tile) tile.style.display = 'none';
    // The count beside the heading falls with the thumbnail, not after the
    // round trip, and goes back up if the delete fails.
    _adjustImageCount(cfg.countId, -1);

    const error = await _mediaRequest(assetUrl(cfg.deletePrefix, filename), { method: 'DELETE' },
                                      _mediaText(kind, 'deleteFailed'));
    if (error) {
        if (tile) tile.style.display = '';
        _adjustImageCount(cfg.countId, +1);
        showNotification(error, 'error');
        return;
    }

    cfg.onDeleted(filename);
    tile?.remove();
    const grid = document.getElementById(cfg.gridId);
    // A sentinel in the grid means that there are more pages to load.
    if (grid && !grid.querySelector('.meme-thumbnail, .meme-scroll-sentinel')) {
        const empty = document.createElement('p');
        empty.style.cssText = 'grid-column: 1/-1; text-align: center; color: var(--text-secondary);';
        empty.textContent = _mediaText(kind, 'empty');
        grid.replaceChildren(empty);
    }
}

/** Send a request that answers {success, message}. Returns the error text, or null. */
async function _mediaRequest(url, options, failedText) {
    try {
        const result = await (await fetch(url, options)).json();
        return result.success ? null : result.message || failedText;
    } catch (error) {
        return failedText + ': ' + error.message;
    }
}

/** Rename a stored image and its tile in the grid. Returns whether it worked. */
async function renameImage(kind, oldFilename, newFilename) {
    const cfg = MEDIA_UPLOAD[kind];
    const error = await _mediaRequest(cfg.renameUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ old_filename: oldFilename, new_filename: newFilename })
    }, _mediaText(kind, 'renameFailed'));
    if (error) {
        showNotification(error, 'error');
        return false;
    }
    showNotification(_mediaText(kind, 'renamed'), 'success');
    cfg.onDeleted(oldFilename);
    cfg.onStored(newFilename);

    const { img, tile } = _findTile(kind, oldFilename);
    if (!tile) return true;
    const thumbUrl = assetUrl(cfg.thumbPrefix, newFilename);
    img.src = thumbUrl;
    img.dataset.filename = newFilename;
    for (const el of [img, tile]) if (el.title === oldFilename) el.title = newFilename;
    tile.querySelector('.meme-filename').textContent = newFilename;
    tile.querySelector('.meme-actions').replaceChildren(..._tileButtons(kind, newFilename));
    const url = assetUrl(cfg.urlPrefix, newFilename);
    img.onclick = () => cfg.open(newFilename, url);
    return true;
}

// Surface an upload failure in the UI. Without this, an exception thrown inside
// an async upload becomes an unhandled rejection: the progress bar stays visible
// and frozen on whatever status line was last written, which is indistinguishable
// from an upload that is still working.
function reportUploadFailure(statusElementId, error) {
    console.error('Upload failed:', error);

    const statusText = document.getElementById(statusElementId);
    if (statusText) {
        const label = window.translations?.upload_failed || 'Upload failed';
        statusText.textContent = `${label}: ${error?.message || error}`;
        statusText.style.color = '#e53e3e';
    }
    showNotification(window.translations?.upload_failed || 'Upload failed', 'error');
}

// ── Managers ─────────────────────────────────────────────────────────────────

/** The upload area for a kind of image and the grid of those that are stored. */
function createImageManager(kind) {
    const { idPrefix, countId, gridId, scrollClass } = MEDIA_UPLOAD[kind];
    const t = window.translations || {};
    const container = document.createElement('div');
    container.className = 'meme-management-container';
    container.innerHTML = `
        <div class="form-group" style="margin-bottom: 30px;">
            <label class="form-label">${_mediaText(kind, 'upload')}</label>
            <div class="upload-area" id="${idPrefix}upload-area">
                <input type="file" id="${idPrefix}file-input" accept="image/*" multiple style="display: none;">
                <div class="upload-placeholder">
                    <img src="/static/icons/add_meme.svg" alt="" class="upload-icon" style="width: 2rem; height: 2rem; margin-bottom: 10px;" />
                    <p>${t.upload_placeholder || 'Click to select image(s) or drag & drop'}</p>
                    <p style="font-size: 0.8rem; color: var(--accent);">${t.upload_formats || 'Supported: PNG, JPG, JPEG, GIF, WebP (Multiple files allowed)'}</p>
                </div>
            </div>
            <div id="${idPrefix}upload-progress" style="display: none; margin-top: 10px;">
                <div style="background: var(--bg-input); border-radius: 10px; overflow: hidden;">
                    <div id="${idPrefix}progress-bar" style="height: 8px; background: #F7931A; width: 100%; transform: scaleX(0); transform-origin: left; transition: transform 0.3s;"></div>
                </div>
                <p id="${idPrefix}upload-status" style="margin-top: 5px; font-size: 0.9rem;"></p>
            </div>
        </div>
        <div class="form-group">
            <label class="form-label">${_mediaText(kind, 'stored')} <span id="${countId}" style="color: var(--text-secondary); font-weight: 400;"></span></label>
            <div class="${scrollClass}">
                <div id="${gridId}" style="display: grid; grid-template-columns: repeat(auto-fill, minmax(100px, 1fr)); gap: 10px; margin-top: 10px;"></div>
            </div>
        </div>`;
    _bindUploadArea(kind, container.querySelector('.upload-area'));
    // The grid is looked up by id, so it has to be on the page first.
    setTimeout(() => loadImageGrid(kind), 100);
    container.getValue = () => null;
    return container;
}

function createMemeManagementInterface() {
    const container = createImageManager('memes');
    const t = window.translations || {};

    const search = document.createElement('input');
    search.type = 'text';
    search.className = 'form-input';
    search.id = 'meme-search-input';
    search.placeholder = t.search_memes || 'Search by tag or filename...';
    search.style.cssText = 'margin-bottom: 10px; font-size: 0.85rem;';
    let searchTimeout = null;
    search.addEventListener('input', () => {
        clearTimeout(searchTimeout);
        searchTimeout = setTimeout(() => loadMemes(search.value.trim()), 350);
    });

    // Untagged memes are invisible to holiday and tag matching. This finds them
    // in a library of thousands in order to tag them by hand.
    const untagged = document.createElement('label');
    untagged.className = 'meme-untagged-filter';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.id = 'meme-untagged-only';
    box.checked = window.memeUntaggedOnly === true;
    box.addEventListener('change', () => {
        window.memeUntaggedOnly = box.checked;
        loadMemes(search.value.trim());
    });
    const caption = document.createElement('span');
    caption.textContent = t.memes_untagged_only || 'Only memes without tags';
    untagged.append(box, caption);

    container.querySelector('.memes-scroll-container').before(search, untagged);
    return container;
}

function _bindUploadArea(kind, area) {
    const fileInput = area.querySelector('input');
    const upload = files => uploadImageBatch(kind, Array.from(files))
        .catch(err => reportUploadFailure(`${MEDIA_UPLOAD[kind].idPrefix}upload-status`, err));
    area.addEventListener('click', () => fileInput.click());
    area.addEventListener('dragover', (e) => {
        e.preventDefault();
        area.classList.add('dragover');
    });
    area.addEventListener('dragleave', () => area.classList.remove('dragover'));
    area.addEventListener('drop', (e) => {
        e.preventDefault();
        area.classList.remove('dragover');
        upload(e.dataTransfer.files);
    });
    // Its own click would bubble up to the area and open a second dialog.
    fileInput.addEventListener('click', e => e.stopPropagation());
    fileInput.addEventListener('change', () => {
        upload(fileInput.files);
        // Cleared so that the same file can be chosen again.
        fileInput.value = '';
    });
}

// ── Grids ────────────────────────────────────────────────────────────────────

const _GRID_PAGE_SIZE = 50;

// What each grid is showing. Every page the scroll appends has to be cut from
// the same filtered list as the first one, and the answer to a load that a
// newer one has replaced is dropped.
const _gridState = {
    memes: { filter: {}, generation: 0, observer: null },
    opsec: { filter: {}, generation: 0, observer: null },
};

function loadMemes(search = '') {
    return loadImageGrid('memes', {
        ...(search && { search }),
        ...(window.memeUntaggedOnly && { untagged: '1' }),
    });
}

async function _fetchGridPage(kind, page) {
    const query = new URLSearchParams({ page, per_page: _GRID_PAGE_SIZE, ..._gridState[kind].filter });
    const response = await fetch(`${MEDIA_UPLOAD[kind].listUrl}?${query}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
}

function _gridMessage(text, color) {
    const message = document.createElement('div');
    message.style.cssText = `grid-column: 1/-1; text-align: center; color: var(--${color});`;
    message.textContent = text;
    return message;
}

/** Show the first page of a grid. Without a filter, the one it has is kept. */
async function loadImageGrid(kind, filter = _gridState[kind].filter) {
    const { gridId, countId, listKey } = MEDIA_UPLOAD[kind];
    const grid = document.getElementById(gridId);
    if (!grid) return;
    const state = _gridState[kind];
    const generation = ++state.generation;
    state.filter = filter;
    state.observer?.disconnect();
    grid.replaceChildren(_gridMessage(window.translations?.loading || 'Loading...', 'text-secondary'));
    try {
        const data = await _fetchGridPage(kind, 1);
        if (generation !== state.generation) return;
        const images = data[listKey] || [];
        document.getElementById(countId).textContent = `(${_fmtNum(data.total || images.length)})`;
        if (!images.length) {
            grid.replaceChildren(_gridMessage(_mediaText(kind, 'empty'), 'text-secondary'));
            return;
        }
        const tiles = _createTiles(kind, images);
        if (data.has_next) tiles.push(_createSentinel(kind, generation));
        grid.replaceChildren(...tiles);
    } catch (error) {
        if (generation !== state.generation) return;
        console.error(`Failed to load ${kind}:`, error);
        grid.replaceChildren(_gridMessage(window.translations?.failed_to_load_images || 'Failed to load images', 'danger'));
    }
}

function _createTiles(kind, images) {
    const { createTile, onStored } = MEDIA_UPLOAD[kind];
    images.forEach(image => onStored(image.filename));
    return images.map(createTile);
}

/** The invisible end of a grid, which loads the next page as it scrolls near. */
function _createSentinel(kind, generation) {
    const state = _gridState[kind];
    const sentinel = document.createElement('div');
    sentinel.className = 'meme-scroll-sentinel';
    let nextPage = 2;
    let loading = false;

    const loadNext = async () => {
        loading = true;
        try {
            const data = await _fetchGridPage(kind, nextPage);
            if (generation !== state.generation) return;
            sentinel.before(..._createTiles(kind, data[MEDIA_UPLOAD[kind].listKey] || []));
            nextPage++;
            if (!data.has_next) {
                state.observer.disconnect();
                sentinel.remove();
            }
        } catch (error) {
            console.error(`Failed to load more ${kind}:`, error);
        } finally {
            loading = false;
        }
    };
    state.observer = new IntersectionObserver(([entry]) => {
        if (entry.isIntersecting && !loading) loadNext();
    }, { root: document.querySelector(`.${MEDIA_UPLOAD[kind].scrollClass}`), rootMargin: '600px' });
    state.observer.observe(sentinel);
    return sentinel;
}

function _createTile(kind, { filename, url, thumb_url: thumbUrl }, open) {
    const tile = document.createElement('div');
    tile.className = 'meme-thumbnail';
    const img = document.createElement('img');
    img.dataset.filename = filename;
    img.alt = filename;
    img.loading = 'lazy';
    img.src = thumbUrl || url;
    img.style.cursor = 'pointer';
    img.onclick = open;
    const actions = document.createElement('div');
    actions.className = 'meme-actions';
    actions.append(..._tileButtons(kind, filename));
    const name = document.createElement('div');
    name.className = 'meme-filename';
    name.textContent = filename;
    tile.append(img, actions, name);
    return { tile, img, actions, name };
}

function _createMemeTile(meme) {
    const { tile, img } = _createTile('memes', meme,
        () => openMemeModal(meme.filename, meme.url, meme.tags, meme.api_tags));
    img.title = 'Click to inspect';
    // The name is only shown on hover, so it is a tooltip as well.
    tile.title = meme.filename;
    return tile;
}

function _createOpsecTile(image) {
    const { tile, img, actions, name } = _createTile('opsec', image,
        () => openOpsecModal(image.filename, image.url));
    img.title = image.filename;
    img.style.cssText = 'width:100%; aspect-ratio:1; object-fit:cover; border-radius:8px; cursor:pointer;';
    name.style.cssText = 'font-size:0.7rem; text-align:center; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; padding: 2px 4px;';
    actions.style.cssText = 'display:flex; justify-content:center; gap:4px; margin-top:4px;';
    actions.before(name);
    return tile;
}

function downloadImage(kind, filename) {
    const link = document.createElement('a');
    link.href = assetUrl(MEDIA_UPLOAD[kind].downloadPrefix, filename);
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
}

// ── Deleting ─────────────────────────────────────────────────────────────────

function _hideModal(id) {
    const modal = document.getElementById(id);
    if (modal) modal.style.display = 'none';
}

function askDeleteImage(kind, filename) {
    const { idPrefix } = MEDIA_UPLOAD[kind];
    document.getElementById(`${idPrefix}confirm-delete`).onclick = () => {
        // Closed straight away: deleteImage() hides the thumbnail at once and
        // only speaks up if the delete fails.
        _hideModal(`${idPrefix}delete-modal`);
        deleteImage(kind, filename);
    };
    document.getElementById(`${idPrefix}delete-modal`).style.display = 'flex';
}

// Called from the buttons in config.html.
function hideDeleteModal() { _hideModal('delete-modal'); }
function hideOpsecDeleteModal() { _hideModal('opsec-delete-modal'); }

// ── Preview modals ───────────────────────────────────────────────────────────

// The elements of both modals have the same ids behind the kind's modalPrefix.
let currentModalMeme = null;
let currentModalOpsec = null;

function _imageModalPart(kind, name) {
    return document.getElementById(`${MEDIA_UPLOAD[kind].modalPrefix}-modal-${name}`);
}

/** Show the file name in the title and as the text beside the rename button. */
function _showImageName(kind, filename) {
    _imageModalPart(kind, 'title').textContent = `${_mediaText(kind, 'preview')} - ${filename}`;
    _imageModalPart(kind, 'filename-display').textContent = filename;
}

/** Switch between showing the file name and editing it. */
function _setRenaming(kind, renaming) {
    _imageModalPart(kind, 'filename-display').style.display = renaming ? 'none' : 'inline';
    _imageModalPart(kind, 'edit-btn').style.display = renaming ? 'none' : 'inline-block';
    _imageModalPart(kind, 'filename-input').style.display = renaming ? 'inline-block' : 'none';
    document.getElementById(`${MEDIA_UPLOAD[kind].modalPrefix}-rename-actions`).style.display = renaming ? 'flex' : 'none';
}

function _openImageModal(kind, filename, url) {
    _showImageName(kind, filename);
    _cancelRename(kind);

    const loading = window.translations?.loading || 'Loading...';
    const dimensions = _imageModalPart(kind, 'dimensions');
    const filesize = _imageModalPart(kind, 'filesize');
    const image = _imageModalPart(kind, 'image');
    dimensions.textContent = loading;
    filesize.textContent = loading;
    image.onload = function() {
        dimensions.textContent = `${this.naturalWidth} × ${this.naturalHeight} px`;
    };
    image.onerror = () => { dimensions.textContent = 'Error loading image'; };
    image.src = url;
    document.getElementById(`${MEDIA_UPLOAD[kind].modalPrefix}-modal`).style.display = 'flex';

    _remoteFileSize(url).then(bytes => {
        filesize.textContent = bytes === null ? 'Unknown' : formatFileSize(bytes);
    });
}

/** The size of a file on the server in bytes, or null if it cannot be told. */
async function _remoteFileSize(url) {
    try {
        const head = await fetch(url, { method: 'HEAD' });
        const length = head.headers.get('content-length');
        if (length) return parseInt(length, 10);
        const part = await fetch(url, { headers: { Range: 'bytes=0-1' } });
        const total = /\/(\d+)$/.exec(part.headers.get('content-range'));
        return total ? parseInt(total[1], 10) : null;
    } catch {
        return null;
    }
}

function _splitExtension(filename) {
    const dot = filename.lastIndexOf('.');
    return [filename.slice(0, dot), filename.slice(dot)];
}

/** Color a save button: one that has something to save stands out. */
function _setSaveButton(button, dirty) {
    button.disabled = !dirty;
    button.classList.toggle('rename-dirty', dirty);
    button.classList.toggle('rename-clean', !dirty);
}

function _startRename(kind) {
    const { current, isTaken } = MEDIA_UPLOAD[kind];
    const meme = current();
    if (!meme) return;

    const input = _imageModalPart(kind, 'filename-input');
    const warning = _imageModalPart(kind, 'rename-warning');
    const [name, extension] = _splitExtension(meme.filename);
    _setRenaming(kind, true);
    input.value = name;
    input.focus();
    input.select();

    input.oninput = () => {
        const typed = input.value.trim();
        const unchanged = typed === name.trim();
        const conflict = !unchanged && isTaken(typed + extension);
        if (warning) {
            warning.textContent = conflict ? _nameInUseText() : '';
            warning.style.display = conflict ? 'block' : 'none';
        }
        _setSaveButton(_imageModalPart(kind, 'save-btn'), Boolean(typed) && !conflict && !unchanged);
    };
    input.oninput();
    input.onkeydown = (e) => {
        if (e.key === 'Enter') _saveRename(kind);
        else if (e.key === 'Escape') _cancelRename(kind);
    };
}

function _nameInUseText() {
    return window.translations?.rename_name_in_use || 'This name is already in use. Please choose a different name.';
}

async function _saveRename(kind) {
    const meme = MEDIA_UPLOAD[kind].current();
    if (!meme || _imageModalPart(kind, 'save-btn').disabled) return;

    const newFilename = _imageModalPart(kind, 'filename-input').value.trim() + _splitExtension(meme.filename)[1];
    if (MEDIA_UPLOAD[kind].isTaken(newFilename)) {
        showNotification(_nameInUseText(), 'error');
        return;
    }
    if (!await renameImage(kind, meme.filename, newFilename)) return;

    meme.filename = newFilename;
    meme.url = assetUrl(MEDIA_UPLOAD[kind].urlPrefix, newFilename);
    _showImageName(kind, newFilename);
    _cancelRename(kind);
}

function _cancelRename(kind) {
    _setRenaming(kind, false);
    const saveBtn = _imageModalPart(kind, 'save-btn');
    saveBtn.disabled = false;
    saveBtn.classList.remove('rename-dirty', 'rename-clean');
    const warning = _imageModalPart(kind, 'rename-warning');
    if (warning) {
        warning.style.display = 'none';
        warning.textContent = '';
    }
}

// Called from the buttons in config.html.
function startRenameInModal() { _startRename('memes'); }
function saveRenameInModal() { return _saveRename('memes'); }
function cancelRenameInModal() { _cancelRename('memes'); }
function startRenameInOpsecModal() { _startRename('opsec'); }
function saveRenameInOpsecModal() { return _saveRename('opsec'); }
function cancelRenameInOpsecModal() { _cancelRename('opsec'); }

function openOpsecModal(filename, url) {
    currentModalOpsec = { filename, url };
    _openImageModal('opsec', filename, url);
}

function openMemeModal(filename, url, tags, apiTags) {
    currentModalMeme = { filename, url, tags: tags || [], apiTags: apiTags || [] };
    _openImageModal('memes', filename, url);
    _renderMemeTags(currentModalMeme);
}

/** The tags of a meme: those of its source read-only, the user's own editable. */
function _renderMemeTags({ tags, apiTags }) {
    const fromApi = new Set(apiTags.map(tag => tag.toLowerCase()));
    const userTags = tags.filter(tag => !fromApi.has(tag.toLowerCase()));

    const wrapper = document.createElement('div');
    wrapper.style.cssText = 'display: flex; flex-wrap: wrap; gap: 6px; align-items: center; flex: 1;';
    for (const tag of apiTags) {
        const pill = document.createElement('div');
        pill.className = 'tag';
        pill.style.cssText = 'opacity: 0.7; cursor: default;';
        pill.textContent = tag;
        pill.title = 'API tag (read-only)';
        wrapper.append(pill);
    }

    const input = createTagsInput(userTags, window.translations?.tags_placeholder || 'Add tag...');
    Object.assign(input.style, { flex: '1', minWidth: '120px' });
    // Looked up when a tag is added, so none is entered twice.
    input.dataset.apiTags = JSON.stringify(apiTags);
    wrapper.append(input);
    _imageModalPart('memes', 'tags-container').replaceChildren(wrapper);

    const saveBtn = _imageModalPart('memes', 'save-tags-btn');
    const fingerprint = list => list.map(tag => tag.trim().toLowerCase()).sort().join('\0');
    const original = fingerprint(userTags);
    saveBtn.style.display = 'inline-block';
    _setSaveButton(saveBtn, false);
    input.addEventListener('change', () => _setSaveButton(saveBtn, fingerprint(input.getValue()) !== original));
}

function downloadOpsecFromModal() {
    if (currentModalOpsec) downloadImage('opsec', currentModalOpsec.filename);
}

function deleteOpsecFromModal() {
    if (!currentModalOpsec) return;
    closeOpsecModal();
    askDeleteImage('opsec', currentModalOpsec.filename);
}

function downloadMemeFromModal() {
    if (currentModalMeme) {
        downloadImage('memes', currentModalMeme.filename);
    }
}

function deleteMemeFromModal() {
    if (currentModalMeme) {
        closeMemeModal();
        askDeleteImage('memes', currentModalMeme.filename);
    }
}

async function saveMemeTags() {
    const meme = currentModalMeme;
    const tagsInput = document.querySelector('#meme-modal-tags-container .tags-input');
    if (!meme || !tagsInput) return;
    const tags = tagsInput.getValue();
    const t = window.translations || {};
    const error = await _mediaRequest('/api/meme-tags', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: meme.filename, tags })
    }, t.tags_save_failed || 'Failed to save tags');
    if (error) {
        showNotification(error, 'error');
        return;
    }

    const apiTags = meme.apiTags || [];
    const apiLower = new Set(apiTags.map(tag => tag.toLowerCase()));
    meme.tags = [...apiTags, ...tags.filter(tag => !apiLower.has(tag.toLowerCase()))];
    _updateTileTags(meme);
    _renderMemeTags(meme);
    showNotification(t.tags_saved || 'Tags saved', 'success');
}

// The tile's click handler carries its own copy of the tags, captured when the
// page loaded, so it is rebound to what was just saved. Reloading the grid
// instead would return to page one, and lose the reader's place in a library of
// thousands over a change to a single meme.
function _updateTileTags({ filename, url, tags, apiTags }) {
    const { img, tile } = _findTile('memes', filename);
    if (!img) return;
    img.onclick = () => openMemeModal(filename, url, tags, apiTags || []);

    // The untagged filter shows memes with nothing to match on, and this one no
    // longer is one, unless its last tag was just cleared. The count falls with
    // each meme tagged, which gives the pass through a library a visible end.
    if (window.memeUntaggedOnly === true && tags.length) {
        tile?.remove();
        _adjustImageCount('meme-image-count', -1);
    }
}

function closeMemeModal() { _hideModal('meme-modal'); }
function closeOpsecModal() { _hideModal('opsec-modal'); }

document.getElementById('meme-modal').addEventListener('click', (e) => {
    if (e.target === e.currentTarget) closeMemeModal();
});
document.getElementById('opsec-modal').addEventListener('click', (e) => {
    if (e.target === e.currentTarget) closeOpsecModal();
});

function formatFileSize(bytes) {
    if (bytes === 0) return '0 Bytes';

    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));

    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
}
