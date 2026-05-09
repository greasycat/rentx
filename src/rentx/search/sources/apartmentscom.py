from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlsplit, urlunsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from rentx.common.akamai_wait import wait_for_unblock
from rentx.common.amenities import normalize_many
from rentx.common.block_detect import detect_block
from rentx.common.browser import browser_context, human_pause
from rentx.common.config import Settings
from rentx.common.ids import canonical_url, listing_id
from rentx.common.logging_setup import log
from rentx.common.models import Agent, Listing, Unit
from rentx.search.query import (
    BBox,
    SearchQuery,
    apartmentscom_search_url,
)

NAME = "apartmentscom"

_LDJSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.DOTALL,
)
_PLACARD_OPEN_RE = re.compile(
    r'<article\s+class="[^"]*\bplacard\b[^"]*"[^>]*>',
    re.IGNORECASE,
)
_DATA_LISTING_ID_RE = re.compile(r'data-listingid="([^"]+)"')
_DATA_URL_RE = re.compile(r'data-url="([^"]+)"')
_TITLE_RE = re.compile(r'class="js-placardTitle title">([^<]+)</span>')
_ADDRESS_RE = re.compile(r'class="property-address[^"]*"\s+title="([^"]+)"')
_PHONE_RE = re.compile(r'phone-data="([^"]+)"')
_PHOTO_COUNT_RE = re.compile(r'class="js-spnImgCount">([0-9]+)<')
_AMENITIES_BLOCK_RE = re.compile(r'<p class="property-amenities">(.*?)</p>', re.DOTALL)
_AMENITY_SPAN_RE = re.compile(r'<span>([^<]+)</span>')
_BED_RENT_ROW_RE = re.compile(
    r'<div class="bedRentBox">.*?<div class="bedTextBox">([^<]+)</div>'
    r'.*?<span>([^<]+)</span>',
    re.DOTALL,
)
def _parse_price(value: Any) -> int | None:
    if value is None:
        return None
    digits = re.sub(r"[^0-9]", "", str(value))
    return int(digits) if digits else None


def _parse_beds(text: str) -> int | None:
    """Bed cell can read 'Studio', '1 Bed', '2 Beds', '4 Beds+', etc."""
    if not text:
        return None
    t = text.strip().lower()
    if "studio" in t:
        return 0
    m = re.search(r"(\d+)", t)
    return int(m.group(1)) if m else None


def _placard_body(html: str, start: int) -> str:
    end = html.find("</article>", start)
    if end == -1:
        return html[start:]
    return html[start:end]


def _parse_placards(html: str) -> dict[str, dict[str, Any]]:
    """Extract per-listing data from ``<article class="placard">`` cards.

    Returns a dict keyed by canonical URL so the JSON-LD pass can merge.
    """
    out: dict[str, dict[str, Any]] = {}
    for m in _PLACARD_OPEN_RE.finditer(html):
        head = html[m.start() : m.end()]
        url_match = _DATA_URL_RE.search(head)
        if not url_match:
            continue
        url = url_match.group(1)
        body = _placard_body(html, m.start())

        units: list[Unit] = []
        for bed_text, price_text in _BED_RENT_ROW_RE.findall(body):
            units.append(
                Unit(
                    bed=_parse_beds(bed_text),
                    price=_parse_price(price_text),
                )
            )

        amen_block = _AMENITIES_BLOCK_RE.search(body)
        amenities_raw = (
            [html_lib.unescape(s) for s in _AMENITY_SPAN_RE.findall(amen_block.group(1))]
            if amen_block
            else []
        )

        title = _TITLE_RE.search(body)
        addr = _ADDRESS_RE.search(body)
        phone = _PHONE_RE.search(body)
        photo_count = _PHOTO_COUNT_RE.search(body)

        lid_match = _DATA_LISTING_ID_RE.search(head)
        out[canonical_url(url)] = {
            "data_listing_id": lid_match.group(1) if lid_match else None,
            "url": url,
            "name": html_lib.unescape(title.group(1)) if title else None,
            "address": html_lib.unescape(addr.group(1)) if addr else None,
            "phone": phone.group(1) if phone else None,
            "photo_count": int(photo_count.group(1)) if photo_count else None,
            "units": units,
            "amenities_raw": amenities_raw,
        }
    return out


def _ldjson_listings(html: str) -> list[dict[str, Any]]:
    """Pull ApartmentComplex entries from the schema.org CollectionPage block.

    Schema-wise, the canonical URL lives on the outer ``item`` (RealEstateListing
    / Product), while geo and amenities live on ``item.mainEntity``
    (ApartmentComplex). We merge the URL down so callers see a single object.
    """
    listings: list[dict[str, Any]] = []
    for body in _LDJSON_RE.findall(html):
        try:
            data = json.loads(body.strip())
        except json.JSONDecodeError:
            continue
        graph = data.get("@graph") if isinstance(data, dict) else None
        if not isinstance(graph, list):
            continue
        for node in graph:
            if not isinstance(node, dict) or node.get("@type") != "CollectionPage":
                continue
            main = node.get("mainEntity") or {}
            items = main.get("itemListElement") if isinstance(main, dict) else None
            if not isinstance(items, list):
                continue
            for it in items:
                if not isinstance(it, dict):
                    continue
                inner = it.get("item") or {}
                ac = inner.get("mainEntity") if isinstance(inner, dict) else None
                if not isinstance(ac, dict):
                    continue
                merged = dict(ac)
                if not merged.get("url") and isinstance(inner.get("url"), str):
                    merged["url"] = inner["url"]
                if not merged.get("name") and isinstance(inner.get("name"), str):
                    merged["name"] = inner["name"]
                listings.append(merged)
    return listings


def _addr_to_string(addr: dict[str, Any]) -> str:
    if not isinstance(addr, dict):
        return ""
    parts = [
        addr.get("streetAddress"),
        addr.get("addressLocality"),
        f"{addr.get('addressRegion','').strip()} {addr.get('postalCode','').strip()}".strip()
        or None,
    ]
    return ", ".join(p for p in parts if p)


def _build_listing(
    ac: dict[str, Any], placard: dict[str, Any] | None
) -> Listing | None:
    url = ac.get("url") or (placard or {}).get("url")
    if not url:
        return None
    cu = canonical_url(url)
    addr_obj = ac.get("address") or {}
    address = _addr_to_string(addr_obj) or (placard or {}).get("address") or ""
    if not address:
        return None
    geo = ac.get("geo") or {}
    lat = geo.get("latitude") if isinstance(geo, dict) else None
    lng = geo.get("longitude") if isinstance(geo, dict) else None

    amenity_raw = [
        a.get("name")
        for a in (ac.get("amenityFeature") or [])
        if isinstance(a, dict) and a.get("value") not in (False, "false")
    ]
    if placard and placard.get("amenities_raw"):
        amenity_raw.extend(placard["amenities_raw"])
    amenities = normalize_many([a for a in amenity_raw if isinstance(a, str)])

    units: list[Unit] = list(placard.get("units")) if placard else []

    name = ac.get("name") or (placard or {}).get("name") or address

    phone = (placard or {}).get("phone")
    agent: Agent | None = None
    if phone:
        agent = Agent(
            agent_id=f"apartmentscom:{phone}",
            phone=phone,
        )

    return Listing(
        listing_id=listing_id(NAME, cu),
        source=NAME,
        name=name,
        address=address,
        lat=float(lat) if lat is not None else None,
        lng=float(lng) if lng is not None else None,
        url=cu,
        units=units,
        amenities=amenities,
        photo_count=(placard or {}).get("photo_count"),
        agent=agent,
        scraped_at=datetime.now(timezone.utc),
    )


def parse_search_results(html: str) -> list[Listing]:
    """Parse one apartments.com search-results page into Listings.

    Combines schema.org JSON-LD (lat/lng, address, amenities) with placard
    cards (price/bed table, phone, photo count). Match key is canonical URL.
    """
    placards = _parse_placards(html)
    out: list[Listing] = []
    seen: set[str] = set()
    for ac in _ldjson_listings(html):
        url = ac.get("url")
        if not isinstance(url, str):
            continue
        cu = canonical_url(url)
        if cu in seen:
            continue
        seen.add(cu)
        listing = _build_listing(ac, placards.get(cu))
        if listing:
            out.append(listing)
    # Pick up any placards that lacked a JSON-LD twin (rare but possible).
    for cu, placard in placards.items():
        if cu in seen:
            continue
        listing = _build_listing({"url": placard["url"]}, placard)
        if listing:
            out.append(listing)
    return out


_PAGE_SUFFIX_RE = re.compile(r"/(\d+)/$")


def paginate_url(url: str, page: int) -> str:
    """Insert ``/<page>/`` before the query string of an apartments.com URL.

    Page 1 is just the bare URL. Already-paginated URLs are normalized so
    Phase 2 can pass any saved tile URL straight in.
    """
    parts = urlsplit(url)
    path = parts.path or "/"
    if not path.endswith("/"):
        path += "/"
    # Strip an existing trailing /N/ segment (a tile URL might have been
    # captured on page 2+).
    m = _PAGE_SUFFIX_RE.search(path)
    if m:
        path = path[: m.start() + 1]
    if page > 1:
        path = f"{path}{page}/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _within_bbox(listing: Listing, bbox: BBox | None) -> bool:
    if bbox is None:
        return True
    if listing.lat is None or listing.lng is None:
        return False
    return (
        bbox.south <= listing.lat <= bbox.north
        and bbox.west <= listing.lng <= bbox.east
    )


class ApartmentscomSource:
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
        log.info("apt.run_dir", path=str(out))
        return out

    async def search(self, query: SearchQuery) -> AsyncIterator[Listing]:
        self._start_run_dir()
        seen: set[str] = set()
        async with browser_context(self.settings, NAME) as ctx:
            page = await ctx.new_page()
            page.set_default_timeout(15_000)
            page.set_default_navigation_timeout(20_000)
            try:
                base_url = apartmentscom_search_url(query)
                async for listing in self._paginate_url(
                    page, base_url, query.bbox, seen, label="single"
                ):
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
        """User-guided tiling for apartments.com.

        Phase 1 (skipped if ``preset_tiles`` is provided): user pans / zooms /
        applies filters in the headed browser. Each Enter records the current
        URL — the server-encoded ``?bb=...`` rides along, plus any path
        filters (e.g. ``/under-1300/``). Type ``q`` to finish defining tiles.

        Phase 2: ``goto`` each saved URL and paginate. Unlike Zillow, we
        don't need to drag the map — the bbox is already baked into the URL.

        Tile-state shape: ``{"url": "..."}`` — keep extensible for future
        per-tile metadata (filters used, label, etc.).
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
                    initial_url = apartmentscom_search_url(base_query)
                    log.info("apt.interactive.open", url=initial_url[:160])
                    try:
                        await page.goto(
                            initial_url, wait_until="domcontentloaded", timeout=25_000
                        )
                    except PlaywrightTimeoutError as e:
                        log.warning("apt.interactive.goto_timeout", err=str(e))

                    # If Akamai blocks the initial load, pause until the user
                    # clears it — the same pattern as Zillow's pre-flight.
                    while True:
                        init_html = await page.content()
                        init_block = detect_block(
                            status=None, html=init_html, url=page.url
                        )
                        if not init_block.blocked:
                            break
                        print(
                            f"\n⚠ apartments.com blocked on initial load "
                            f"({init_block.reason}). Solve in browser, then Enter; "
                            "'q' to abort > "
                        )
                        cmd = await asyncio.to_thread(input, "  > ")
                        if cmd.strip().lower() == "q":
                            print("  aborted.")
                            return
                        await asyncio.sleep(0.5)

                    print("\n=== Phase 1: Define tiles ===")
                    print("Pan / zoom the map and tweak filters. After each view:")
                    print("  Enter   record current URL (?bb=... + path filters)")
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
                                removed = tiles.pop()
                                self._delete_define_snapshot(len(tiles) + 1)
                                print(
                                    f"  undone — {len(tiles)} tiles remain "
                                    f"(removed {removed.get('url','')[:80]!r})"
                                )
                            else:
                                print("  no tiles to undo")
                            continue
                        if c not in ("", "r", "record"):
                            print("  unknown — Enter to record, u to undo, q to finish")
                            continue
                        cur_url = page.url
                        if "apartments.com" not in cur_url:
                            print("  not on apartments.com — navigate first")
                            continue
                        # Detect block before recording — saving a "Just a Moment"
                        # URL would be useless.
                        cur_html = await page.content()
                        sig = detect_block(status=None, html=cur_html, url=cur_url)
                        if sig.blocked:
                            print(
                                f"  challenge active ({sig.reason}). "
                                "Solve it, then press Enter again."
                            )
                            continue
                        tile = {"url": cur_url}
                        # Surface what's actually saved so the user can sanity-check.
                        bb_match = re.search(r"[?&]bb=([^&]+)", cur_url)
                        if bb_match:
                            tile["bb"] = bb_match.group(1)
                        tiles.append(tile)
                        snap = await self._save_define_snapshot(page, len(tiles))
                        print(
                            f"  +tile #{len(tiles)}: bb={tile.get('bb','-')[:40]} "
                            f"{cur_url[:120]}"
                            + (f" [snapshot: {snap.name}]" if snap else "")
                        )

                    if on_tiles_defined and tiles:
                        on_tiles_defined(tiles)

                if not tiles:
                    print("No tiles defined; nothing to scrape.")
                    return

                print(f"\n=== Phase 2: Scrape {len(tiles)} tile(s) ===")
                for i, tile in enumerate(tiles, 1):
                    url = tile.get("url")
                    if not isinstance(url, str):
                        log.warning("apt.tile.no_url", tile=i)
                        continue
                    log.info("apt.tile.start", tile=i, of=len(tiles), url=url[:160])
                    yielded = 0
                    async for listing in self._paginate_url(
                        page, url, base_query.bbox, seen, label=f"tile{i:03d}"
                    ):
                        yielded += 1
                        yield listing
                    log.info(
                        "apt.tile.done",
                        tile=i,
                        of=len(tiles),
                        yielded=yielded,
                        total=len(seen),
                    )
                    print(f"  tile {i}/{len(tiles)}: yielded {yielded}, total {len(seen)}")

                print(f"\nDone. Unique listings: {len(seen)}")
            finally:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _paginate_url(
        self,
        page: Any,
        base_url: str,
        bbox: BBox | None,
        seen: set[str],
        label: str = "single",
    ) -> AsyncIterator[Listing]:
        """Walk paginated results from a single base URL.

        Page 1: ``goto`` the base URL (carries the server's ``?bb=`` if any).
        Pages 2+: click the in-DOM "Next Page" link inside ``page.expect_navigation``
        so the click + load are atomic. apartments.com's pagination links
        don't include the bbox query — the server keeps it in session, so a
        click preserves the filter. URL nav between pages also looks more
        bot-like than DOM clicks.
        """
        for page_num in range(1, self.settings.search.max_pages + 1):
            if page_num == 1:
                log.info("apt.fetch", label=label, page=page_num, url=base_url[:160])
                html, ok = await self._goto_with_recovery(
                    page, base_url, page_num
                )
                if not ok:
                    break
            else:
                advanced = await self._click_next_page(page, expected_page=page_num)
                if not advanced:
                    log.info("apt.next_unavailable", label=label, prev_page=page_num - 1)
                    break

            await self._scroll_results(page)
            html = await page.content()

            block = detect_block(status=None, html=html, url=page.url)
            if block.blocked:
                log.warning("apt.blocked_after_load", reason=block.reason, page=page_num)
                cur_url = page.url
                html, unblocked = await wait_for_unblock(
                    page, cur_url, log_tag="apt.search"
                )
                if not unblocked:
                    print(
                        f"\n  ⚠ apartments.com still blocked on page {page_num} "
                        "after 20 min wait. Solve in browser, Enter to continue, "
                        "'s' to stop this tile."
                    )
                    cmd = await asyncio.to_thread(input, "  > ")
                    if cmd.strip().lower() == "s":
                        break
                    html = await page.content()

            listings = parse_search_results(html)
            new_count = 0
            for listing in listings:
                if not _within_bbox(listing, bbox):
                    continue
                if listing.listing_id in seen:
                    continue
                seen.add(listing.listing_id)
                new_count += 1
                yield listing

            self._save_page(label, page_num, html, page.url)
            log.info(
                "apt.page_done",
                label=label,
                page=page_num,
                parsed=len(listings),
                new=new_count,
                total=len(seen),
                url=page.url[:160],
            )

            if new_count == 0 and page_num > 1:
                log.info("apt.empty_page", label=label, page=page_num)
                break

    async def _scroll_results(self, page: Any, ticks: int = 6) -> None:
        """Scroll the page in chunks so lazy-loaded placards render.

        apartments.com lazy-loads images and some placard chrome; without a
        bottom-scroll the page contents that *are* in the SSR HTML still
        parse fine, but image URLs and a few late-rendered cards may not.
        Cheap insurance.
        """
        try:
            for _ in range(ticks):
                await page.evaluate(
                    "() => window.scrollBy(0, Math.max(window.innerHeight, 800))"
                )
                await human_pause(self.settings, scale=0.4)
            # End on a definite bottom-tap.
            await page.evaluate(
                "() => window.scrollTo(0, document.body.scrollHeight)"
            )
            await human_pause(self.settings, scale=0.5)
        except Exception as e:  # noqa: BLE001
            log.debug("apt.scroll_failed", err=str(e))

    async def _click_next_page(self, page: Any, expected_page: int) -> bool:
        """Click ``nav#paging a.next`` and atomically wait for the new page.

        Returns True only when navigation has actually occurred (URL changed
        or the in-DOM "current page" marker advanced). False means the link
        wasn't present (genuinely last page) or the click didn't navigate.
        """
        # Pagination sits below the listings — scroll there so it can mount /
        # become visible (Lazy chunks may need a bottom hit before the nav
        # element materializes for the click).
        try:
            await page.evaluate(
                "() => window.scrollTo(0, document.body.scrollHeight)"
            )
        except Exception:  # noqa: BLE001
            pass
        await human_pause(self.settings, scale=0.4)

        # Prefer aria-label so we don't accidentally hit a "next" link on a
        # carousel / nearby section.
        selector = 'a.next[aria-label="Next Page"]'
        try:
            el = await page.wait_for_selector(
                selector, timeout=6_000, state="attached"
            )
        except PlaywrightTimeoutError:
            log.info("apt.next_not_found", expected_page=expected_page)
            return False
        if not el:
            return False

        try:
            href = await el.get_attribute("href")
        except Exception:  # noqa: BLE001
            href = None
        log.info(
            "apt.next_click",
            expected_page=expected_page,
            href=(href or "")[:160],
            cur_url=page.url[:160],
        )

        prev_url = page.url
        try:
            await el.scroll_into_view_if_needed()
            await human_pause(self.settings, scale=0.5)
            # Atomic: click + wait for navigation in one go. Without this
            # wrapper Playwright doesn't auto-wait for the load triggered by
            # an anchor click.
            async with page.expect_navigation(
                wait_until="domcontentloaded", timeout=20_000
            ):
                await el.click()
        except PlaywrightTimeoutError:
            log.warning(
                "apt.next_nav_timeout",
                expected_page=expected_page,
                still_at=page.url[:160],
            )
            return page.url != prev_url
        except Exception as e:  # noqa: BLE001
            log.warning("apt.next_click_failed", err=str(e))
            return False

        # Allow lingering XHRs (analytics, lazy images) a brief window to
        # quiet down. Apartments.com rarely actually idles, so cap aggressively.
        try:
            await page.wait_for_load_state("networkidle", timeout=2_000)
        except PlaywrightTimeoutError:
            pass

        if page.url == prev_url:
            log.warning(
                "apt.next_url_unchanged",
                url=page.url[:160],
                expected_page=expected_page,
            )
            return False
        return True

    async def _goto_with_recovery(
        self, page: Any, url: str, page_num: int
    ) -> tuple[str, bool]:
        """Navigate; on Akamai block, wait for cooldown then prompt as fallback.

        Akamai's "Access Denied" lifts after a ~5-15 min cooldown. We sleep
        10 min and retry; if still blocked, sleep another 10 min; then ask
        the user. Total automated wait ≈ 20 min before any human input.
        """
        for attempt in (1, 2, 3):
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            except PlaywrightTimeoutError as e:
                log.warning("apt.goto_timeout", err=str(e), page=page_num, attempt=attempt)
                if attempt == 3:
                    return "", False
                await asyncio.sleep(2)
                continue
            try:
                await page.wait_for_load_state("networkidle", timeout=2_000)
            except PlaywrightTimeoutError:
                pass
            html = await page.content()
            status = resp.status if resp else None
            block = detect_block(status=status, html=html, url=page.url)
            if not block.blocked:
                await human_pause(self.settings)
                return html, True
            log.warning(
                "apt.blocked",
                reason=block.reason,
                status=status,
                page=page_num,
                attempt=attempt,
            )
            html, unblocked = await wait_for_unblock(
                page, url, log_tag="apt.search"
            )
            if unblocked:
                await human_pause(self.settings)
                return html, True
            print(
                "\n  ⚠ apartments.com still blocked after 20 min wait. "
                "Solve / accept cookies in the browser, then Enter to retry; "
                "'s' to skip this tile."
            )
            cmd = await asyncio.to_thread(input, "  > ")
            if cmd.strip().lower() == "s":
                return html, False
            # Loop back to retry the goto.
        return "", False

    def _save_page(self, label: str, page_num: int, html: str, url: str) -> None:
        if self._run_dir is None:
            return
        prefix = f"{label}_p{page_num:02d}"
        try:
            (self._run_dir / f"{prefix}.html").write_text(html, encoding="utf-8")
            (self._run_dir / f"{prefix}.url.txt").write_text(url, encoding="utf-8")
        except OSError as e:
            log.warning("apt.save_failed", err=str(e), prefix=prefix)

    async def _save_define_snapshot(self, page: Any, tile_idx: int) -> Path | None:
        """Persist a screenshot + HTML + URL the moment a tile is recorded.

        Mirrors Zillow so failures in Phase 2 don't lose Phase 1 evidence.
        """
        if self._run_dir is None:
            return None
        prefix = f"tile{tile_idx:03d}_define"
        try:
            png_path = self._run_dir / f"{prefix}.png"
            await page.screenshot(path=str(png_path), full_page=False)
            (self._run_dir / f"{prefix}.html").write_text(
                await page.content(), encoding="utf-8"
            )
            (self._run_dir / f"{prefix}.url.txt").write_text(
                page.url, encoding="utf-8"
            )
            return png_path
        except Exception as e:  # noqa: BLE001
            log.warning("apt.define_save_failed", err=str(e), tile=tile_idx)
            return None

    def _delete_define_snapshot(self, tile_idx: int) -> None:
        if self._run_dir is None:
            return
        prefix = f"tile{tile_idx:03d}_define"
        for ext in ("png", "html", "url.txt"):
            p = self._run_dir / f"{prefix}.{ext}"
            try:
                p.unlink(missing_ok=True)
            except OSError as e:
                log.warning("apt.snapshot_delete_failed", err=str(e), path=str(p))
