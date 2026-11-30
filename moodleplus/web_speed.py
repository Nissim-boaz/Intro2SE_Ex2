"""Speed over a slow network (a phone through the Funnel): static files are cached in the browser,
and text is sent compressed.

- url_for('static', ...) adds ?v=<the file's change time>. A URL with v is cached in the browser for a year
  without asking again. When the file changes, its URL changes too, so the browser loads the new one right away.
- HTML, CSS, JS and JSON are sent gzipped when the browser supports it. Static files are compressed once
  and kept in memory.
"""
import gzip
from pathlib import Path

from flask import Flask, request

COMPRESSIBLE = ("text/", "application/javascript", "application/json", "image/svg+xml")
MIN_SIZE = 1024
YEAR = 365 * 24 * 3600


def init_app(app: Flask) -> None:
    """Hook the versioned static URLs and the gzip step into the app."""
    static_root = Path(app.static_folder)
    gz_cache: dict[tuple[str, float], bytes] = {}  # (path, change time) -> compressed bytes

    def static_key():
        """The cache key for a static file, or None for anything else."""
        if request.endpoint != "static":
            return None
        path = static_root / (request.view_args or {}).get("filename", "")
        try:
            return (str(path), path.stat().st_mtime)
        except OSError:
            return None

    @app.url_defaults
    def static_version(endpoint, values):
        if endpoint == "static" and "filename" in values and "v" not in values:
            try:
                values["v"] = int((static_root / values["filename"]).stat().st_mtime)
            except OSError:
                pass

    @app.after_request
    def cache_and_compress(response):
        if request.endpoint == "static" and request.args.get("v") and response.status_code == 200:
            response.headers["Cache-Control"] = f"public, max-age={YEAR}, immutable"
        if not _should_compress(response):
            return response
        key = static_key()
        body = gz_cache.get(key) if key else None
        if body is None:
            response.direct_passthrough = False  # a static file arrives as a stream; read it to compress it
            body = gzip.compress(response.get_data(), compresslevel=6)
            if key:
                gz_cache[key] = body
        response.set_data(body)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(body))
        response.vary.add("Accept-Encoding")
        return response


def _should_compress(response) -> bool:
    """Compress only a successful text response of at least MIN_SIZE, for a browser that accepts gzip."""
    if response.status_code != 200 or "Content-Encoding" in response.headers:
        return False
    if "gzip" not in request.headers.get("Accept-Encoding", ""):
        return False
    if not (response.mimetype or "").startswith(COMPRESSIBLE):
        return False
    length = response.content_length
    return length is None or length >= MIN_SIZE
