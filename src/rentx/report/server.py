"""Flask app that serves the listings viz and a small JSON API.

Routes:
  GET  /                                — main viz HTML
  GET  /api/listings                    — all markers (post-merge with rank scores)
  GET  /api/profiles                    — list of available profile names
  GET  /api/bookmarks                   — array of bookmarked id_prefixes
  POST /api/bookmarks/<id>              — bookmark a place
  DELETE /api/bookmarks/<id>            — un-bookmark
  DELETE /api/bookmarks                 — clear all
  GET  /api/bookmarks/export            — JSON dump with full listing details
  GET  /photos/<prefix>/<filename>      — per-listing photos

Bookmarks persist to ``data/processed/bookmarks.json`` server-side, so they
survive across browsers (and across ``localStorage`` clears).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from flask import Flask, abort, jsonify, send_file, send_from_directory

import pandas as pd

from rentx.common.logging_setup import log
from rentx.report.viz import _attach_scores, _row_to_marker

DEFAULT_BOOKMARKS_PATH = Path("data/processed/bookmarks.json")
DEFAULT_AGENT_REVIEWS_PATH = Path("data/processed/agent_reviews.json")
DEFAULT_EMAILS_SENT_PATH = Path("data/processed/emails_sent.json")


class _IdSetStore:
    """Thread-safe JSON-backed set of id_prefix strings."""

    def __init__(self, path: Path, log_tag: str = "idset") -> None:
        self.path = path
        self._log_tag = log_tag
        self._lock = threading.Lock()
        self._items: set[str] = set()
        if path.exists():
            try:
                self._items = set(json.loads(path.read_text()))
            except (json.JSONDecodeError, OSError) as e:
                log.warning(f"{log_tag}.load_failed", err=str(e))

    def list(self) -> list[str]:
        with self._lock:
            return sorted(self._items)

    def add(self, item: str) -> bool:
        with self._lock:
            if item in self._items:
                return False
            self._items.add(item)
            self._flush()
            return True

    def remove(self, item: str) -> bool:
        with self._lock:
            if item not in self._items:
                return False
            self._items.discard(item)
            self._flush()
            return True

    def clear(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items.clear()
            self._flush()
            return n

    def has(self, item: str) -> bool:
        with self._lock:
            return item in self._items

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(sorted(self._items)))
            tmp.replace(self.path)
        except OSError as e:
            log.warning(f"{self._log_tag}.flush_failed", err=str(e))


# Back-compat alias used by tests + earlier callers.
_BookmarkStore = _IdSetStore


def _load_markers(
    listings_path: Path,
    photos_dir: Path,
    multi_path: Path | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    df = pd.read_parquet(listings_path)
    markers: list[dict[str, Any]] = []
    for r in df.to_dict(orient="records"):
        m = _row_to_marker(r, photos_dir)
        if m:
            markers.append(m)
    profile_names: list[str] = []
    if multi_path is not None and multi_path.exists():
        markers, profile_names = _attach_scores(markers, multi_path)
    return markers, profile_names


def create_app(
    listings_path: Path = Path("data/processed/listings_enriched.parquet"),
    photos_dir: Path = Path("data/raw/zillow/photos"),
    multi_path: Path | None = Path("data/processed/ranked_multi.parquet"),
    bookmarks_path: Path = DEFAULT_BOOKMARKS_PATH,
    static_html_path: Path = Path("data/viz/listings.html"),
    agent_reviews_path: Path = DEFAULT_AGENT_REVIEWS_PATH,
    emails_sent_path: Path = DEFAULT_EMAILS_SENT_PATH,
) -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False

    markers, profile_names = _load_markers(listings_path, photos_dir, multi_path)
    by_prefix: dict[str, dict[str, Any]] = {m["id_prefix"]: m for m in markers}
    log.info(
        "server.startup",
        listings=len(markers),
        profiles=profile_names,
        bookmarks_path=str(bookmarks_path),
    )

    bookmarks = _IdSetStore(bookmarks_path, log_tag="bookmarks")
    emails_sent = _IdSetStore(emails_sent_path, log_tag="emails_sent")

    # Resolve photo dir as absolute so send_from_directory can serve it.
    photos_dir_abs = photos_dir.resolve()

    @app.get("/")
    def index() -> Any:
        if not static_html_path.exists():
            return (
                "<h1>viz HTML not built yet</h1>"
                "<p>Run <code>rentx report viz</code> first.</p>",
                503,
            )
        return send_file(static_html_path.resolve())

    @app.get("/api/listings")
    def api_listings() -> Any:
        return jsonify(
            {"profiles": profile_names, "listings": markers}
        )

    @app.get("/api/profiles")
    def api_profiles() -> Any:
        return jsonify(profile_names)

    @app.get("/api/bookmarks")
    def api_bookmarks_list() -> Any:
        return jsonify(bookmarks.list())

    @app.post("/api/bookmarks/<id_prefix>")
    def api_bookmark_add(id_prefix: str) -> Any:
        if id_prefix not in by_prefix:
            abort(404, description="unknown id_prefix")
        added = bookmarks.add(id_prefix)
        return jsonify({"id_prefix": id_prefix, "bookmarked": True, "added": added})

    @app.delete("/api/bookmarks/<id_prefix>")
    def api_bookmark_remove(id_prefix: str) -> Any:
        removed = bookmarks.remove(id_prefix)
        return jsonify({"id_prefix": id_prefix, "bookmarked": False, "removed": removed})

    @app.delete("/api/bookmarks")
    def api_bookmark_clear() -> Any:
        n = bookmarks.clear()
        return jsonify({"cleared": n})

    @app.get("/api/emails_sent")
    def api_emails_sent_list() -> Any:
        return jsonify(emails_sent.list())

    @app.post("/api/emails_sent/<id_prefix>")
    def api_emails_sent_add(id_prefix: str) -> Any:
        if id_prefix not in by_prefix:
            abort(404, description="unknown id_prefix")
        added = emails_sent.add(id_prefix)
        return jsonify({"id_prefix": id_prefix, "sent": True, "added": added})

    @app.delete("/api/emails_sent/<id_prefix>")
    def api_emails_sent_remove(id_prefix: str) -> Any:
        removed = emails_sent.remove(id_prefix)
        return jsonify({"id_prefix": id_prefix, "sent": False, "removed": removed})

    @app.delete("/api/emails_sent")
    def api_emails_sent_clear() -> Any:
        n = emails_sent.clear()
        return jsonify({"cleared": n})

    @app.get("/api/agent_reviews")
    def api_agent_reviews() -> Any:
        if not agent_reviews_path.exists():
            return jsonify({"error": "agent reviews file not found"}), 404
        try:
            data = json.loads(agent_reviews_path.read_text())
        except (json.JSONDecodeError, OSError) as e:
            return jsonify({"error": f"failed to load: {e}"}), 500
        return jsonify(data)

    @app.get("/api/bookmarks/export")
    def api_bookmarks_export() -> Any:
        ids = bookmarks.list()
        out = []
        for lid in ids:
            m = by_prefix.get(lid)
            if not m:
                continue
            out.append(
                {
                    "id_prefix": m["id_prefix"],
                    "name": m.get("name"),
                    "address": m.get("address"),
                    "source": m.get("source"),
                    "url": m.get("url"),
                    "min_price": m.get("min_price"),
                    "max_price": m.get("max_price"),
                    "avg_rating": m.get("avg_rating"),
                    "review_count": m.get("review_count"),
                    "crime_safety": m.get("crime_safety"),
                    "scores": m.get("scores", {}),
                }
            )
        resp = jsonify(out)
        resp.headers["Content-Disposition"] = (
            'attachment; filename="rentx_bookmarks.json"'
        )
        return resp

    @app.get("/photos/<prefix>/<path:filename>")
    def photos(prefix: str, filename: str) -> Any:
        # Guard against path traversal — only allow flat per-listing dirs.
        if "/" in prefix or ".." in prefix or ".." in filename:
            abort(400)
        listing_dir = photos_dir_abs / prefix
        if not listing_dir.exists() or not listing_dir.is_dir():
            abort(404)
        return send_from_directory(listing_dir, filename)

    # Mirror the static viz's relative photo paths. The static HTML embeds
    # ``../raw/zillow/photos/<prefix>/<file>``; when served from ``/`` that
    # resolves to ``/raw/zillow/photos/...``. Same for apartments.com.
    raw_dir_abs = (photos_dir.parent.parent.parent / "raw").resolve()

    @app.get("/raw/<path:filepath>")
    def raw_passthrough(filepath: str) -> Any:
        if ".." in filepath:
            abort(400)
        full = (raw_dir_abs / filepath).resolve()
        try:
            full.relative_to(raw_dir_abs)
        except ValueError:
            abort(400)
        if not full.exists() or not full.is_file():
            abort(404)
        return send_file(full)

    @app.errorhandler(404)
    def _not_found(_e):  # noqa: ANN001
        return jsonify(error="not found"), 404

    return app


def _run(host: str, port: int, **kwargs: Any) -> None:
    app = create_app(**kwargs)
    log.info("server.run", url=f"http://{host}:{port}")
    app.run(host=host, port=port, debug=False, use_reloader=False)
