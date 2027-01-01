// Live toast helpers and unsaved-changes tracking.
// Part 7 of 8, split from config.js. Load order matters:
// these run as classic scripts sharing one global scope.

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

async function uploadOpsecFiles(files) {
    await uploadImageBatch('opsec', files);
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

/** Values of all settings on the page. Empty number fields are left out. */
function _collectFormValues() {
    const values = {};
    document.querySelectorAll('[data-config-key]').forEach(element => {
        const key = element.dataset.configKey;
        if (element.getValue) values[key] = element.getValue();
        else if (element.type === 'checkbox') values[key] = element.checked;
        else if (element.type === 'number') {
            const n = _numFieldValue(element);
            if (n !== undefined) values[key] = n;
        } else values[key] = element.value;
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

let currentModalMeme = null;

function openMemeModal(filename, url, tags, apiTags) {
    currentModalMeme = { filename, url, tags: tags || [], apiTags: apiTags || [] };
    
    // Set basic info with null checks
    const modalTitle = document.getElementById('meme-modal-title');
    const modalImage = document.getElementById('meme-modal-image');
    const modalDimensions = document.getElementById('meme-modal-dimensions');
    const modalFilesize = document.getElementById('meme-modal-filesize');
    const memeModal = document.getElementById('meme-modal');
    
    if (modalTitle) {
        const previewText = window.translations?.meme_preview || 'Meme Preview';
        modalTitle.textContent = `${previewText} - ${filename}`;
    }
    
    // Set filename in display span (not the input)
    const modalFilenameDisplay = document.getElementById('meme-modal-filename-display');
    if (modalFilenameDisplay) {
        modalFilenameDisplay.textContent = filename;
    }
    
    // Reset rename UI to display mode
    const filenameInput = document.getElementById('meme-modal-filename-input');
    const editBtn = document.getElementById('meme-modal-edit-btn');
    const saveBtn = document.getElementById('meme-modal-save-btn');
    const cancelBtn = document.getElementById('meme-modal-cancel-rename-btn');
    const renameActionsReset = document.getElementById('meme-rename-actions');

    if (modalFilenameDisplay) modalFilenameDisplay.style.display = 'inline';
    if (editBtn) editBtn.style.display = 'inline-block';
    if (filenameInput) filenameInput.style.display = 'none';
    if (renameActionsReset) renameActionsReset.style.display = 'none';
    // Clear any stale inline display so buttons are visible when wrapper is shown
    if (saveBtn) { saveBtn.style.display = ''; saveBtn.disabled = false; saveBtn.classList.remove('rename-dirty', 'rename-clean'); }
    if (cancelBtn) cancelBtn.style.display = '';
    
    // Render tags: API tags (read-only) + user tags (editable)
    const tagsContainer = document.getElementById('meme-modal-tags-container');
    const saveTagsBtn = document.getElementById('meme-modal-save-tags-btn');
    if (tagsContainer) {
        tagsContainer.innerHTML = '';
        const apiTagsLower = new Set((currentModalMeme.apiTags || []).map(t => t.toLowerCase()));
        // User tags = tags that are NOT in the API set
        const userTags = (currentModalMeme.tags || []).filter(t => !apiTagsLower.has(t.toLowerCase()));

        const wrapper = document.createElement('div');
        wrapper.style.display = 'flex';
        wrapper.style.flexWrap = 'wrap';
        wrapper.style.gap = '6px';
        wrapper.style.alignItems = 'center';
        wrapper.style.flex = '1';

        // Render API tags as read-only pills
        (currentModalMeme.apiTags || []).forEach(tagText => {
            const pill = document.createElement('div');
            pill.className = 'tag';
            pill.style.opacity = '0.7';
            pill.style.cursor = 'default';
            pill.textContent = tagText;
            pill.title = 'API tag (read-only)';
            wrapper.appendChild(pill);
        });

        const placeholder = window.translations?.tags_placeholder || 'Add tag...';
        const tagsInput = createTagsInput(userTags, placeholder);
        tagsInput.style.flex = '1';
        tagsInput.style.minWidth = '120px';
        // Store api tags as data attribute so duplicate check includes them
        tagsInput.dataset.apiTags = JSON.stringify(currentModalMeme.apiTags || []);
        wrapper.appendChild(tagsInput);

        tagsContainer.appendChild(wrapper);
        // Tags save button: grey until tags differ from original, dot when changed
        if (saveTagsBtn) {
            saveTagsBtn.style.display = 'inline-block';
            saveTagsBtn.classList.add('rename-clean');
            saveTagsBtn.classList.remove('rename-dirty');
            saveTagsBtn.disabled = true;
            const originalTagsKey = [...userTags].map(t => t.trim().toLowerCase()).sort().join('\0');
            HTMLElement.prototype.addEventListener.call(tagsInput, 'change', () => {
                const currentKey = tagsInput.getValue().map(t => t.trim().toLowerCase()).sort().join('\0');
                if (currentKey === originalTagsKey) {
                    saveTagsBtn.classList.remove('rename-dirty');
                    saveTagsBtn.classList.add('rename-clean');
                    saveTagsBtn.disabled = true;
                } else {
                    saveTagsBtn.classList.remove('rename-clean');
                    saveTagsBtn.classList.add('rename-dirty');
                    saveTagsBtn.disabled = false;
                }
            });
        }
    }

    if (modalDimensions) {
        const loadingText = window.translations?.loading || 'Loading...';
        modalDimensions.textContent = loadingText;
    }
    
    if (modalFilesize) {
        const loadingText = window.translations?.loading || 'Loading...';
        modalFilesize.textContent = loadingText;
    }
    
    if (modalImage) {
        // Set up image load handler to get dimensions
        modalImage.onload = function() {
            if (modalDimensions) {
                modalDimensions.textContent = `${this.naturalWidth} × ${this.naturalHeight} px`;
            }
        };
        
        // Set up error handler
        modalImage.onerror = function() {
            if (modalDimensions) {
                modalDimensions.textContent = 'Error loading image';
            }
        };
        
        modalImage.src = url;
    }
    
    if (memeModal) {
        memeModal.style.display = 'flex';
        // Remove conflicting positioning - let CSS flexbox handle centering
    }
    
    // Try to get file size via HEAD request first, then fall back to GET
    fetch(url, { method: 'HEAD' })
        .then(response => {
            const contentLength = response.headers.get('content-length');
            const modalFilesize = document.getElementById('meme-modal-filesize');
            if (!modalFilesize) return;
            
            if (contentLength) {
                const bytes = parseInt(contentLength);
                const size = formatFileSize(bytes);
                modalFilesize.textContent = size;
            } else {
                // Fallback: try to estimate size from a partial fetch
                return fetch(url, { method: 'GET', headers: { 'Range': 'bytes=0-1' } })
                    .then(response => {
                        const contentRange = response.headers.get('content-range');
                        if (contentRange) {
                            const match = contentRange.match(/\/(\d+)$/);
                            if (match) {
                                const bytes = parseInt(match[1]);
                                const size = formatFileSize(bytes);
                                modalFilesize.textContent = size;
                                return;
                            }
                        }
                        modalFilesize.textContent = 'Unknown';
                    })
                    .catch(() => {
                        modalFilesize.textContent = 'Unknown';
                    });
            }
        })
        .catch(() => {
            const modalFilesize = document.getElementById('meme-modal-filesize');
            if (modalFilesize) {
                modalFilesize.textContent = 'Unknown';
            }
        });
}

function formatFileSize(bytes) {
    if (bytes === 0) return '0 Bytes';
    
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
}

function downloadMemeFromModal() {
    if (currentModalMeme) {
        downloadMeme(currentModalMeme.filename);
    }
}

function deleteMemeFromModal() {
    if (currentModalMeme) {
        closeMemeModal();
        showDeleteModal(currentModalMeme.filename);
    }
}

async function saveMemeTags() {
    if (!currentModalMeme) return;
    const tagsContainer = document.getElementById('meme-modal-tags-container');
    const tagsInput = tagsContainer?.querySelector('.tags-input');
    if (!tagsInput) return;
    const tags = tagsInput.getValue();
    try {
        const response = await fetch('/api/meme-tags', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filename: currentModalMeme.filename, tags })
        });
        const result = await response.json();
        if (result.success) {
            const apiTags = currentModalMeme.apiTags || [];
            const apiLower = new Set(apiTags.map(t => t.toLowerCase()));
            const uniqueUserTags = tags.filter(t => !apiLower.has(t.toLowerCase()));
            currentModalMeme.tags = [...apiTags, ...uniqueUserTags];

            // currentModalMeme lives only while the modal is open. The grid's
            // click handler carries its own copy of the tags, captured when the
            // page loaded, and reopening a meme replays that copy - so a meme
            // tagged here opens untagged the next time. Rebind that handler to
            // what was just saved. Rebinding rather than reloading the grid:
            // a reload returns to page one, which loses the reader's place in a
            // library of thousands over a change to a single meme.
            const _fn = currentModalMeme.filename;
            const _url = currentModalMeme.url;
            const _merged = currentModalMeme.tags;
            const _gridImg = Array.from(
                document.querySelectorAll('#memes-list img[data-filename]')
            ).find(el => el.dataset.filename === _fn);
            if (_gridImg) {
                _gridImg.onclick = () => openMemeModal(_fn, _url, _merged, apiTags);
            }

            // The untagged filter asks the grid to show memes with nothing to
            // match on, and this meme no longer is one - leaving it there means
            // the list stops describing what it claims to. Removing it also
            // gives the pass through an untagged library a visible end: the
            // count falls with each meme tagged.
            //
            // Only when something was actually added. Clearing the last tag
            // makes a meme untagged again, and it belongs on this list.
            if (_gridImg && window.memeUntaggedOnly === true && _merged.length) {
                const _tile = _gridImg.closest('.meme-thumbnail');
                if (_tile) _tile.remove();
                const _count = document.getElementById('meme-image-count');
                const _n = parseInt((_count?.textContent || '').replace(/\D/g, ''), 10);
                if (_count && Number.isFinite(_n) && _n > 0) {
                    _count.textContent = `(${typeof _fmtNum === 'function' ? _fmtNum(_n - 1) : _n - 1})`;
                }
            }

            const saveBtn = document.getElementById('meme-modal-save-tags-btn');
            if (saveBtn) { saveBtn.classList.remove('rename-dirty'); saveBtn.classList.add('rename-clean'); }
            showNotification(window.translations?.tags_saved || 'Tags saved', 'success');
        } else {
            showNotification(result.message || window.translations?.tags_save_failed || 'Failed to save tags', 'error');
        }
    } catch (error) {
        showNotification((window.translations?.tags_save_failed || 'Failed to save tags') + ': ' + error.message, 'error');
    }
}

const memeModal = document.getElementById('meme-modal');
if (memeModal) {
    memeModal.addEventListener('click', function(event) {
        if (event.target === this) {
            closeMemeModal();
        }
    });
} else if (isConfigPage) {
    console.warn('Meme modal not found in DOM');
}
