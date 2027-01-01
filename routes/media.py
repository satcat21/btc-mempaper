"""Meme and OPSec image upload, listing, thumbnails, rename and delete.
"""

from flask import Response
from flask import send_file
from flask import jsonify
from flask import request
from werkzeug.utils import safe_join, secure_filename
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
import hashlib
import json
import os
import threading

routes = RouteGroup()
register = routes.register


_IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
_hash_cache_lock = threading.Lock()


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


_MEDIA_KINDS = {
    'memes': (os.path.join('static', 'memes'), os.path.join('cache', 'meme_hashes.json')),
    'opsec': (os.path.join('static', 'opsec'), os.path.join('cache', 'opsec_hashes.json')),
}


def _image_filenames(directory):
    if not os.path.isdir(directory):
        return []
    return sorted(n for n in os.listdir(directory) if n.lower().endswith(_IMAGE_EXTENSIONS))


def _find_duplicates(index, uploaded):
    """For each uploaded file, the other files with identical content.

    Within the batch only earlier uploads count as originals, so of two
    identical new files the first is kept and only the second is reported.
    """
    by_digest = {}
    for name, digest in index.items():
        by_digest.setdefault(digest, []).append(name)

    batch = set(uploaded)
    seen = set()
    duplicates = []
    for name in uploaded:
        digest = index.get(name)
        if digest is None or name in seen:
            continue
        matches = sorted(n for n in by_digest[digest]
                         if n != name and (n not in batch or n in seen))
        seen.add(name)
        if matches:
            duplicates.append({'filename': name, 'matches': matches})
    return duplicates


def _directory_index(directory, cache_path):
    """Return {filename: sha256} for the images in directory.

    Hashing a few thousand images from the SD card takes minutes on a Pi Zero,
    so each digest is kept with the file's size and mtime and only recomputed
    when either changes.
    """
    if not os.path.isdir(directory):
        return {}

    with _hash_cache_lock:
        try:
            with open(cache_path, encoding='utf-8') as f:
                cached = json.load(f)
        except (OSError, ValueError):
            cached = {}

        fresh = {}
        dirty = False
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.lower().endswith(_IMAGE_EXTENSIONS) or not entry.is_file():
                    continue
                try:
                    st = entry.stat()
                    known = cached.get(entry.name)
                    if known and known[0] == st.st_size and known[1] == st.st_mtime_ns:
                        fresh[entry.name] = known
                    else:
                        fresh[entry.name] = [st.st_size, st.st_mtime_ns, _sha256_file(entry.path)]
                        dirty = True
                except OSError as e:
                    print(f"Error hashing {entry.name}: {e}")

        if dirty or len(fresh) != len(cached):
            try:
                os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                tmp_path = cache_path + '.tmp'
                with open(tmp_path, 'w', encoding='utf-8') as f:
                    json.dump(fresh, f)
                os.replace(tmp_path, cache_path)
            except OSError as e:
                print(f"Could not save hash cache {cache_path}: {e}")

    return {name: digest for name, (_, _, digest) in fresh.items()}


def _thumbnail_response(directory, filename):
    """A cached 200×200 WebP thumbnail of an image, generated on first request."""
    from PIL import Image

    filename = secure_filename(filename)
    orig_path = os.path.join(directory, filename)
    if not os.path.exists(orig_path):
        return "Not found", 404

    thumb_dir = os.path.join(directory, 'thumbs')
    os.makedirs(thumb_dir, exist_ok=True)

    stem = os.path.splitext(filename)[0]
    thumb_path = os.path.join(thumb_dir, f'{stem}.webp')

    orig_mtime = os.stat(orig_path).st_mtime
    thumb_ok = (
        os.path.exists(thumb_path)
        and os.stat(thumb_path).st_mtime >= orig_mtime
    )

    if not thumb_ok:
        try:
            with Image.open(orig_path) as img:
                # Preserve animation frames for GIFs by only taking frame 0
                img.seek(0) if hasattr(img, 'seek') else None
                img = img.convert('RGBA')
                img.thumbnail((200, 200), Image.LANCZOS)
                img.save(thumb_path, 'WEBP', quality=70)
        except Exception:
            # Thumbnail generation failed — fall back to the original
            response = send_file(orig_path)
            response.headers['Cache-Control'] = 'private, max-age=3600'
            return response

    # Build an ETag from the thumb file's mtime
    thumb_mtime = int(os.stat(thumb_path).st_mtime)
    etag = f'"{thumb_mtime}"'

    # Return 304 if the browser already has this version
    if request.headers.get('If-None-Match') == etag:
        return Response(status=304, headers={
            'ETag': etag,
            'Cache-Control': 'private, max-age=31536000, immutable',
        })

    response = send_file(thumb_path, mimetype='image/webp')
    response.headers['ETag'] = etag
    # immutable + long max-age: browser skips the request entirely until ?v=mtime changes
    response.headers['Cache-Control'] = 'private, max-age=31536000, immutable'
    return response


def reserve_upload_path(directory, raw_filename, file_ext):
    """Return (safe_filename, path) for an upload, never overwriting an existing file.

    secure_filename() can rewrite a name (spaces, umlauts, non-ASCII scripts) into
    one that collides with a file already on disk even though the browser-side
    conflict check cleared it, silently destroying the existing image. Collisions
    get a _1/_2/… suffix instead, so both files survive; the caller returns the
    resolved name so the UI can show what was actually stored.
    """
    raw_stem = os.path.splitext(raw_filename or '')[0]
    stem = secure_filename(raw_stem) or 'image'

    os.makedirs(directory, exist_ok=True)

    candidate = f"{stem}.{file_ext}"
    counter = 1
    while os.path.exists(safe_join(directory, candidate) or os.devnull):
        candidate = f"{stem}_{counter}.{file_ext}"
        counter += 1

    # Explicit containment check at the point of use. secure_filename() already
    # strips separators and traversal, so this cannot currently fail; enforcing
    # it here means the guarantee does not depend on a sanitiser three lines up
    # continuing to behave the same way.
    path = safe_join(directory, candidate)
    return (None, None) if path is None else (candidate, path)


def _receive_upload(directory, reserve_path):
    """Store the image uploaded with this request, never replacing another.

    Returns (filename, path, None), or (None, None, message) when refused.
    """
    file = request.files.get('file')
    if file is None:
        return None, None, 'No file provided'
    if file.filename == '':
        return None, None, 'No file selected'
    extension = os.path.splitext(file.filename)[1].lower()
    if extension not in _IMAGE_EXTENSIONS:
        allowed = ', '.join(e[1:] for e in _IMAGE_EXTENSIONS)
        return None, None, f'Invalid file type. Allowed: {allowed}'
    filename, path = reserve_path(directory, file.filename, extension[1:])
    if not path:
        return None, None, 'Invalid filename'
    file.save(path)
    return filename, path, None


@routes.route('/api/upload-meme', methods=['POST'])
@signed_in
def upload_meme(self):
    """Handle meme image uploads."""
    try:
        filename, upload_path, problem = _receive_upload(_MEDIA_KINDS['memes'][0], reserve_upload_path)
        if problem:
            return jsonify({'success': False, 'message': problem}), 400

        # Validate that PIL (or its ImageMagick fallback) can actually open the file.
        # This catches missing codec support (e.g. WebP on Pi without libwebp-dev)
        # before the broken file makes it into the meme pool.
        try:
            self.image_renderer._open_image_robust(upload_path)
        except Exception as img_err:
            os.remove(upload_path)
            hint = ''
            if filename.lower().endswith('.webp'):
                hint = (' WebP requires libwebp support in Pillow. '
                        'Run: sudo apt install libwebp-dev && '
                        'pip install --no-binary :all: pillow')
            # The hint is static, actionable text and is kept; the decoder
            # exception itself goes to the log, not to the browser.
            safe_error(img_err, 'Uploaded image could not be opened')
            return jsonify({
                'success': False,
                'message': f'Image cannot be opened by the server.{hint}'
            }), 400

        self.image_renderer.invalidate_meme_cache()

        return jsonify({
            'success': True,
            'message': f'Meme uploaded successfully: {filename}',
            'filename': filename
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/memes', methods=['GET'])
@signed_in
def list_memes(self):
    """List all uploaded memes with pagination and lazy loading support."""
    try:
        # Get pagination parameters
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)  # Limit to 50 memes per request
        search = request.args.get('search', '', type=str).strip().lower()
        untagged = request.args.get('untagged', '').lower() in ('1', 'true', 'yes')

        memes_dir = os.path.join('static', 'memes')
        if not os.path.exists(memes_dir):
            return jsonify({'memes': [], 'total': 0, 'page': page, 'per_page': per_page})

        # Use cached file list + metadata from image_renderer
        all_files = list(self.image_renderer.get_cached_meme_files())

        # If search term provided, filter by cached metadata and filename
        if search:
            meta_map = self.image_renderer.get_cached_meme_meta()
            filtered = []
            for filename in all_files:
                stem = os.path.splitext(filename)[0]
                searchable = meta_map.get(stem, [])
                if (any(search in s for s in searchable)
                        or search in filename.lower()):
                    filtered.append(filename)
            all_files = filtered

        # Memes with nothing to match on. Filtered here rather than in the
        # browser because the grid is paginated: hiding tagged memes from the
        # loaded page would report "4 untagged" while thousands more sat on
        # pages nobody had scrolled to.
        if untagged:
            _tags = self.image_renderer.get_cached_meme_tags()
            _api_tags = self.image_renderer.get_cached_meme_api_tags()
            all_files = [
                f for f in all_files
                if not _tags.get(os.path.splitext(f)[0])
                and not _api_tags.get(os.path.splitext(f)[0])
            ]

        # Already sorted by the cache

        # Calculate pagination
        total_files = len(all_files)
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        page_files = all_files[start_idx:end_idx]

        tags_map = self.image_renderer.get_cached_meme_tags()
        api_tags_map = self.image_renderer.get_cached_meme_api_tags()
        memes = []
        for filename in page_files:
            file_path = os.path.join(memes_dir, filename)
            try:
                file_size = os.path.getsize(file_path)
                file_stat = os.stat(file_path)
                stem = os.path.splitext(filename)[0]

                meme_data = {
                    'filename': filename,
                    'size': file_size,
                    'url': f'/static/memes/{filename}',
                    'thumb_url': f'/api/thumb/{filename}?v={int(file_stat.st_mtime)}',
                    'last_modified': file_stat.st_mtime,
                    'tags': tags_map.get(stem, []),
                    'api_tags': api_tags_map.get(stem, [])
                }

                memes.append(meme_data)
            except OSError:
                # Skip files that can't be read
                continue

        return jsonify({
            'memes': memes,
            'total': total_files,
            'page': page,
            'per_page': per_page,
            'has_next': end_idx < total_files,
            'has_prev': page > 1
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/thumb/<filename>', methods=['GET'])
def serve_meme_thumb(self, filename):
    """Serve a meme's thumbnail."""
    # Auth check without session refresh — avoids Set-Cookie which blocks browser caching
    if not self.auth_manager.is_authenticated():
        return jsonify({'error': 'Authentication required'}), 401
    return _thumbnail_response(_MEDIA_KINDS['memes'][0], filename)


@routes.route('/api/download-meme/<filename>', methods=['GET'])
@signed_in
def download_meme(self, filename):
    """Download a specific meme file."""
    try:
        # Secure the filename
        filename = secure_filename(filename)
        file_path = os.path.join('static', 'memes', filename)

        if not os.path.exists(file_path):
            return jsonify({'success': False, 'message': 'File not found'}), 404

        return send_file(file_path, as_attachment=True, download_name=filename)

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/delete-meme/<filename>', methods=['DELETE'])
@signed_in
def delete_meme(self, filename):
    """Delete a specific meme file."""
    try:
        # Secure the filename
        filename = secure_filename(filename)
        file_path = os.path.join('static', 'memes', filename)

        if not os.path.exists(file_path):
            return jsonify({'success': False, 'message': 'File not found'}), 404

        # Delete the file and its thumbnail
        os.remove(file_path)
        stem = os.path.splitext(filename)[0]
        thumb_path = os.path.join('static', 'memes', 'thumbs', f'{stem}.webp')
        if os.path.exists(thumb_path):
            os.remove(thumb_path)

        self.image_renderer.invalidate_meme_cache()

        # The record goes with the image. Left behind it describes a file
        # that is not there: harmless to the renderer, which draws only what
        # it finds on disk, but it is one more record per deletion for ever,
        # and a tag the operator removed here would come back if the image
        # were ever downloaded again.
        #
        # After the response, not before it: forget_meme() rewrites both
        # index files whole, thousands of records each, and on a Pi Zero
        # that was most of the time the delete dialog sat open. The image
        # and thumbnail are already gone, so nothing waits on the records.
        def _forget():
            try:
                self.image_renderer.forget_meme(stem)
                self.image_renderer.invalidate_meme_cache()
            except Exception as e:
                print(f'⚠️ Could not remove the records of deleted meme {stem}: {e}')
        threading.Thread(target=_forget, daemon=True).start()

        return jsonify({
            'success': True,
            'message': f'Meme deleted successfully: {filename}'
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/rename-meme', methods=['POST'])
@signed_in
def rename_meme(self):
    """Rename a meme file."""
    try:
        data = request.json
        if not data or 'old_filename' not in data or 'new_filename' not in data:
            return jsonify({'success': False, 'message': 'Missing filename parameters'}), 400

        old_filename = secure_filename(data['old_filename'])
        new_filename = secure_filename(data['new_filename'])

        if old_filename == new_filename:
            return jsonify({'success': False, 'message': 'New filename is the same as old filename'}), 400

        old_path = os.path.join('static', 'memes', old_filename)
        new_path = os.path.join('static', 'memes', new_filename)

        if not os.path.exists(old_path):
            return jsonify({'success': False, 'message': f'File not found: {old_filename}'}), 404

        if os.path.exists(new_path):
            return jsonify({'success': False, 'message': f'A file with the name {new_filename} already exists'}), 400

        # Rename the file
        os.rename(old_path, new_path)

        old_stem = os.path.splitext(old_filename)[0]
        new_stem = os.path.splitext(new_filename)[0]

        # Track rename so metadata stays linked to UUID, and move the user
        # tags with it. Under the metadata lock: a deletion may be cleaning
        # up these same files in the background.
        from lib.render.memes import META_LOCK
        import json as _json
        with META_LOCK:
            self.image_renderer.record_rename(old_stem, new_stem)

            user_tags_path = os.path.join('static', 'memes', '_user_tags.json')
            if os.path.exists(user_tags_path):
                try:
                    with open(user_tags_path, encoding='utf-8') as fh:
                        user_tags = _json.load(fh)
                    if old_stem in user_tags:
                        user_tags[new_stem] = user_tags.pop(old_stem)
                        with open(user_tags_path, 'w', encoding='utf-8') as fh:
                            _json.dump(user_tags, fh, ensure_ascii=False, indent=2)
                except (OSError, _json.JSONDecodeError):
                    pass

        self.image_renderer.invalidate_meme_cache()

        return jsonify({
            'success': True,
            'message': f'Meme renamed from {old_filename} to {new_filename}',
            'old_filename': old_filename,
            'new_filename': new_filename
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/meme-tags', methods=['POST'])
@signed_in
def update_meme_tags(self):
    """Update tags for a meme."""
    try:
        data = request.json
        if not data or 'filename' not in data or 'tags' not in data:
            return jsonify({'success': False, 'message': 'Missing filename or tags'}), 400
        filename = data['filename']
        tags = data['tags']
        if not isinstance(tags, list):
            return jsonify({'success': False, 'message': 'Tags must be a list'}), 400
        stem = os.path.splitext(filename)[0]
        self.image_renderer.set_meme_tags(stem, tags)
        return jsonify({'success': True, 'tags': tags})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/media-filenames/<kind>', methods=['GET'])
@signed_in
def get_media_filenames(self, kind):
    """Names of the stored images, for the name-conflict check before upload."""
    if kind not in _MEDIA_KINDS:
        return jsonify({'success': False, 'message': 'Unknown media kind'}), 404
    try:
        return jsonify({'filenames': _image_filenames(_MEDIA_KINDS[kind][0])})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/media-ssh-target/<kind>', methods=['GET'])
@signed_in
def get_media_ssh_target(self, kind):
    """Account and folder to copy images into with scp."""
    if kind not in _MEDIA_KINDS:
        return jsonify({'success': False, 'message': 'Unknown media kind'}), 404
    import getpass
    try:
        return jsonify({'user': getpass.getuser(),
                        'directory': os.path.abspath(_MEDIA_KINDS[kind][0])})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/media-duplicates/<kind>', methods=['POST'])
@signed_in
def find_media_duplicates(self, kind):
    """Report which just-uploaded images are byte-identical to stored ones."""
    if kind not in _MEDIA_KINDS:
        return jsonify({'success': False, 'message': 'Unknown media kind'}), 404
    data = request.get_json(silent=True) or {}
    filenames = data.get('filenames')
    if not isinstance(filenames, list) or not all(isinstance(f, str) for f in filenames):
        return jsonify({'success': False, 'message': 'filenames must be a list of names'}), 400
    try:
        index = _directory_index(*_MEDIA_KINDS[kind])
        uploaded = [secure_filename(f) for f in filenames]
        return jsonify({'duplicates': _find_duplicates(index, uploaded)})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/opsec-thumb/<filename>', methods=['GET'])
def serve_opsec_thumb(self, filename):
    """Serve an OPSec image's thumbnail."""
    if not self.auth_manager.is_authenticated():
        return jsonify({'error': 'Authentication required'}), 401
    return _thumbnail_response(_MEDIA_KINDS['opsec'][0], filename)


@routes.route('/api/upload-opsec', methods=['POST'])
@signed_in
def upload_opsec(self):
    """Handle OPSec image uploads."""
    try:
        filename, upload_path, problem = _receive_upload(_MEDIA_KINDS['opsec'][0], reserve_upload_path)
        if problem:
            return jsonify({'success': False, 'message': problem}), 400

        return jsonify({
            'success': True,
            'message': f'OPSec image uploaded successfully: {filename}',
            'filename': filename
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/opsec-images', methods=['GET'])
@signed_in
def list_opsec_images(self):
    """List all uploaded OPSec images with pagination support."""
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)

        opsec_dir = os.path.join('static', 'opsec')
        if not os.path.exists(opsec_dir):
            return jsonify({'images': [], 'total': 0, 'page': page, 'per_page': per_page, 'has_next': False, 'has_prev': False})

        all_filenames = sorted([
            f for f in os.listdir(opsec_dir)
            if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp'))
        ])

        total_files = len(all_filenames)
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        page_filenames = all_filenames[start_idx:end_idx]

        images = []
        for filename in page_filenames:
            file_path = os.path.join(opsec_dir, filename)
            try:
                file_stat = os.stat(file_path)
                file_size = file_stat.st_size
                file_mtime = int(file_stat.st_mtime)
            except Exception:
                file_size = 0
                file_mtime = 0
            images.append({'filename': filename, 'size': file_size, 'url': f'/static/opsec/{filename}', 'thumb_url': f'/api/opsec-thumb/{filename}?v={file_mtime}'})

        return jsonify({
            'images': images,
            'total': total_files,
            'page': page,
            'per_page': per_page,
            'has_next': end_idx < total_files,
            'has_prev': page > 1,
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/delete-opsec/<filename>', methods=['DELETE'])
@signed_in
def delete_opsec(self, filename):
    """Delete a specific OPSec image."""
    try:
        filename = secure_filename(filename)
        file_path = os.path.join('static', 'opsec', filename)

        if not os.path.exists(file_path):
            return jsonify({'success': False, 'message': 'File not found'}), 404

        os.remove(file_path)
        stem = os.path.splitext(filename)[0]
        thumb_path = os.path.join('static', 'opsec', 'thumbs', f'{stem}.webp')
        if os.path.exists(thumb_path):
            os.remove(thumb_path)
        return jsonify({'success': True, 'message': f'OPSec image deleted: {filename}'})

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/download-opsec/<filename>', methods=['GET'])
@signed_in
def download_opsec(self, filename):
    """Download a specific OPSec image file."""
    try:
        from flask import send_file
        filename = secure_filename(filename)
        file_path = os.path.join('static', 'opsec', filename)

        if not os.path.exists(file_path):
            return jsonify({'success': False, 'message': 'File not found'}), 404

        return send_file(os.path.abspath(file_path), as_attachment=True, download_name=filename)

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/rename-opsec', methods=['POST'])
@signed_in
def rename_opsec(self):
    """Rename an OPSec image file."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'No data provided'}), 400

        old_filename = secure_filename(data.get('old_filename', ''))
        new_filename = secure_filename(data.get('new_filename', ''))

        if not old_filename or not new_filename:
            return jsonify({'success': False, 'message': 'Invalid filenames'}), 400

        old_path = os.path.join('static', 'opsec', old_filename)
        new_path = os.path.join('static', 'opsec', new_filename)

        if not os.path.exists(old_path):
            return jsonify({'success': False, 'message': 'File not found'}), 404

        if os.path.exists(new_path):
            return jsonify({'success': False, 'message': 'A file with that name already exists'}), 409

        if old_filename == new_filename:
            return jsonify({'success': False, 'message': 'New name is the same as old name'}), 400

        os.rename(old_path, new_path)
        return jsonify({
            'success': True,
            'message': f'OPSec image renamed: {old_filename} → {new_filename}',
            'old_filename': old_filename,
            'new_filename': new_filename
        })

    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500
