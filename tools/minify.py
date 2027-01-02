#!/usr/bin/env python3
"""
Minify JavaScript and CSS files for production deployment.

Usage:
    python tools/minify.py           # JS + CSS → static/{js,css}/dist/
    python tools/minify.py --js      # JS only
    python tools/minify.py --css     # CSS only
    python tools/minify.py --gzip    # also write pre-compressed .gz files
    python tools/minify.py --inplace # overwrite source files directly

Requires rjsmin (JS) and rcssmin (CSS):
    pip install rjsmin rcssmin       # both in requirements.txt
"""
import argparse
import gzip as _gzip
import os
import re

JS_SRC_DIR  = os.path.join(os.path.dirname(__file__), "..", "static", "js")
CSS_SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "static", "css")

JS_SKIP  = {"socket.io.min.js"}
CSS_SKIP: set = set()


# ── JS minification ──────────────────────────────────────────────────────────

def _rjsmin(source: str) -> str:
    import rjsmin
    return rjsmin.jsmin(source)


def _basic_js(source: str) -> str:
    source = re.sub(r'/\*.*?\*/', '', source, flags=re.DOTALL)
    source = re.sub(r'(?<![:/])//[^\n]*', '', source)
    source = re.sub(r'[ \t]+', ' ', source)
    source = re.sub(r'\s*([{};,=+\-*/%&|!<>?:()])\s*', r'\1', source)
    source = re.sub(r'\n\s*\n+', '\n', source)
    return source.strip()


def minify_js(source: str) -> str:
    try:
        return _rjsmin(source)
    except ImportError:
        print("  [!] rjsmin not found, using basic JS minifier")
        return _basic_js(source)


# ── CSS minification ─────────────────────────────────────────────────────────

def _rcssmin(source: str) -> str:
    import rcssmin
    return rcssmin.cssmin(source)


def _basic_css(source: str) -> str:
    source = re.sub(r'/\*.*?\*/', '', source, flags=re.DOTALL)
    source = re.sub(r'\s+', ' ', source)
    source = re.sub(r'\s*([{};:,>~+])\s*', r'\1', source)
    source = re.sub(r';\s*}', '}', source)
    return source.strip()


def minify_css(source: str) -> str:
    try:
        return _rcssmin(source)
    except ImportError:
        print("  [!] rcssmin not found, using basic CSS minifier")
        return _basic_css(source)


# ── Runner ───────────────────────────────────────────────────────────────────

def _source_files(src_dir, ext, skip_set):
    """Relative paths of the files to minify, including those in subfolders
    (static/js/config/*.js) but not earlier output."""
    files = []
    for root, dirs, names in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d != "dist"]
        files += [os.path.relpath(os.path.join(root, n), src_dir)
                  for n in names if n.endswith(ext) and n not in skip_set]
    return sorted(files)


def _percent_saved(before, after):
    return 100 * (before - after) / before if before else 0


def _process_file(src_path, out_path, minify_fn, do_gzip):
    """Minify one file. Returns its size before, after, and zipped (None if not)."""
    with open(src_path, encoding="utf-8") as f:
        source = f.read()
    minified = minify_fn(source)
    encoded = minified.encode("utf-8")

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(minified)
    zipped = None
    if do_gzip:
        data = _gzip.compress(encoded, compresslevel=9)
        with open(out_path + ".gz", "wb") as f:
            f.write(data)
        zipped = len(data)
    return len(source.encode("utf-8")), len(encoded), zipped


def process_dir(src_dir, out_dir_name, ext, skip_set, minify_fn, label, do_gzip=False):
    src_dir = os.path.realpath(src_dir)
    out_dir = src_dir if out_dir_name == src_dir else os.path.join(src_dir, "dist")

    files = _source_files(src_dir, ext, skip_set)
    if not files:
        print(f"  No {label} files found in {src_dir}")
        return

    print(f"\n  {label} ({src_dir})")
    total_before = total_after = 0
    for filename in files:
        before, after, zipped = _process_file(
            os.path.join(src_dir, filename), os.path.join(out_dir, filename), minify_fn, do_gzip)
        line = f"  {filename:<32} {before:>8} B -> {after:>8} B"
        pct = _percent_saved(before, after)
        if zipped is None:
            print(f"{line}  (-{before - after:>7} B, {pct:.0f}%)")
        else:
            print(f"{line} (-{pct:.0f}%)  gz: {zipped:>7} B ({_percent_saved(before, zipped):.0f}% total)")
        total_before += before
        total_after += after

    print(f"  {'Total':<32} {total_before:>8} B -> {total_after:>8} B  "
          f"(-{total_before - total_after:>7} B, {_percent_saved(total_before, total_after):.0f}%)")


def main():
    parser = argparse.ArgumentParser(description="Minify JS and CSS static assets")
    parser.add_argument("--inplace", action="store_true",
                        help="Overwrite source files instead of writing to dist/")
    parser.add_argument("--js",   action="store_true", help="Minify JS only")
    parser.add_argument("--css",  action="store_true", help="Minify CSS only")
    parser.add_argument("--gzip", action="store_true",
                        help="Also write gzip-compressed .gz files alongside each output")
    args = parser.parse_args()

    do_js  = args.js  or not args.css
    do_css = args.css or not args.js

    js_out  = os.path.realpath(JS_SRC_DIR)  if args.inplace else None
    css_out = os.path.realpath(CSS_SRC_DIR) if args.inplace else None

    if do_js:
        process_dir(JS_SRC_DIR,  js_out,  ".js",  JS_SKIP,  minify_js,  "JavaScript", args.gzip)
    if do_css:
        process_dir(CSS_SRC_DIR, css_out, ".css", CSS_SKIP, minify_css, "CSS", args.gzip)

    if not args.inplace:
        print("\n  Minified files written to static/js/dist/ and static/css/dist/")
    if args.gzip:
        print("  Gzip (.gz) files written alongside — serve with nginx gzip_static or Flask-Compress")


if __name__ == "__main__":
    main()
