from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from rentx.common.amenities import normalize_many
from rentx.common.block_detect import detect_block
from rentx.common.browser import browser_context, human_pause
from rentx.common.config import Settings
from rentx.common.ids import canonical_url, listing_id
from rentx.common.logging_setup import log
from rentx.common.models import Agent, Listing, Unit
import asyncio
import math
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

from rentx.search.query import BBox, SearchQuery, next_page, zillow_search_url

NAME = "zillow"

_SEARCH_RESULTS_PATH = "/async-create-search-page-state"


def _parse_price(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value)
    digits = re.sub(r"[^0-9]", "", s)
    return int(digits) if digits else None


def _parse_card(card: dict[str, Any]) -> Listing | None:
    url = card.get("detailUrl") or card.get("hdpUrl")
    if not url:
        return None
    if url.startswith("/"):
        url = "https://www.zillow.com" + url
    canonical = canonical_url(url)
    lid = listing_id(NAME, canonical)
    address = card.get("address") or card.get("addressStreet") or ""
    if not address:
        return None
    name = card.get("buildingName") or card.get("communityName") or address
    units: list[Unit] = []
    if isinstance(card.get("units"), list):
        for u in card["units"]:
            units.append(
                Unit(
                    bed=u.get("beds"),
                    bath=u.get("baths"),
                    sqft=u.get("sqft"),
                    price=_parse_price(u.get("price")),
                    unit_label=u.get("unit") or u.get("unitNumber"),
                )
            )
    elif card.get("price") or card.get("priceForHDP"):
        units.append(
                Unit(
                    bed=card.get("beds"),
                    bath=card.get("baths"),
                    sqft=card.get("area"),
                    price=_parse_price(card.get("price") or card.get("priceForHDP")),
                )
            )
    amenities = normalize_many(list(card.get("amenities") or []))
    agent_block = card.get("brokerName") or card.get("brokerageName")
    agent = (
        Agent(agent_id=f"zillow:{agent_block.lower()}", agency=agent_block)
        if agent_block
        else None
    )
    return Listing(
        listing_id=lid,
        source=NAME,
        name=name,
        address=address,
        lat=(card.get("latLong") or {}).get("latitude") if card.get("latLong") else card.get("latitude"),
        lng=(card.get("latLong") or {}).get("longitude") if card.get("latLong") else card.get("longitude"),
        url=canonical,
        units=units,
        amenities=amenities,
        agent=agent,
        scraped_at=datetime.now(timezone.utc),
    )


def _state_from_page_url(url: str) -> dict[str, Any] | None:
    """Extract Zillow's `searchQueryState` JSON from a page URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    qs = parse_qs(parts.query)
    raw = qs.get("searchQueryState")
    if not raw:
        return None
    try:
        state = json.loads(raw[0])
    except json.JSONDecodeError:
        return None
    return state if isinstance(state, dict) else None


def _bounds_center(bounds: dict[str, float]) -> tuple[float, float]:
    return (
        (bounds["west"] + bounds["east"]) / 2.0,
        (bounds["south"] + bounds["north"]) / 2.0,
    )


def _bounds_size(bounds: dict[str, float]) -> tuple[float, float]:
    return (bounds["east"] - bounds["west"], bounds["north"] - bounds["south"])


def _lng_to_px(lng: float, zoom: int) -> float:
    """Web Mercator: longitude → world pixels at zoom z. 256-tile size assumed."""
    return (lng + 180.0) / 360.0 * (256 * (2**zoom))


def _lat_to_px(lat: float, zoom: int) -> float:
    """Web Mercator: latitude → world pixels at zoom z. 256-tile size assumed."""
    sin_lat = math.sin(math.radians(max(min(lat, 85.0), -85.0)))
    return (
        0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi)
    ) * (256 * (2**zoom))


def _has_search_state(url: str) -> bool:
    try:
        return "searchQueryState" in parse_qs(urlsplit(url).query)
    except ValueError:
        return False


def _query_from_state(base: SearchQuery, state: dict[str, Any]) -> SearchQuery:
    """Build a SearchQuery for a recorded view: bbox + zoom from state, region cleared.

    Filters from the base query (price, beds, ac, pets) are preserved. Region
    selection is cleared so only mapBounds drives the geographic filter.
    """
    bbox = None
    bounds = state.get("mapBounds")
    if bounds:
        bbox = BBox(
            west=bounds["west"],
            south=bounds["south"],
            east=bounds["east"],
            north=bounds["north"],
        )
    zoom = state.get("mapZoom")
    extra: dict[str, Any] = {"bbox": bbox, "region_id": None, "page": 1}
    if isinstance(zoom, int):
        extra["map_zoom"] = zoom
    return replace(base, **extra)


def parse_search_results(payload: dict[str, Any]) -> list[Listing]:
    """Parse Zillow internal search-results JSON into Listings.

    The payload shape used here matches their `cat1.searchResults.listResults` array.
    Tolerant of missing keys; unknown shapes are skipped.
    """
    out: list[Listing] = []
    cards: list[dict[str, Any]] = []
    if "cat1" in payload:
        cards = (
            payload.get("cat1", {})
            .get("searchResults", {})
            .get("listResults", [])
            or []
        )
    elif "searchResults" in payload:
        cards = payload.get("searchResults", {}).get("listResults", []) or []
    elif "listResults" in payload:
        cards = payload.get("listResults", []) or []
    for c in cards:
        listing = _parse_card(c)
        if listing:
            out.append(listing)
    return out


class ZillowSource:
    name = NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._run_dir: Path | None = None

    def _start_run_dir(self) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        date = ts[:8]
        out = self.settings.raw_dir / NAME / f"{date[:4]}-{date[4:6]}-{date[6:8]}" / ts
        out.mkdir(parents=True, exist_ok=True)
        self._run_dir = out
        log.info("zillow.run_dir", path=str(out))
        return out

    async def search(self, query: SearchQuery) -> AsyncIterator[Listing]:
        self._start_run_dir()
        async with browser_context(self.settings, NAME) as ctx:
            page = await ctx.new_page()
            page.set_default_timeout(15_000)
            page.set_default_navigation_timeout(20_000)
            try:
                async for listing in self._search_in_page(page, query, tile_label="view"):
                    yield listing
            finally:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass

    async def search_interactive(
        self,
        base_query: SearchQuery,
        preset_tiles: list[dict[str, Any]] | None = None,
        on_tiles_defined: "Callable[[list[dict[str, Any]]], None] | None" = None,
    ) -> AsyncIterator[Listing]:
        """User-guided tiling.

        Phase 1 (skipped if preset_tiles is provided): user pans the map; each
        Enter records the current Zillow searchQueryState. Type 'q' to finish
        defining tiles.

        Phase 2: scrape each recorded tile (paginated) and yield deduped listings.
        """
        self._start_run_dir()
        seen: set[str] = set()
        async with browser_context(self.settings, NAME) as ctx:
            page = await ctx.new_page()
            page.set_default_timeout(15_000)
            page.set_default_navigation_timeout(20_000)
            try:
                tiles: list[dict[str, Any]] = list(preset_tiles or [])

                if not tiles:
                    initial_url = zillow_search_url(base_query)
                    log.info("zillow.interactive.open", url=initial_url[:120])
                    try:
                        await page.goto(initial_url, wait_until="domcontentloaded")
                    except PlaywrightTimeoutError as e:
                        log.warning("zillow.interactive.goto_timeout", err=str(e))
                    try:
                        await page.wait_for_load_state(
                            "networkidle", timeout=8_000
                        )
                    except PlaywrightTimeoutError:
                        pass

                    # Proactive: if Zillow shows a bot check on first load, pause
                    # for user to solve before letting them define tiles.
                    while True:
                        init_html = await page.content()
                        init_block = detect_block(
                            status=None, html=init_html, url=page.url
                        )
                        if not init_block.blocked:
                            break
                        print(
                            f"\n⚠ bot check on initial page ({init_block.reason})."
                        )
                        cmd = await asyncio.to_thread(
                            input,
                            "  solve in browser, then Enter; 'q' to abort > ",
                        )
                        if cmd.strip().lower() == "q":
                            print("  aborted.")
                            return
                        await asyncio.sleep(0.5)

                    print("\n=== Phase 1: Define tiles ===")
                    print("Pan / zoom the browser map. After each view is positioned:")
                    print("  Enter   record this view as a tile")
                    print("  u       undo last tile")
                    print("  q       finish defining tiles, start scraping")

                    while True:
                        cmd = await asyncio.to_thread(
                            input, f"[recorded={len(tiles)}] > "
                        )
                        c = cmd.strip().lower()
                        if c == "q":
                            break
                        if c == "u":
                            if tiles:
                                removed_idx = len(tiles)
                                tiles.pop()
                                deleted = self._delete_define_snapshot(removed_idx)
                                suffix = (
                                    f" (removed {len(deleted)} snapshot file(s))"
                                    if deleted
                                    else ""
                                )
                                print(
                                    f"  undone — {len(tiles)} tiles remain{suffix}"
                                )
                            else:
                                print("  no tiles to undo")
                            continue
                        if c not in ("", "r", "record"):
                            print("  unknown — Enter to record, u to undo, q to finish")
                            continue
                        state = _state_from_page_url(page.url)
                        if not state:
                            html = await page.content()
                            sig = detect_block(status=None, html=html, url=page.url)
                            if sig.blocked:
                                print(
                                    f"  challenge detected ({sig.reason}). "
                                    "Solve it in the browser, then press Enter again."
                                )
                            else:
                                print(
                                    "  could not parse Zillow searchQueryState from URL "
                                    "(are you on a search page?)"
                                )
                            continue
                        bounds = state.get("mapBounds")
                        if not bounds:
                            print("  no mapBounds in URL — pan the map a bit and retry")
                            continue
                        tiles.append(state)
                        zoom = state.get("mapZoom")
                        zoom_str = f" zoom={zoom}" if zoom is not None else ""
                        snap = await self._save_define_snapshot(page, len(tiles))
                        print(
                            f"  +tile #{len(tiles)}: "
                            f"W={bounds['west']:.4f} S={bounds['south']:.4f} "
                            f"E={bounds['east']:.4f} N={bounds['north']:.4f}"
                            f"{zoom_str}"
                            + (f" [snapshot: {snap.name}]" if snap else "")
                        )

                    if on_tiles_defined and tiles:
                        on_tiles_defined(tiles)

                if not tiles:
                    print("No tiles defined; nothing to scrape.")
                    return

                print(f"\n=== Phase 2: Scrape {len(tiles)} tile(s) ===")
                for i, state in enumerate(tiles, 1):
                    bounds = state.get("mapBounds") or {}
                    log.info(
                        "tile.start",
                        tile=i,
                        of=len(tiles),
                        bbox=[
                            bounds.get("west"),
                            bounds.get("south"),
                            bounds.get("east"),
                            bounds.get("north"),
                        ],
                        zoom=state.get("mapZoom"),
                    )
                    view_query = _query_from_state(base_query, state)
                    preloaded_payload: dict[str, Any] | None = None
                    preloaded_html = ""
                    if i > 1:
                        # Subsequent tiles: drag the map; skip on failure.
                        # (Tile 1 falls through to _search_in_page which will
                        # goto via _goto_with_recovery — single anchor hop.)
                        ok, preloaded_payload, preloaded_html = (
                            await self._pan_to_state(page, state)
                        )
                        if not ok:
                            print(
                                f"  tile {i}/{len(tiles)}: panning failed, skipped"
                            )
                            log.warning("tile.pan_failed", tile=i)
                            continue
                    yielded = 0
                    async for listing in self._search_in_page(
                        page,
                        view_query,
                        tile_label=f"tile{i:03d}",
                        preloaded_payload=preloaded_payload,
                        preloaded_html=preloaded_html,
                    ):
                        if listing.listing_id in seen:
                            continue
                        seen.add(listing.listing_id)
                        yielded += 1
                        yield listing
                    log.info(
                        "tile.done", tile=i, of=len(tiles), yielded=yielded, total=len(seen)
                    )
                    print(f"  tile {i}/{len(tiles)}: yielded {yielded}, total {len(seen)}")

                print(f"\nDone. Unique listings: {len(seen)}")
            finally:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _search_in_page(
        self,
        page: Any,
        query: SearchQuery,
        tile_label: str = "view",
        preloaded_payload: dict[str, Any] | None = None,
        preloaded_html: str = "",
    ) -> AsyncIterator[Listing]:
        """Iterate paginated results for a single query within an open page.

        - Page 1: use ``preloaded_payload`` if provided; otherwise navigate by URL.
        - Pages 2+: click the "Next page" button to advance. Fall back to URL
          navigation if the button isn't found / can't be clicked.
        """
        seen: set[str] = set()
        cur = query
        empty_pages = 0
        first_payload = preloaded_payload
        first_html = preloaded_html

        # Single response listener for the whole tile; cleared between pages.
        payload_holder: dict[str, Any] = {}

        async def _on_response(resp):  # noqa: ANN001
            if "json" in payload_holder:
                return
            if _SEARCH_RESULTS_PATH not in resp.url:
                return
            try:
                ct = (resp.headers.get("content-type") or "").lower()
                if "json" not in ct:
                    return
                payload_holder["json"] = await resp.json()
                log.debug("zillow.xhr_captured", url=resp.url[:120])
            except Exception as e:  # noqa: BLE001
                log.warning("zillow.xhr_parse_failed", err=str(e))

        page.on("response", _on_response)
        try:
            for iteration in range(self.settings.search.max_pages):
                payload: dict[str, Any] | None
                html: str
                source_used: str

                if iteration == 0 and first_payload is not None:
                    # Pan path: use payload captured during the drag.
                    payload = first_payload
                    html = first_html or await page.content()
                    first_payload = None
                    source_used = "pan_xhr"
                elif iteration == 0:
                    # Tile-1 (or non-interactive search) entry: navigate by URL.
                    url = zillow_search_url(cur)
                    log.info("zillow.fetch", page=cur.page, url=url[:120])
                    payload_holder.clear()
                    status, html, ok = await self._goto_with_recovery(
                        page, url, page_num=cur.page
                    )
                    if not ok:
                        break
                    signal = detect_block(status=status, html=html, url=page.url)
                    if signal.blocked:
                        self._dump_block(html, page.url)
                        break
                    await self._post_nav_settle(page)
                    html = await page.content()
                    payload = payload_holder.get("json")
                    source_used = "xhr" if payload else "dom_fallback"
                else:
                    # Pages 2+: must click "Next page". URL-based pagination
                    # is intentionally avoided — it resets the map view and
                    # tends to trigger anti-bot.
                    payload_holder.clear()
                    clicked = await self._click_next_page(page)
                    if not clicked:
                        # Distinguish "end of pagination" from "challenge ate
                        # the click" — only the latter deserves a user prompt.
                        miss_html = await page.content()
                        miss_block = detect_block(
                            status=None, html=miss_html, url=page.url
                        )
                        if miss_block.blocked:
                            log.warning(
                                "zillow.next_blocked_pre_click",
                                reason=miss_block.reason,
                                page=cur.page,
                            )
                            if await self._prompt_solve(miss_block.reason):
                                clicked = await self._click_next_page(page)
                        if not clicked:
                            log.info(
                                "zillow.next_unavailable",
                                page=cur.page,
                                note=(
                                    "blocked"
                                    if miss_block.blocked
                                    else "end of pagination or button missing"
                                ),
                            )
                            break
                    log.info("zillow.next_click", page=cur.page)
                    await self._post_nav_settle(page)
                    html = await page.content()
                    cur_signal = detect_block(
                        status=None, html=html, url=page.url
                    )
                    if cur_signal.blocked:
                        log.warning(
                            "zillow.next_blocked_post_click",
                            reason=cur_signal.reason,
                            page=cur.page,
                        )
                        if await self._prompt_solve(cur_signal.reason):
                            await asyncio.sleep(1.0)
                            html = await page.content()
                            cur_signal = detect_block(
                                status=None, html=html, url=page.url
                            )
                            if cur_signal.blocked:
                                self._dump_block(html, page.url)
                                break
                        else:
                            self._dump_block(html, page.url)
                            break
                    payload = payload_holder.get("json")
                    source_used = (
                        "next_click_xhr" if payload else "next_click_dom"
                    )

                listings: list[Listing] = []
                if payload:
                    listings = parse_search_results(payload)
                if not listings:
                    listings = self._parse_dom_fallback(html)
                    if listings:
                        source_used = "dom_fallback"

                new_count = 0
                for listing in listings:
                    if listing.listing_id in seen:
                        continue
                    seen.add(listing.listing_id)
                    new_count += 1
                    yield listing

                self._save_page(tile_label, cur.page, html, payload, page.url)

                log.info(
                    "zillow.page_done",
                    page=cur.page,
                    new=new_count,
                    total=len(seen),
                    parsed=len(listings),
                    source=source_used,
                )
                if not listings:
                    self._dump_diagnostic(html, payload, page.url, cur.page)
                if new_count == 0:
                    empty_pages += 1
                    if empty_pages >= 2:
                        break
                else:
                    empty_pages = 0
                cur = next_page(cur)
        finally:
            page.remove_listener("response", _on_response)

    _RESULT_LIST_JS = """
      () => {
        const explicit = [
          '[data-testid="search-list-cards"]',
          '[data-testid="search-list"]',
          'ul.photo-cards',
          '.search-results-list-container',
          '[class*="ResultsList"]',
          '[class*="result-list"]',
          'div[id*="grid-search-results"]',
        ];
        for (const s of explicit) {
          const el = document.querySelector(s);
          if (el && el.scrollHeight > el.clientHeight + 10) {
            el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
            return { sel: s, h: el.scrollHeight, c: el.clientHeight };
          }
        }
        // Fallback: any scrollable element in the right half of the viewport.
        const W = window.innerWidth;
        let best = null;
        for (const el of document.querySelectorAll('*')) {
          const r = el.getBoundingClientRect();
          if (r.left < W * 0.4) continue;        // must be in right pane
          if (r.width < W * 0.25) continue;      // wide enough
          if (r.height < 400) continue;          // tall enough
          if (el.scrollHeight <= el.clientHeight + 10) continue;
          const style = getComputedStyle(el);
          if (!/auto|scroll/.test(style.overflowY)) continue;
          if (!best || el.scrollHeight > best.scrollHeight) best = el;
        }
        if (best) {
          best.scrollTo({ top: best.scrollHeight, behavior: 'smooth' });
          return {
            sel: 'fallback:' + (best.tagName.toLowerCase()
              + (best.id ? '#' + best.id : '')
              + (best.className ? '.' + String(best.className).split(' ')[0] : '')),
            h: best.scrollHeight,
            c: best.clientHeight,
          };
        }
        return null;
      }
    """

    async def _scroll_result_list(self, page: Any, ticks: int = 3) -> bool:
        """JS-scroll the right-pane result list to the bottom. Logs the matched
        selector so misses are visible. Avoids mouse-wheel which would zoom the
        map when the mouse is parked on it."""
        matched_any = False
        for i in range(ticks):
            try:
                info = await page.evaluate(self._RESULT_LIST_JS)
            except Exception as e:  # noqa: BLE001
                log.warning("zillow.results_scroll_eval_failed", err=str(e))
                return matched_any
            if info:
                matched_any = True
                log.info(
                    "zillow.results_scroll",
                    tick=i,
                    sel=info.get("sel"),
                    scroll_h=info.get("h"),
                    client_h=info.get("c"),
                )
            else:
                log.warning("zillow.results_scroll_no_match", tick=i)
            await human_pause(self.settings, scale=0.5)
        return matched_any

    async def _post_nav_settle(self, page: Any) -> None:
        """Scroll for lazy load and wait briefly for network to quiet down."""
        if not await self._scroll_result_list(page, ticks=3):
            # Fallback: result list selector missed; use mouse wheel.
            for _ in range(3):
                try:
                    await page.mouse.wheel(0, 1500)
                except Exception as e:  # noqa: BLE001
                    log.debug("zillow.scroll_failed", err=str(e))
                    break
                await human_pause(self.settings)
        try:
            await page.wait_for_load_state("networkidle", timeout=5_000)
        except PlaywrightTimeoutError:
            pass

    async def _click_next_page(self, page: Any) -> bool:
        """Advance pagination by clicking the *numbered* page button after the
        current one. Returns True on success.

        Zillow's pagination uses aria-labels of the form ``Page N`` for plain
        page links and ``Page N, current page`` for the active one. We read N
        from the current marker and click ``[aria-label="Page N+1"]``. Returns
        False if the next number doesn't exist (we're on the last page).
        """
        await self._scroll_result_list(page, ticks=2)
        # Pagination control mounts lazily after the result list scrolls;
        # give it a clear 2s before declaring miss.
        await asyncio.sleep(2.0)

        # Find current page marker.
        cur_num: int | None = None
        try:
            cur_el = await page.query_selector(
                '[aria-label*="current page" i]'
            )
            if cur_el:
                label = await cur_el.get_attribute("aria-label") or ""
                m = re.search(r"page\s+(\d+)", label, flags=re.IGNORECASE)
                if m:
                    cur_num = int(m.group(1))
        except Exception as e:  # noqa: BLE001
            log.debug("zillow.cur_page_lookup_failed", err=str(e))

        if cur_num is None:
            log.debug("zillow.cur_page_marker_not_found")
            return False

        next_num = cur_num + 1
        next_sel = f'[aria-label="Page {next_num}"]'
        try:
            el = await page.wait_for_selector(
                next_sel, timeout=2500, state="visible"
            )
        except PlaywrightTimeoutError:
            log.debug("zillow.next_num_not_found", num=next_num)
            return False
        except Exception as e:  # noqa: BLE001
            log.debug("zillow.next_lookup_failed", num=next_num, err=str(e))
            return False
        if not el:
            return False
        try:
            if await el.is_disabled():
                log.debug("zillow.next_num_disabled", num=next_num)
                return False
            await el.scroll_into_view_if_needed()
            await human_pause(self.settings, scale=0.5)
            await el.click()
            log.info("zillow.next_clicked", from_=cur_num, to=next_num)
            return True
        except Exception as e:  # noqa: BLE001
            log.debug("zillow.next_click_failed", num=next_num, err=str(e))
            return False

    def _parse_dom_fallback(self, html: str) -> list[Listing]:
        """Best-effort DOM fallback when XHR interception fails.

        Zillow embeds the same payload in a `<script id="__NEXT_DATA__">` tag on
        SSR'd pages. Try to extract it; otherwise return [].
        """
        m = re.search(
            r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, flags=re.DOTALL
        )
        if not m:
            return []
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            return []
        # Walk to known location; tolerant of shape changes.
        try:
            page_props = data["props"]["pageProps"]
        except (KeyError, TypeError):
            return []
        for key in ("searchPageState", "initialSearchState", "searchState"):
            if key in page_props:
                return parse_search_results(page_props[key])
        return []

    def _delete_define_snapshot(self, tile_idx: int) -> list[Path]:
        """Remove the on-disk snapshot files written for a recorded tile."""
        if self._run_dir is None:
            return []
        prefix = f"tile{tile_idx:03d}_define"
        deleted: list[Path] = []
        for ext in ("png", "html", "url.txt"):
            p = self._run_dir / f"{prefix}.{ext}"
            try:
                p.unlink(missing_ok=True)
                if not p.exists():
                    deleted.append(p)
            except OSError as e:
                log.warning(
                    "zillow.snapshot_delete_failed", err=str(e), path=str(p)
                )
        return deleted

    async def _find_map_element(self, page: Any) -> Any | None:
        for sel in (
            '[data-testid="map"]',
            'div[class*="MapContainer"]',
            '[aria-label="Map"]',
            ".zsg-map",
            "canvas",
        ):
            try:
                el = await page.query_selector(sel)
                if el:
                    return el
            except Exception:  # noqa: BLE001
                continue
        return None

    async def _save_define_snapshot(
        self, page: Any, tile_idx: int
    ) -> Path | None:
        """Save PNG + HTML + URL the moment a tile is recorded in Phase 1."""
        if self._run_dir is None:
            return None
        prefix = f"tile{tile_idx:03d}_define"
        try:
            png_path = self._run_dir / f"{prefix}.png"
            await page.screenshot(path=str(png_path), full_page=False)
            html = await page.content()
            (self._run_dir / f"{prefix}.html").write_text(html, encoding="utf-8")
            (self._run_dir / f"{prefix}.url.txt").write_text(page.url, encoding="utf-8")
            return png_path
        except Exception as e:  # noqa: BLE001
            log.warning("zillow.define_save_failed", err=str(e), tile=tile_idx)
            return None

    async def _pan_to_state(
        self,
        page: Any,
        target_state: dict[str, Any],
        max_attempts: int = 5,
        tolerance_pct: float = 0.10,
    ) -> tuple[bool, dict[str, Any] | None, str]:
        """Drag the map (and adjust zoom) until current view ~= target_state.

        Close enough = center within ``tolerance_pct`` of target tile width AND
        height.  Returns (ok, first_search_payload, last_html). The payload is
        captured during the pan so the caller can skip a redundant goto.
        """
        target_bounds = target_state.get("mapBounds")
        if not target_bounds:
            return False, None, ""
        tcl, tclat = _bounds_center(target_bounds)
        twidth, theight = _bounds_size(target_bounds)
        tol_lng = max(twidth * tolerance_pct, 1e-5)
        tol_lat = max(theight * tolerance_pct, 1e-5)
        target_zoom = target_state.get("mapZoom") or 12

        map_el = await self._find_map_element(page)
        if map_el is None:
            log.warning("zillow.pan_no_map_element")
            return False, None, await page.content()
        box = await map_el.bounding_box()
        if not box:
            return False, None, await page.content()
        sx = box["x"] + box["width"] / 2
        sy = box["y"] + box["height"] / 2

        payload_holder: dict[str, Any] = {}

        async def _on_response(resp):  # noqa: ANN001
            if "json" in payload_holder:
                return
            if _SEARCH_RESULTS_PATH not in resp.url:
                return
            try:
                ct = (resp.headers.get("content-type") or "").lower()
                if "json" not in ct:
                    return
                payload_holder["json"] = await resp.json()
                log.debug("zillow.pan_xhr_captured", url=resp.url[:120])
            except Exception as e:  # noqa: BLE001
                log.warning("zillow.pan_xhr_parse_failed", err=str(e))

        page.on("response", _on_response)
        try:
            prompted = False
            attempt = 0
            while attempt < max_attempts:
                attempt += 1
                # Top-of-attempt block check catches popup overlays that keep
                # the URL valid but intercept drags (e.g. PerimeterX modal).
                cur_html = await page.content()
                block = detect_block(status=None, html=cur_html, url=page.url)
                if block.blocked:
                    if not prompted:
                        prompted = True
                        if await self._prompt_solve(block.reason):
                            await asyncio.sleep(0.5)
                            attempt -= 1  # don't count attempts spent on solve
                            continue
                    log.warning(
                        "zillow.pan_blocked",
                        attempt=attempt,
                        reason=block.reason,
                    )
                    return False, payload_holder.get("json"), cur_html

                cur_state = _state_from_page_url(page.url)
                if not cur_state or "mapBounds" not in cur_state:
                    log.warning(
                        "zillow.pan_no_current_state",
                        attempt=attempt,
                        url=page.url[:120],
                    )
                    return False, None, cur_html
                cur_bounds = cur_state["mapBounds"]
                cur_zoom = cur_state.get("mapZoom") or 12
                cur_lng, cur_lat = _bounds_center(cur_bounds)

                # Step 1: align zoom (small wheel ticks).
                zoom_delta = target_zoom - cur_zoom
                if zoom_delta != 0:
                    await page.mouse.move(sx, sy, steps=8)
                    direction = -120 if zoom_delta > 0 else 120
                    for _ in range(min(abs(zoom_delta), 5)):
                        await page.mouse.wheel(0, direction)
                        await asyncio.sleep(0.4)
                    await asyncio.sleep(1.2)
                    cur_state = _state_from_page_url(page.url) or cur_state
                    cur_bounds = cur_state.get("mapBounds", cur_bounds)
                    cur_zoom = cur_state.get("mapZoom") or cur_zoom
                    cur_lng, cur_lat = _bounds_center(cur_bounds)

                dlng = abs(cur_lng - tcl)
                dlat = abs(cur_lat - tclat)
                log.info(
                    "zillow.pan_attempt",
                    attempt=attempt,
                    cur=[round(cur_lng, 4), round(cur_lat, 4)],
                    tgt=[round(tcl, 4), round(tclat, 4)],
                    dlng=round(dlng, 4),
                    dlat=round(dlat, 4),
                    tol=[round(tol_lng, 4), round(tol_lat, 4)],
                )
                if dlng <= tol_lng and dlat <= tol_lat:
                    return True, payload_holder.get("json"), await page.content()

                # Step 2: drag toward target. Pixel delta at current zoom.
                dx_px = _lng_to_px(tcl, cur_zoom) - _lng_to_px(cur_lng, cur_zoom)
                dy_px = _lat_to_px(tclat, cur_zoom) - _lat_to_px(cur_lat, cur_zoom)
                # Cap each axis to 70% of the map dimension on that axis. This
                # is more permissive than a single shared cap and lets us cover
                # wider maps faster on far-east-or-west tiles.
                max_x = box["width"] * 0.7
                max_y = box["height"] * 0.7
                scale_x = max_x / abs(dx_px) if abs(dx_px) > 1e-9 else 1.0
                scale_y = max_y / abs(dy_px) if abs(dy_px) > 1e-9 else 1.0
                scale = min(1.0, scale_x, scale_y)
                dx_px *= scale
                dy_px *= scale
                # Map drag: mouse moves opposite of desired view shift.
                ex = sx - dx_px
                ey = sy - dy_px
                await page.mouse.move(sx, sy, steps=8)
                await page.mouse.down()
                await page.mouse.move(ex, ey, steps=20)
                await page.mouse.up()
                await asyncio.sleep(1.5)
            log.warning("zillow.pan_failed", target=target_bounds)
            return False, payload_holder.get("json"), await page.content()
        finally:
            page.remove_listener("response", _on_response)

    async def _prompt_solve(self, label: str) -> bool:
        """Pause and let the user clear a bot check in the browser.

        Returns True if user wants to retry, False to skip.
        """
        print(
            f"\n  ⚠ challenge detected ({label}). Solve it in the browser, "
            "then press Enter to retry. Type 's' + Enter to skip this tile."
        )
        cmd = await asyncio.to_thread(input, "  > ")
        return cmd.strip().lower() != "s"

    async def _goto_with_recovery(
        self, page: Any, url: str, page_num: int
    ) -> tuple[int | None, str, bool]:
        """Navigate to URL; on any block / off-search redirect, prompt the user
        to solve the bot check, then retry. Auto-retry once on bare timeout.

        Returns (status, html, ok).
        """
        last_status: int | None = None
        last_html = ""
        prompted = False
        for attempt in (1, 2, 3):
            try:
                resp = await page.goto(
                    url, wait_until="domcontentloaded", timeout=20_000
                )
            except PlaywrightTimeoutError as e:
                log.warning(
                    "zillow.goto_timeout", err=str(e), page=page_num, attempt=attempt
                )
                if attempt == 3:
                    return last_status, last_html, False
                await asyncio.sleep(2)
                continue
            try:
                await page.wait_for_load_state("networkidle", timeout=8_000)
            except PlaywrightTimeoutError:
                log.debug("zillow.networkidle_timeout", attempt=attempt)
            last_status = resp.status if resp else None
            last_html = await page.content()
            cur_url = page.url
            redirected = not _has_search_state(cur_url)
            block = detect_block(status=last_status, html=last_html, url=cur_url)
            if not redirected and not block.blocked:
                log.debug(
                    "zillow.dom_loaded",
                    status=last_status,
                    url=cur_url[:120],
                    attempt=attempt,
                )
                return last_status, last_html, True
            log.warning(
                "zillow.nav_problem",
                attempt=attempt,
                blocked=block.blocked,
                reason=block.reason,
                redirected=redirected,
                url=cur_url[:120],
            )
            # Always prompt the user the first time we see trouble — Press-and-
            # Hold and similar challenges don't auto-clear on a sleep+retry.
            if not prompted:
                prompted = True
                label = block.reason if block.blocked else "redirected to default"
                if not await self._prompt_solve(label):
                    return last_status, last_html, False
                continue
            return last_status, last_html, False
        return last_status, last_html, False

    def _save_page(
        self,
        tile_label: str,
        page_num: int,
        html: str,
        payload: dict[str, Any] | None,
        url: str,
    ) -> None:
        """Persist raw HTML + intercepted XHR payload + URL for inspection."""
        if self._run_dir is None:
            return
        prefix = f"{tile_label}_p{page_num:02d}"
        try:
            (self._run_dir / f"{prefix}.html").write_text(html, encoding="utf-8")
            (self._run_dir / f"{prefix}.url.txt").write_text(url, encoding="utf-8")
            if payload is not None:
                (self._run_dir / f"{prefix}.payload.json").write_text(
                    json.dumps(payload, indent=2)[:5_000_000], encoding="utf-8"
                )
            else:
                (self._run_dir / f"{prefix}.payload.json").write_text(
                    "null  // XHR not intercepted", encoding="utf-8"
                )
        except OSError as e:
            log.warning("zillow.save_page_failed", err=str(e), prefix=prefix)

    def _dump_block(self, html: str, url: str) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = self.settings.logs_dir / "blocks"
        out_dir.mkdir(parents=True, exist_ok=True)
        Path(out_dir / f"{ts}_zillow.html").write_text(html, encoding="utf-8")
        Path(out_dir / f"{ts}_zillow.url.txt").write_text(url, encoding="utf-8")

    def _dump_diagnostic(
        self, html: str, payload: dict[str, Any] | None, url: str, page_num: int
    ) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = self.settings.logs_dir / "diagnostic"
        out_dir.mkdir(parents=True, exist_ok=True)
        prefix = f"{ts}_p{page_num}_zillow"
        Path(out_dir / f"{prefix}.html").write_text(html, encoding="utf-8")
        Path(out_dir / f"{prefix}.url.txt").write_text(url, encoding="utf-8")
        if payload is not None:
            Path(out_dir / f"{prefix}.payload.json").write_text(
                json.dumps(payload, indent=2)[:5_000_000], encoding="utf-8"
            )
        else:
            Path(out_dir / f"{prefix}.payload.json").write_text(
                "null  // XHR not intercepted", encoding="utf-8"
            )
        log.warning("zillow.zero_parsed_dump", dir=str(out_dir), prefix=prefix)
