from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

import pandas as pd

from rentx.common.logging_setup import log

PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def _is_nan(x: Any) -> bool:
    return isinstance(x, float) and math.isnan(x)


def _coerce_float(x: Any) -> float | None:
    if x is None or _is_nan(x):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _coerce_int(x: Any) -> int | None:
    f = _coerce_float(x)
    return int(f) if f is not None else None


def _first_photo(photos_dir: Path, lid_prefix: str) -> str | None:
    d = photos_dir / lid_prefix
    if not d.exists():
        return None
    for p in sorted(d.iterdir()):
        if p.is_file() and p.suffix.lower() in PHOTO_EXTS:
            return p.name
    return None


def _row_to_marker(
    r: dict[str, Any], photos_dir: Path
) -> dict[str, Any] | None:
    lat = _coerce_float(r.get("lat"))
    lng = _coerce_float(r.get("lng"))
    if lat is None or lng is None:
        return None

    raw_units = r.get("units")
    units: list[Any] = (
        list(raw_units) if hasattr(raw_units, "__iter__") and raw_units is not None else []
    )
    prices: list[int] = []
    beds: list[int] = []
    for u in units:
        if not isinstance(u, dict):
            continue
        p = _coerce_int(u.get("price"))
        if p:
            prices.append(p)
        b = _coerce_int(u.get("bed"))
        if b is not None:
            beds.append(b)

    lid = str(r.get("listing_id") or "")
    prefix = lid[:16]
    photo_name = _first_photo(photos_dir, prefix)

    return {
        "id_prefix": prefix,
        "source": r.get("source") or "unknown",
        "name": r.get("name") or r.get("address") or "Listing",
        "address": r.get("address") or "",
        "lat": lat,
        "lng": lng,
        "url": r.get("url") or "",
        "unit_count": len(units),
        "min_price": min(prices) if prices else None,
        "max_price": max(prices) if prices else None,
        "min_bed": min(beds) if beds else None,
        "max_bed": max(beds) if beds else None,
        "review_count": _coerce_int(r.get("review_count")) or 0,
        "avg_rating": _coerce_float(r.get("avg_rating")),
        "sentiment_mean": _coerce_float(r.get("sentiment_mean")),
        "top_topics": [
            str(t) for t in (r.get("top_topics") if r.get("top_topics") is not None else [])
        ],
        "agent_email_status": r.get("agent_email_status") or "none",
        "photo_name": photo_name,
    }


def _attach_scores(
    markers: list[dict[str, Any]], multi_path: Path
) -> tuple[list[dict[str, Any]], list[str]]:
    """Merge per-profile scores from ``ranked_multi.parquet`` into markers.

    Returns (markers, profile_names). Each marker grows a ``scores`` dict.
    Listings absent from the rank file (e.g. dropped by cat filter) get
    ``scores = {}``.
    """
    if not multi_path.exists():
        return markers, []
    df = pd.read_parquet(multi_path)
    score_cols = [c for c in df.columns if c.startswith("score_")]
    rank_cols = [c for c in df.columns if c.startswith("rank_")]
    profile_names = [c[len("score_"):] for c in score_cols]
    by_id: dict[str, dict[str, Any]] = {}
    for row in df.to_dict(orient="records"):
        lid = str(row.get("listing_id") or "")
        scores: dict[str, Any] = {}
        for c in score_cols:
            v = row.get(c)
            if v is not None and not (isinstance(v, float) and math.isnan(v)):
                scores[c[len("score_"):]] = float(v)
        ranks: dict[str, Any] = {}
        for c in rank_cols:
            v = row.get(c)
            if v is not None and not (isinstance(v, float) and math.isnan(v)):
                ranks[c[len("rank_"):]] = int(v)
        crime = row.get("crime_safety")
        by_id[lid] = {
            "scores": scores,
            "ranks": ranks,
            "crime_safety": (
                int(crime) if crime is not None
                and not (isinstance(crime, float) and math.isnan(crime))
                else None
            ),
        }
    for m in markers:
        full_id = m["id_prefix"] + "_full"  # placeholder if needed
        # The rank file is keyed by full listing_id. Markers carry id_prefix
        # (16 chars). Match by prefix instead.
        for lid, info in by_id.items():
            if lid.startswith(m["id_prefix"]):
                m["scores"] = info["scores"]
                m["ranks"] = info["ranks"]
                if info["crime_safety"] is not None:
                    m["crime_safety"] = info["crime_safety"]
                break
        else:
            m["scores"] = {}
            m["ranks"] = {}
        del full_id
    return markers, profile_names


def build_viz(
    in_path: Path,
    out_path: Path,
    photos_dir: Path,
    multi_path: Path | None = None,
) -> int:
    """Read enriched listings, write a self-contained Leaflet/OSM viz.

    When ``multi_path`` exists, per-profile scores are merged into each
    marker so the viz can offer a profile selector that re-colors and
    re-orders the map.

    Returns marker count.
    """
    df = pd.read_parquet(in_path)
    markers: list[dict[str, Any]] = []
    for r in df.to_dict(orient="records"):
        m = _row_to_marker(r, photos_dir)
        if m:
            markers.append(m)

    profile_names: list[str] = []
    if multi_path is not None:
        markers, profile_names = _attach_scores(markers, multi_path)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    rel_photos = os.path.relpath(photos_dir, start=out_path.parent)
    html = (
        _TEMPLATE.replace("__DATA__", json.dumps(markers))
        .replace("__PHOTOS_BASE__", json.dumps(rel_photos))
        .replace("__PROFILES__", json.dumps(profile_names))
    )
    out_path.write_text(html, encoding="utf-8")
    log.info(
        "viz.write",
        path=str(out_path),
        markers=len(markers),
        skipped_no_geo=len(df) - len(markers),
        profiles=profile_names,
    )
    return len(markers)


# Inline Leaflet/OSM viz. All scraped strings render via DOM textContent —
# never via innerHTML — so a malicious building name can't inject script.
_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>RentX listings</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
  integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin="">
<style>
  html, body { margin: 0; height: 100%; font-family: system-ui, sans-serif; }
  #header { display: flex; align-items: center; gap: 16px;
    padding: 8px 14px; border-bottom: 1px solid #ddd; background: #fff;
    height: 44px; box-sizing: border-box; }
  #header .brand { font-weight: 600; font-size: 14px; color: #333; }
  #tabs { display: flex; gap: 4px; }
  #tabs .tab { font-size: 13px; padding: 6px 14px; border: 1px solid #ddd;
    background: #f6f6f6; border-radius: 4px; cursor: pointer;
    color: #444; font-weight: 500; }
  #tabs .tab:hover { background: #eef3fa; }
  #tabs .tab.active { background: #2c3e50; color: #fff; border-color: #2c3e50; }
  #content { height: calc(100vh - 44px); }
  .page { display: none; height: 100%; }
  .page.active { display: block; }
  #map-page.active { display: grid; grid-template-columns: 320px 1fr; }
  #side { overflow-y: auto; border-right: 1px solid #ddd; padding: 12px; background: #fafafa; }
  #side h1 { font-size: 16px; margin: 0 0 8px; }
  #side input { width: 100%; padding: 6px; box-sizing: border-box; margin-bottom: 8px; }
  #stats { font-size: 12px; color: #555; margin-bottom: 8px; }
  #list { font-size: 13px; }
  .card { padding: 6px 8px; border-bottom: 1px solid #eee; cursor: pointer; }
  .card:hover { background: #f0f5ff; }
  .card .nm { font-weight: 600; }
  .card .ad { color: #666; font-size: 11px; }
  .card .pr { color: #2c3e50; }
  #map { height: 100%; }
  #reviews-page { overflow-y: auto; padding: 18px 22px; box-sizing: border-box;
    background: #fafafa; }
  #reviews-page .page-h1 { font-size: 20px; margin: 0 0 4px; }
  #reviews-page .page-sub { color: #666; font-size: 13px; margin-bottom: 16px; }
  .notes-box { background: #fff; border: 1px solid #e0e6ee; border-left: 4px solid #2c3e50;
    padding: 10px 14px; border-radius: 4px; margin-bottom: 22px; }
  .notes-box h3 { margin: 0 0 8px; font-size: 14px; color: #2c3e50; }
  .notes-box ul { margin: 0; padding-left: 20px; }
  .notes-box li { font-size: 13px; line-height: 1.5; margin: 3px 0; color: #333; }
  .tier-section { margin-bottom: 22px; }
  .tier-section h2 { font-size: 16px; margin: 0 0 10px;
    padding-bottom: 4px; border-bottom: 2px solid #e0e6ee; color: #2c3e50; }
  .rev-card { background: #fff; border: 1px solid #e0e6ee; border-radius: 6px;
    padding: 14px 16px; margin-bottom: 12px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
  .rev-card .head { display: flex; align-items: baseline; flex-wrap: wrap;
    gap: 8px; margin-bottom: 6px; }
  .rev-card .name { font-size: 15px; font-weight: 600; color: #2c3e50; }
  .rev-card .addr { font-size: 12px; color: #888; }
  .rev-card .tier-badge { font-size: 11px; padding: 2px 8px; border-radius: 3px;
    font-weight: 600; letter-spacing: 0.3px; }
  .tier-A { background: #d6f5d6; color: #1e6b1e; }
  .tier-B { background: #fff3cd; color: #8a6d3b; }
  .tier-C { background: #fde2cf; color: #9c4a13; }
  .tier-X { background: #eee; color: #666; }
  .rev-card .stats-row { font-size: 12px; color: #555; margin-bottom: 8px; }
  .rev-card .stats-row strong { color: #2c3e50; }
  .rev-card .headline { font-size: 13px; font-style: italic; color: #444;
    margin-bottom: 10px; }
  .rev-card .field { margin: 6px 0; font-size: 13px; line-height: 1.5; }
  .rev-card .field-label { font-weight: 600; color: #2c3e50; display: inline-block;
    min-width: 90px; }
  .rev-card .chip-row { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
  .chip { display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 10px;
    background: #eef3fa; color: #2c3e50; }
  .chip.warn { background: #ffe9d6; color: #8a4b13; }
  .verdict { background: #f4f8fc; border-left: 3px solid #2c3e50; padding: 8px 10px;
    margin-top: 10px; font-size: 13px; color: #2c3e50; }
  .open-on-map { font-size: 11px; padding: 3px 8px; border: 1px solid #ddd;
    background: #fff; border-radius: 3px; cursor: pointer; color: #2c3e50; margin-left: auto; }
  .open-on-map:hover { background: #eef3fa; }
  .review-empty { color: #888; font-size: 13px; padding: 20px; text-align: center; }
  .contact-row { font-size: 12px; color: #555; margin: 6px 0 2px; }
  .contact-row a { color: #2c3e50; }
  .email-box { margin-top: 12px; border: 1px solid #d8dde6; border-radius: 5px;
    background: #fbfcfe; }
  .email-box summary { cursor: pointer; padding: 8px 12px; font-size: 13px;
    font-weight: 600; color: #2c3e50; user-select: none;
    display: flex; align-items: center; gap: 8px; list-style: none; }
  .email-box summary::-webkit-details-marker { display: none; }
  .email-box summary::before { content: "▸"; font-size: 11px; color: #888;
    transition: transform 0.15s; }
  .email-box[open] summary::before { transform: rotate(90deg); }
  .email-box .em-body { padding: 0 12px 12px; }
  .email-box .em-line { font-size: 12px; color: #666; margin: 6px 0 2px; }
  .email-box .em-subject { font-size: 13px; font-weight: 600; color: #2c3e50;
    margin-bottom: 6px; }
  .email-box pre.em-text { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
    font-size: 12px; line-height: 1.55; color: #2c3e50;
    background: #fff; border: 1px solid #e6eaf0; border-radius: 4px;
    padding: 10px 12px; margin: 0; white-space: pre-wrap; word-break: break-word; }
  .em-actions { display: flex; gap: 6px; margin-top: 8px; }
  .em-actions button { font-size: 11px; padding: 4px 10px; border: 1px solid #d8dde6;
    background: #fff; border-radius: 3px; cursor: pointer; color: #2c3e50; }
  .em-actions button:hover { background: #eef3fa; }
  .em-actions .copied { background: #d6f5d6; border-color: #1e6b1e; color: #1e6b1e; }
  .email-box.sent { border-color: #1e6b1e; background: #f4fbf4; }
  .email-box.sent summary { color: #1e6b1e; }
  .sent-toggle { margin-left: auto; display: flex; align-items: center;
    gap: 5px; font-size: 12px; font-weight: 500; color: #555; }
  .sent-toggle input { margin: 0; cursor: pointer; }
  .sent-stamp { font-size: 11px; color: #1e6b1e; font-weight: 600;
    background: #d6f5d6; padding: 1px 6px; border-radius: 3px; margin-left: 6px; }
  .user-fields { background: #fff; border: 1px solid #e0e6ee; border-radius: 5px;
    padding: 12px 14px; margin-bottom: 18px; }
  .user-fields h3 { margin: 0 0 8px; font-size: 13px; color: #2c3e50; }
  .user-fields .uf-row { display: flex; flex-wrap: wrap; gap: 10px; }
  .user-fields label { display: flex; flex-direction: column; flex: 1 1 180px;
    font-size: 11px; color: #666; }
  .user-fields input { padding: 6px 8px; font-size: 13px;
    border: 1px solid #d8dde6; border-radius: 3px; margin-top: 2px;
    font-family: inherit; }
  .user-fields .uf-hint { font-size: 11px; color: #888; margin-top: 6px; }
  .popup { font-size: 13px; max-width: 240px; }
  .popup h3 { margin: 0 0 4px; font-size: 14px; }
  .popup .addr { color: #666; font-size: 11px; margin-bottom: 4px; }
  .popup .row { margin: 2px 0; }
  .popup img { max-width: 220px; max-height: 150px; display: block; margin: 6px 0; border-radius: 4px; }
  .topic { display: inline-block; padding: 1px 6px; background: #e8eef9; color: #2a4a8b;
           border-radius: 3px; font-size: 10px; margin: 1px 2px 0 0; }
  .badge { display: inline-block; padding: 1px 6px; border-radius: 3px; font-size: 10px; margin-left: 4px; }
  .badge.direct { background: #d6f5d6; color: #1e6b1e; }
  .badge.form_only { background: #fff3cd; color: #8a6d3b; }
  .badge.none { background: #eee; color: #666; }
  .src { display: inline-block; padding: 1px 6px; border-radius: 3px; font-size: 10px; margin-right: 4px;
         background: #eef0f5; color: #2c3e50; font-weight: 600; }
  .src.zillow { background: #006aff; color: #fff; }
  .src.apartmentscom { background: #e67e22; color: #fff; }
  .src.gmaps { background: #34a853; color: #fff; }
  .src-filters { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }
  .src-filters label { font-size: 11px; padding: 2px 6px; background: #fff;
    border: 1px solid #ddd; border-radius: 3px; cursor: pointer; user-select: none; }
  .src-filters input { vertical-align: middle; margin-right: 3px; }
  .bm-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
    margin-bottom: 8px; font-size: 12px; }
  .bm-bar button { font-size: 11px; padding: 3px 8px; border: 1px solid #ddd;
    background: #fff; border-radius: 3px; cursor: pointer; }
  .bm-bar button:hover { background: #f0f5ff; }
  .bm-toggle { cursor: pointer; user-select: none; font-size: 14px; line-height: 1;
    background: none; border: none; padding: 0 2px; color: #bbb; }
  .bm-toggle.on { color: #f1c40f; }
  .card { display: flex; align-items: flex-start; gap: 6px; }
  .card.bookmarked { background: #fffbe6; border-left: 3px solid #f1c40f; padding-left: 5px; }
  .card-body { flex: 1; min-width: 0; }
  .legend { background: #fff; padding: 6px 10px; border-radius: 4px;
            box-shadow: 0 1px 4px rgba(0,0,0,.2); font-size: 12px; }
  .legend .sw { display: inline-block; width: 12px; height: 12px;
                border-radius: 50%; margin-right: 6px; vertical-align: middle; border: 1px solid #222; }
</style>
</head>
<body>
<header id="header">
  <span class="brand">RentX</span>
  <div id="tabs">
    <button type="button" class="tab active" data-tab="map">Map</button>
    <button type="button" class="tab" data-tab="reviews">Agent Reviews</button>
  </div>
</header>
<div id="content">
  <div id="map-page" class="page active">
    <aside id="side">
      <h1>RentX listings</h1>
      <div id="profile-row" class="src-filters"></div>
      <input id="q" placeholder="filter by name / address">
      <div id="src-filters" class="src-filters"></div>
      <div id="bm-bar" class="bm-bar"></div>
      <div id="stats"></div>
      <div id="list"></div>
    </aside>
    <div id="map"></div>
  </div>
  <div id="reviews-page" class="page">
    <div id="reviews-content">
      <div class="review-empty">loading agent reviews…</div>
    </div>
  </div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
  integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<script>
  const LISTINGS = __DATA__;
  const PHOTOS_BASE = __PHOTOS_BASE__;
  const PROFILES = __PROFILES__;
  let activeProfile = PROFILES.length ? PROFILES[0] : null;
  // "rank" colors markers by current profile's score; "price" colors by min_price.
  // Default to rank when profiles exist; otherwise price.
  let colorMode = PROFILES.length ? "rank" : "price";

  // Bookmarks: try the Flask API first ("/api/bookmarks"); if it 404s
  // (i.e. we're being served as a static file), fall back to localStorage.
  // Either way, we keep an in-memory ``Set`` of id_prefixes that's the
  // source of truth for the UI.
  const BM_KEY = "rentx.bookmarks";
  let bookmarkBackend = "local"; // "api" once we confirm /api/bookmarks works

  function lsLoad() {
    try {
      const raw = window.localStorage.getItem(BM_KEY);
      return new Set(raw ? JSON.parse(raw) : []);
    } catch (_) {
      return new Set();
    }
  }
  function lsSave(set) {
    try {
      window.localStorage.setItem(BM_KEY, JSON.stringify([...set]));
    } catch (_) { /* private mode / quota — silent */ }
  }

  let bookmarks = lsLoad();
  let bookmarksOnly = false;

  // ----- User profile (name / phone / email) for email substitution -----
  const UP_KEY = "rentx.userProfile";
  function userProfileLoad() {
    try {
      const raw = window.localStorage.getItem(UP_KEY);
      const o = raw ? JSON.parse(raw) : {};
      return { name: o.name || "", phone: o.phone || "", email: o.email || "" };
    } catch (_) {
      return { name: "", phone: "", email: "" };
    }
  }
  function userProfileSave(p) {
    try { window.localStorage.setItem(UP_KEY, JSON.stringify(p)); } catch (_) {}
  }
  let userProfile = userProfileLoad();

  // Server-backed set of id_prefixes whose inquiry emails have been marked
  // sent. Mirrors the bookmark backend pattern: try the API on load; if it
  // 404s, fall back to localStorage.
  const SENT_KEY = "rentx.emailsSent";
  let emailsSentBackend = "local";
  function sentLsLoad() {
    try {
      const raw = window.localStorage.getItem(SENT_KEY);
      return new Set(raw ? JSON.parse(raw) : []);
    } catch (_) { return new Set(); }
  }
  function sentLsSave(set) {
    try { window.localStorage.setItem(SENT_KEY, JSON.stringify([...set])); } catch (_) {}
  }
  let emailsSent = sentLsLoad();
  async function detectEmailsSentBackend() {
    try {
      const r = await fetch("/api/emails_sent", { method: "GET" });
      if (!r.ok) return;
      const list = await r.json();
      if (!Array.isArray(list)) return;
      emailsSentBackend = "api";
      emailsSent = new Set(list);
      // Push any local-only marks up to the server.
      const local = sentLsLoad();
      for (const id of local) {
        if (!emailsSent.has(id)) {
          await fetch("/api/emails_sent/" + encodeURIComponent(id), { method: "POST" });
          emailsSent.add(id);
        }
      }
      refreshSentUI();
    } catch (_) { /* server unreachable — stay local */ }
  }
  async function emailMarkSent(id, sent) {
    if (sent) emailsSent.add(id); else emailsSent.delete(id);
    if (emailsSentBackend === "api") {
      try {
        await fetch("/api/emails_sent/" + encodeURIComponent(id),
          { method: sent ? "POST" : "DELETE" });
      } catch (_) {}
    } else {
      sentLsSave(emailsSent);
    }
  }

  // Email-box DOM nodes registered for sent-state UI updates.
  const sentToggleNodes = [];
  function refreshSentUI() {
    for (const { id, box, checkbox, stamp } of sentToggleNodes) {
      const isSent = emailsSent.has(id);
      box.classList.toggle("sent", isSent);
      checkbox.checked = isSent;
      stamp.style.display = isSent ? "" : "none";
    }
  }

  function applyProfile(text) {
    if (!text) return text;
    return text
      .replace(/\\[Your name\\]/g, userProfile.name || "[Your name]")
      .replace(/\\[Your phone\\]/g, userProfile.phone || "[Your phone]")
      .replace(/\\[Your email\\]/g, userProfile.email || "[Your email]");
  }

  async function detectBookmarkBackend() {
    try {
      const r = await fetch("/api/bookmarks", { method: "GET" });
      if (!r.ok) return;
      const list = await r.json();
      if (!Array.isArray(list)) return;
      bookmarkBackend = "api";
      bookmarks = new Set(list);
      // First-time user: if localStorage has bookmarks the API doesn't, push them.
      const local = lsLoad();
      for (const id of local) {
        if (!bookmarks.has(id)) {
          await fetch("/api/bookmarks/" + encodeURIComponent(id), { method: "POST" });
          bookmarks.add(id);
        }
      }
      rebuildPopups();
      render(qEl.value);
      updateBookmarkBar();
    } catch (_) {
      // No backend reachable — stick with localStorage.
    }
  }

  async function bmAdd(id) {
    bookmarks.add(id);
    if (bookmarkBackend === "api") {
      try { await fetch("/api/bookmarks/" + encodeURIComponent(id), { method: "POST" }); }
      catch (_) {}
    } else { lsSave(bookmarks); }
  }
  async function bmRemove(id) {
    bookmarks.delete(id);
    if (bookmarkBackend === "api") {
      try { await fetch("/api/bookmarks/" + encodeURIComponent(id), { method: "DELETE" }); }
      catch (_) {}
    } else { lsSave(bookmarks); }
  }
  async function bmClear() {
    bookmarks.clear();
    if (bookmarkBackend === "api") {
      try { await fetch("/api/bookmarks", { method: "DELETE" }); }
      catch (_) {}
    } else { lsSave(bookmarks); }
  }

  function priceColor(p) {
    if (p == null) return "#888";
    if (p < 1000) return "#2ecc71";
    if (p < 1500) return "#f1c40f";
    if (p < 2200) return "#e67e22";
    return "#e74c3c";
  }
  function scoreColor(s) {
    // Cool→warm gradient on a 0..1 scale. >=0.7 = green, 0.5 = yellow,
    // <=0.35 = red. Anything outside [0,1] gets clamped first.
    if (s == null) return "#888";
    const t = Math.max(0, Math.min(1, s));
    const stops = [
      [0.00, [231, 76, 60]],   // red
      [0.35, [230, 126, 34]],  // orange
      [0.55, [241, 196, 15]],  // yellow
      [0.75, [46, 204, 113]],  // green
      [1.00, [22, 160, 133]],  // teal
    ];
    for (let i = 1; i < stops.length; i++) {
      if (t <= stops[i][0]) {
        const [a0, ca] = [stops[i - 1][0], stops[i - 1][1]];
        const [a1, cb] = [stops[i][0], stops[i][1]];
        const u = (t - a0) / Math.max(0.0001, a1 - a0);
        const c = ca.map((v, k) => Math.round(v + (cb[k] - v) * u));
        return "rgb(" + c.join(",") + ")";
      }
    }
    return "#16a085";
  }
  function listingScore(l) {
    return activeProfile && l.scores ? l.scores[activeProfile] ?? null : null;
  }
  function listingRank(l) {
    return activeProfile && l.ranks ? l.ranks[activeProfile] ?? null : null;
  }
  function markerColor(l) {
    if (colorMode === "rank" && activeProfile) {
      return scoreColor(listingScore(l));
    }
    return priceColor(l.min_price);
  }
  function fmtPrice(min, max) {
    if (min == null) return "no price";
    if (min === max) return "$" + min.toLocaleString();
    return "$" + min.toLocaleString() + " – $" + max.toLocaleString();
  }
  function fmtBeds(min, max) {
    if (min == null) return "";
    if (min === max) return min === 0 ? "studio" : min + "br";
    return min + "–" + max + "br";
  }
  function bookmarkButton(l, onChange) {
    const btn = el("button", {
      class: "bm-toggle" + (bookmarks.has(l.id_prefix) ? " on" : ""),
      title: bookmarks.has(l.id_prefix) ? "Remove bookmark" : "Bookmark this place",
    });
    btn.textContent = bookmarks.has(l.id_prefix) ? "★" : "☆";
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (bookmarks.has(l.id_prefix)) await bmRemove(l.id_prefix);
      else await bmAdd(l.id_prefix);
      btn.textContent = bookmarks.has(l.id_prefix) ? "★" : "☆";
      btn.classList.toggle("on", bookmarks.has(l.id_prefix));
      btn.title = bookmarks.has(l.id_prefix) ? "Remove bookmark" : "Bookmark this place";
      if (onChange) onChange();
    });
    return btn;
  }

  function el(tag, attrs, ...children) {
    const e = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (k === "class") e.className = v;
        else if (k === "text") e.textContent = v;
        else e.setAttribute(k, v);
      }
    }
    for (const c of children) {
      if (c == null) continue;
      e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return e;
  }

  const map = L.map("map", { preferCanvas: true });
  // CartoDB Positron — no API key, no Referer required (OSM's own tile
  // server blocks empty Referer headers, which makes file:// loads fail).
  L.tileLayer(
    "https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png",
    {
      subdomains: "abcd",
      attribution:
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors '
        + '&copy; <a href="https://carto.com/attributions">CARTO</a>',
      maxZoom: 19,
    }
  ).addTo(map);

  const PRICE_LEGEND = [
    ["#2ecc71", "under $1000"],
    ["#f1c40f", "$1000–1499"],
    ["#e67e22", "$1500–2199"],
    ["#e74c3c", "$2200+"],
    ["#888", "unknown"],
  ];
  // Score legend uses the same gradient as ``scoreColor`` at fixed bands.
  const SCORE_LEGEND = [
    ["#16a085", "score ≥ 0.75"],
    ["#2ecc71", "0.55–0.75"],
    ["#f1c40f", "0.45–0.55"],
    ["#e67e22", "0.35–0.45"],
    ["#e74c3c", "< 0.35"],
    ["#888", "unranked"],
  ];

  let legendDiv = null;
  function renderLegend() {
    if (!legendDiv) return;
    while (legendDiv.firstChild) legendDiv.removeChild(legendDiv.firstChild);
    const items = (colorMode === "rank" && activeProfile) ? SCORE_LEGEND : PRICE_LEGEND;
    const title = (colorMode === "rank" && activeProfile)
      ? activeProfile + " score" : "price";
    legendDiv.appendChild(el("div", {
      style: "font-weight:600;margin-bottom:3px",
      text: "color: " + title,
    }));
    for (const [col, label] of items) {
      const row = el("div", null,
        el("span", { class: "sw", style: "background:" + col }),
        " " + label);
      legendDiv.appendChild(row);
    }
  }
  function updateLegend() { renderLegend(); }
  const legend = L.control({ position: "bottomright" });
  legend.onAdd = () => {
    legendDiv = L.DomUtil.create("div", "legend");
    renderLegend();
    return legendDiv;
  };
  legend.addTo(map);

  const SOURCE_LABEL = {
    zillow: "Zillow",
    apartmentscom: "Apartments.com",
    gmaps: "Google Maps",
  };

  function popupNode(l) {
    const wrap = el("div", { class: "popup" });
    const h = el("h3", null);
    h.appendChild(bookmarkButton(l, () => {
      // Refresh sidebar in case we're in bookmarks-only mode.
      render(qEl.value);
      updateBookmarkBar();
    }));
    h.appendChild(document.createTextNode(" "));
    h.appendChild(el("span", { class: "src " + l.source, text: SOURCE_LABEL[l.source] || l.source }));
    h.appendChild(document.createTextNode(" " + l.name + " "));
    h.appendChild(el("span", { class: "badge " + l.agent_email_status, text: l.agent_email_status }));
    wrap.appendChild(h);
    wrap.appendChild(el("div", { class: "addr", text: l.address }));
    const beds = fmtBeds(l.min_bed, l.max_bed);
    const priceLine = el("div", { class: "row" });
    const strong = el("strong", { text: fmtPrice(l.min_price, l.max_price) });
    priceLine.appendChild(strong);
    let suffix = "";
    if (beds) suffix += " · " + beds;
    suffix += " · " + l.unit_count + " units";
    priceLine.appendChild(document.createTextNode(suffix));
    wrap.appendChild(priceLine);
    if (l.review_count) {
      let rv = l.review_count + " reviews";
      if (l.avg_rating != null) rv += " · " + l.avg_rating.toFixed(1) + "/5";
      if (l.sentiment_mean != null) rv += " · sent " + l.sentiment_mean.toFixed(2);
      wrap.appendChild(el("div", { class: "row", text: rv }));
    }
    if (l.crime_safety != null) {
      wrap.appendChild(el("div", { class: "row",
        text: "neighborhood safety: " + l.crime_safety + "/9" }));
    }
    if (activeProfile && l.scores && l.scores[activeProfile] != null) {
      const s = l.scores[activeProfile];
      const rk = l.ranks ? l.ranks[activeProfile] : null;
      let txt = activeProfile + " score: " + s.toFixed(3);
      if (rk != null) txt += "  (rank #" + rk + ")";
      wrap.appendChild(el("div", { class: "row", text: txt }));
    }
    if (l.top_topics && l.top_topics.length) {
      const row = el("div", { class: "row" });
      for (const t of l.top_topics) {
        row.appendChild(el("span", { class: "topic", text: t }));
      }
      wrap.appendChild(row);
    }
    if (l.photo_name) {
      const img = el("img", {
        loading: "lazy",
        src: PHOTOS_BASE + "/" + l.id_prefix + "/" + l.photo_name,
        alt: "",
      });
      wrap.appendChild(img);
    }
    if (l.url) {
      const linkText = "view on " + (SOURCE_LABEL[l.source] || l.source);
      const link = el("a", { href: l.url, target: "_blank", rel: "noopener", text: linkText });
      const row = el("div", { class: "row" });
      row.appendChild(link);
      wrap.appendChild(row);
    }
    return wrap;
  }

  const markersById = {};
  const allMarkers = [];
  for (const l of LISTINGS) {
    const m = L.circleMarker([l.lat, l.lng], {
      radius: 7,
      fillColor: markerColor(l),
      color: "#222",
      weight: 1,
      fillOpacity: 0.85,
    }).addTo(map);
    m.bindPopup(popupNode(l));
    markersById[l.id_prefix] = m;
    allMarkers.push({ marker: m, listing: l });
  }

  function recolorMarkers() {
    for (const { marker, listing } of allMarkers) {
      marker.setStyle({ fillColor: markerColor(listing) });
    }
  }
  function rebuildPopups() {
    for (const { marker, listing } of allMarkers) {
      marker.setPopupContent(popupNode(listing));
    }
  }

  if (allMarkers.length) {
    const group = L.featureGroup(allMarkers.map((x) => x.marker));
    map.fitBounds(group.getBounds().pad(0.05));
  } else {
    map.setView([32.2, -110.9], 11);
  }

  const listEl = document.getElementById("list");
  const statsEl = document.getElementById("stats");
  const qEl = document.getElementById("q");
  const srcFiltersEl = document.getElementById("src-filters");
  const profileRowEl = document.getElementById("profile-row");
  const bmBarEl = document.getElementById("bm-bar");

  function downloadJSON(filename, obj) {
    const blob = new Blob([JSON.stringify(obj, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
  }

  // Bookmark bar: toggle, count, export, clear.
  let bmCountSpan = null;
  let bmToggleLbl = null;
  function buildBookmarkBar() {
    const onlyLabel = el("label");
    const cb = el("input", { type: "checkbox" });
    cb.checked = bookmarksOnly;
    cb.addEventListener("change", () => {
      bookmarksOnly = cb.checked;
      render(qEl.value);
    });
    bmToggleLbl = onlyLabel;
    onlyLabel.appendChild(cb);
    onlyLabel.appendChild(document.createTextNode(" bookmarks only"));
    bmBarEl.appendChild(onlyLabel);

    bmCountSpan = el("span", { style: "color:#666" });
    bmBarEl.appendChild(bmCountSpan);

    const exportBtn = el("button", { type: "button", text: "export" });
    exportBtn.addEventListener("click", async () => {
      if (bookmarkBackend === "api") {
        // Server returns full per-listing details for the saved set.
        window.location.href = "/api/bookmarks/export";
        return;
      }
      const dump = LISTINGS
        .filter((l) => bookmarks.has(l.id_prefix))
        .map((l) => ({
          id_prefix: l.id_prefix,
          name: l.name,
          address: l.address,
          source: l.source,
          url: l.url,
          min_price: l.min_price,
          max_price: l.max_price,
          avg_rating: l.avg_rating,
          review_count: l.review_count,
          crime_safety: l.crime_safety,
          scores: l.scores || {},
        }));
      downloadJSON("rentx_bookmarks.json", dump);
    });
    bmBarEl.appendChild(exportBtn);

    const clearBtn = el("button", { type: "button", text: "clear all" });
    clearBtn.addEventListener("click", async () => {
      if (bookmarks.size === 0) return;
      if (!confirm("Remove all " + bookmarks.size + " bookmarks?")) return;
      await bmClear();
      // Re-render so star icons reset everywhere.
      rebuildPopups();
      render(qEl.value);
      updateBookmarkBar();
    });
    bmBarEl.appendChild(clearBtn);

    updateBookmarkBar();
  }
  function updateBookmarkBar() {
    if (bmCountSpan) bmCountSpan.textContent = bookmarks.size + " saved";
  }

  // Profile selector (radio-style buttons). When user clicks one we
  // recolor markers, re-sort the sidebar, and rebuild popups.
  if (PROFILES.length) {
    const headerLbl = el("span", { class: "src", text: "rank by:" });
    profileRowEl.appendChild(headerLbl);
    for (const p of PROFILES) {
      const btn = el("label");
      const rb = el("input", {
        type: "radio",
        name: "profile",
        value: p,
        ...(p === activeProfile ? { checked: "checked" } : {}),
      });
      rb.addEventListener("change", () => {
        if (rb.checked) {
          activeProfile = p;
          recolorMarkers();
          rebuildPopups();
          render(qEl.value);
          updateLegend();
        }
      });
      btn.appendChild(rb);
      btn.appendChild(document.createTextNode(" " + p));
      profileRowEl.appendChild(btn);
    }
    // Color-mode toggle. Forces marker color independent of which profile
    // is active for ranking — useful when you want to scan the map for
    // affordability while still ranking the sidebar by score.
    profileRowEl.appendChild(el("span", { class: "src", text: "color:" }));
    for (const mode of ["rank", "price"]) {
      const lbl = el("label");
      const rb = el("input", {
        type: "radio",
        name: "colormode",
        value: mode,
        ...(mode === colorMode ? { checked: "checked" } : {}),
      });
      rb.addEventListener("change", () => {
        if (rb.checked) {
          colorMode = mode;
          recolorMarkers();
          updateLegend();
        }
      });
      lbl.appendChild(rb);
      lbl.appendChild(document.createTextNode(" " + mode));
      profileRowEl.appendChild(lbl);
    }
  }

  // Build per-source toggles from the data.
  const sourceCounts = {};
  for (const l of LISTINGS) {
    sourceCounts[l.source] = (sourceCounts[l.source] || 0) + 1;
  }
  const enabledSources = new Set(Object.keys(sourceCounts));
  for (const s of Object.keys(sourceCounts).sort()) {
    const lbl = el("label");
    const cb = el("input", { type: "checkbox", checked: "checked", "data-source": s });
    cb.addEventListener("change", () => {
      if (cb.checked) enabledSources.add(s);
      else enabledSources.delete(s);
      render(qEl.value);
    });
    lbl.appendChild(cb);
    lbl.appendChild(el("span", { class: "src " + s, text: SOURCE_LABEL[s] || s }));
    lbl.appendChild(document.createTextNode(" " + sourceCounts[s]));
    srcFiltersEl.appendChild(lbl);
  }

  function buildCard(l) {
    const card = el("div", {
      class: "card" + (bookmarks.has(l.id_prefix) ? " bookmarked" : ""),
    });
    card.appendChild(bookmarkButton(l, () => {
      render(qEl.value);
      updateBookmarkBar();
    }));
    const body = el("div", { class: "card-body" });
    const nameRow = el("div", { class: "nm" });
    const rk = listingRank(l);
    if (rk != null) {
      const badge = el("span", { class: "src", style: "background:#222;color:#fff" });
      badge.textContent = "#" + rk;
      nameRow.appendChild(badge);
      nameRow.appendChild(document.createTextNode(" "));
    }
    nameRow.appendChild(el("span", { class: "src " + l.source, text: SOURCE_LABEL[l.source] || l.source }));
    nameRow.appendChild(document.createTextNode(" " + l.name));
    body.appendChild(nameRow);
    body.appendChild(el("div", { class: "ad", text: l.address }));
    let pr = fmtPrice(l.min_price, l.max_price);
    if (l.review_count) pr += " · " + l.review_count + " rv";
    const score = listingScore(l);
    if (score != null) pr += " · " + activeProfile + " " + score.toFixed(2);
    body.appendChild(el("div", { class: "pr", text: pr }));
    body.addEventListener("click", () => {
      map.setView([l.lat, l.lng], 16);
      markersById[l.id_prefix].openPopup();
    });
    card.appendChild(body);
    return card;
  }

  function render(filterStr) {
    const q = (filterStr || "").trim().toLowerCase();
    let visible = 0;
    while (listEl.firstChild) listEl.removeChild(listEl.firstChild);

    // Sorted view of LISTINGS:
    //   1. bookmarked listings first (so saved places stay visible), then
    //   2. current profile's score (descending; nulls sort last).
    const order = LISTINGS.slice().sort((a, b) => {
      const ba = bookmarks.has(a.id_prefix) ? 1 : 0;
      const bb = bookmarks.has(b.id_prefix) ? 1 : 0;
      if (ba !== bb) return bb - ba;
      const sa = listingScore(a);
      const sb = listingScore(b);
      if (sa == null && sb == null) return 0;
      if (sa == null) return 1;
      if (sb == null) return -1;
      return sb - sa;
    });

    for (const l of order) {
      const sourceMatch = enabledSources.has(l.source);
      const textMatch = !q
        || (l.name || "").toLowerCase().includes(q)
        || (l.address || "").toLowerCase().includes(q);
      const bmMatch = !bookmarksOnly || bookmarks.has(l.id_prefix);
      const match = sourceMatch && textMatch && bmMatch;
      const m = markersById[l.id_prefix];
      if (match) {
        m.setStyle({ opacity: 1, fillOpacity: 0.85 });
        listEl.appendChild(buildCard(l));
        visible++;
      } else {
        m.setStyle({ opacity: 0.1, fillOpacity: 0.1 });
      }
    }
    statsEl.textContent = visible + " of " + LISTINGS.length + " visible";
  }

  qEl.addEventListener("input", (e) => render(e.target.value));
  buildBookmarkBar();
  render("");
  // Probe the server-side API in the background. If reachable, swap
  // bookmarks to the API-backed store and re-render.
  detectBookmarkBackend();

  // ----- Tabs: Map / Agent Reviews -----------------------------------
  const tabButtons = document.querySelectorAll("#tabs .tab");
  const pages = {
    map: document.getElementById("map-page"),
    reviews: document.getElementById("reviews-page"),
  };
  let agentReviewsLoaded = false;

  function switchTab(name) {
    for (const b of tabButtons) {
      b.classList.toggle("active", b.dataset.tab === name);
    }
    for (const k of Object.keys(pages)) {
      pages[k].classList.toggle("active", k === name);
    }
    if (name === "map") {
      // Leaflet measures container at init; if we mounted it hidden it
      // shows tiles half-blank until invalidateSize() runs.
      setTimeout(() => map.invalidateSize(), 0);
    }
    if (name === "reviews" && !agentReviewsLoaded) {
      loadAgentReviews();
      detectEmailsSentBackend();
    }
  }
  for (const b of tabButtons) {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  }

  async function loadAgentReviews() {
    const host = document.getElementById("reviews-content");
    while (host.firstChild) host.removeChild(host.firstChild);
    try {
      const r = await fetch("/api/agent_reviews");
      if (!r.ok) {
        host.appendChild(el("div", {
          class: "review-empty",
          text: "agent reviews unavailable (HTTP " + r.status + ")",
        }));
        return;
      }
      const data = await r.json();
      renderAgentReviews(host, data);
      agentReviewsLoaded = true;
    } catch (e) {
      host.appendChild(el("div", {
        class: "review-empty",
        text: "could not load agent reviews: " + (e && e.message ? e.message : e),
      }));
    }
  }

  const TIER_LABELS = {
    A: "Tier A — Recommend",
    B: "Tier B — Strong with caveats",
    C: "Tier C — Proceed with eyes open",
    X: "Insufficient data",
  };
  const TIER_ORDER = ["A", "B", "C", "X"];

  // All <pre.em-text> nodes whose text should re-render when userProfile changes.
  const emailBodyNodes = [];
  function refreshEmailBodies() {
    for (const { node, original } of emailBodyNodes) {
      node.textContent = applyProfile(original);
    }
  }

  function buildUserFields() {
    const wrap = el("div", { class: "user-fields" });
    wrap.appendChild(el("h3", { text: "Your contact info (used in email signatures)" }));
    const row = el("div", { class: "uf-row" });
    const fields = [
      { key: "name",  label: "Name",  placeholder: "Jane Doe" },
      { key: "phone", label: "Phone", placeholder: "(520) 555-1234" },
      { key: "email", label: "Email", placeholder: "you@example.com" },
    ];
    for (const f of fields) {
      const lbl = el("label");
      lbl.appendChild(document.createTextNode(f.label));
      const inp = el("input", {
        type: f.key === "email" ? "email" : "text",
        placeholder: f.placeholder,
      });
      inp.value = userProfile[f.key] || "";
      inp.addEventListener("input", () => {
        userProfile[f.key] = inp.value.trim();
        userProfileSave(userProfile);
        refreshEmailBodies();
      });
      lbl.appendChild(inp);
      row.appendChild(lbl);
    }
    wrap.appendChild(row);
    wrap.appendChild(el("div", {
      class: "uf-hint",
      text: "Saved locally in your browser. The fields below replace [Your name] / [Your phone] / [Your email] in the email drafts before you copy.",
    }));
    return wrap;
  }

  function renderAgentReviews(host, data) {
    emailBodyNodes.length = 0;  // reset on re-render
    sentToggleNodes.length = 0;
    host.appendChild(el("h1", { class: "page-h1", text: "Agent Reviews" }));
    if (data.summary) {
      host.appendChild(el("div", { class: "page-sub", text: data.summary }));
    }
    if (data.generated_at) {
      host.appendChild(el("div", {
        class: "page-sub",
        text: "Generated " + data.generated_at,
      }));
    }
    host.appendChild(buildUserFields());
    if (Array.isArray(data.cross_cutting_notes) && data.cross_cutting_notes.length) {
      const box = el("div", { class: "notes-box" });
      box.appendChild(el("h3", { text: "Cross-cutting notes" }));
      const ul = el("ul");
      for (const n of data.cross_cutting_notes) {
        ul.appendChild(el("li", { text: n }));
      }
      box.appendChild(ul);
      host.appendChild(box);
    }

    const places = Array.isArray(data.places) ? data.places : [];
    const byTier = {};
    for (const p of places) {
      const t = p.tier || "X";
      (byTier[t] = byTier[t] || []).push(p);
    }
    if (places.length === 0) {
      host.appendChild(el("div", {
        class: "review-empty",
        text: "no agent reviews in this file",
      }));
      return;
    }
    for (const t of TIER_ORDER) {
      const items = byTier[t];
      if (!items || !items.length) continue;
      const sec = el("div", { class: "tier-section" });
      sec.appendChild(el("h2", { text: TIER_LABELS[t] || ("Tier " + t) }));
      for (const p of items) {
        sec.appendChild(reviewCard(p));
      }
      host.appendChild(sec);
    }
  }

  function reviewCard(p) {
    const card = el("div", { class: "rev-card" });
    const head = el("div", { class: "head" });
    head.appendChild(el("span", { class: "name", text: p.name || "—" }));
    if (p.tier) {
      head.appendChild(el("span", {
        class: "tier-badge tier-" + p.tier,
        text: p.tier_label || ("Tier " + p.tier),
      }));
    }
    if (p.id_prefix && markersById[p.id_prefix]) {
      const btn = el("button", {
        type: "button",
        class: "open-on-map",
        text: "open on map →",
      });
      btn.addEventListener("click", () => {
        switchTab("map");
        const lst = LISTINGS.find((x) => x.id_prefix === p.id_prefix);
        if (lst) {
          map.setView([lst.lat, lst.lng], 16);
          markersById[p.id_prefix].openPopup();
        }
      });
      head.appendChild(btn);
    }
    card.appendChild(head);

    if (p.address) {
      card.appendChild(el("div", { class: "addr", text: p.address }));
    }

    const stats = p.stats || {};
    const statsRow = el("div", { class: "stats-row" });
    const parts = [];
    if (stats.avg_rating != null) parts.push("rating " + Number(stats.avg_rating).toFixed(1) + "/5");
    if (stats.review_count != null) parts.push(stats.review_count + " reviews");
    if (stats.sentiment != null) parts.push("sentiment " + Number(stats.sentiment).toFixed(2));
    if (parts.length) statsRow.appendChild(el("strong", { text: parts.join(" · ") }));
    card.appendChild(statsRow);

    if (p.headline) {
      card.appendChild(el("div", { class: "headline", text: p.headline }));
    }

    if (Array.isArray(p.themes) && p.themes.length) {
      const f = el("div", { class: "field" });
      f.appendChild(el("span", { class: "field-label", text: "Themes:" }));
      const ul = el("ul", { style: "margin:4px 0 0 0; padding-left:24px;" });
      for (const t of p.themes) {
        ul.appendChild(el("li", { text: t }));
      }
      f.appendChild(ul);
      card.appendChild(f);
    }
    if (Array.isArray(p.amenities_confirmed) && p.amenities_confirmed.length) {
      const f = el("div", { class: "field" });
      f.appendChild(el("span", { class: "field-label", text: "Amenities:" }));
      const chips = el("div", { class: "chip-row" });
      for (const a of p.amenities_confirmed) {
        chips.appendChild(el("span", { class: "chip", text: a }));
      }
      f.appendChild(chips);
      card.appendChild(f);
    }
    if (p.appliances) {
      const f = el("div", { class: "field" });
      f.appendChild(el("span", { class: "field-label", text: "Appliances:" }));
      f.appendChild(document.createTextNode(" " + p.appliances));
      card.appendChild(f);
    }
    if (p.utilities) {
      const f = el("div", { class: "field" });
      f.appendChild(el("span", { class: "field-label", text: "Utilities:" }));
      f.appendChild(document.createTextNode(" " + p.utilities));
      card.appendChild(f);
    }
    if (Array.isArray(p.drawbacks) && p.drawbacks.length) {
      const f = el("div", { class: "field" });
      f.appendChild(el("span", { class: "field-label", text: "Drawbacks:" }));
      const chips = el("div", { class: "chip-row" });
      for (const d of p.drawbacks) {
        chips.appendChild(el("span", { class: "chip warn", text: d }));
      }
      f.appendChild(chips);
      card.appendChild(f);
    }
    if (p.agent_verdict) {
      card.appendChild(el("div", { class: "verdict", text: "Agent verdict: " + p.agent_verdict }));
    }

    // Contact info (phone / source link).
    const contact = p.contact || {};
    if (contact.phone || contact.url) {
      const row = el("div", { class: "contact-row" });
      row.appendChild(el("span", { class: "field-label", text: "Contact:" }));
      row.appendChild(document.createTextNode(" "));
      if (contact.phone) {
        const a = el("a", {
          href: "tel:" + contact.phone.replace(/[^0-9+]/g, ""),
          text: contact.phone,
        });
        row.appendChild(a);
      }
      if (contact.phone && contact.url) {
        row.appendChild(document.createTextNode(" · "));
      }
      if (contact.url) {
        const label = SOURCE_LABEL[contact.source] || contact.source || "listing";
        const a = el("a", {
          href: contact.url,
          target: "_blank",
          rel: "noopener",
          text: "open on " + label,
        });
        row.appendChild(a);
      }
      card.appendChild(row);
    }

    // Inquiry email — collapsible draft with copy buttons.
    if (p.inquiry_email) {
      const det = el("details", { class: "email-box" });
      const sum = el("summary");
      sum.appendChild(document.createTextNode("Inquiry email draft"));
      const stamp = el("span", { class: "sent-stamp", text: "sent" });
      stamp.style.display = emailsSent.has(p.id_prefix) ? "" : "none";
      sum.appendChild(stamp);
      const tog = el("label", { class: "sent-toggle" });
      const cb = el("input", { type: "checkbox" });
      cb.checked = emailsSent.has(p.id_prefix);
      cb.addEventListener("click", (e) => e.stopPropagation());  // don't toggle <details>
      cb.addEventListener("change", async () => {
        await emailMarkSent(p.id_prefix, cb.checked);
        refreshSentUI();
      });
      tog.appendChild(cb);
      tog.appendChild(document.createTextNode(" mark as sent"));
      sum.appendChild(tog);
      det.appendChild(sum);
      sentToggleNodes.push({ id: p.id_prefix, box: det, checkbox: cb, stamp });
      if (emailsSent.has(p.id_prefix)) det.classList.add("sent");
      const body = el("div", { class: "em-body" });
      body.appendChild(el("div", { class: "em-line", text: "Subject" }));
      body.appendChild(el("div", { class: "em-subject", text: p.inquiry_email.subject || "" }));
      body.appendChild(el("div", { class: "em-line", text: "Body" }));
      const originalBody = p.inquiry_email.body || "";
      const pre = el("pre", { class: "em-text", text: applyProfile(originalBody) });
      emailBodyNodes.push({ node: pre, original: originalBody });
      body.appendChild(pre);

      const actions = el("div", { class: "em-actions" });
      const copyBody = el("button", { type: "button", text: "copy body" });
      copyBody.addEventListener("click", () => {
        copyToClipboard(applyProfile(originalBody), copyBody);
      });
      const copyAll = el("button", { type: "button", text: "copy subject + body" });
      copyAll.addEventListener("click", () => {
        const combined = "Subject: " + (p.inquiry_email.subject || "")
          + "\\n\\n" + applyProfile(originalBody);
        copyToClipboard(combined, copyAll);
      });
      actions.appendChild(copyBody);
      actions.appendChild(copyAll);
      body.appendChild(actions);
      det.appendChild(body);
      card.appendChild(det);
    }

    return card;
  }

  function copyToClipboard(text, btn) {
    const original = btn.textContent;
    function flash() {
      btn.textContent = "copied ✓";
      btn.classList.add("copied");
      setTimeout(() => {
        btn.textContent = original;
        btn.classList.remove("copied");
      }, 1500);
    }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(flash, () => fallbackCopy(text, flash));
    } else {
      fallbackCopy(text, flash);
    }
  }
  function fallbackCopy(text, onDone) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); onDone && onDone(); }
    catch (_) {}
    document.body.removeChild(ta);
  }
</script>
</body>
</html>
"""
