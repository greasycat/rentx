from __future__ import annotations

import asyncio
import html as html_lib
import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from rentx.common.akamai_wait import wait_for_unblock
from rentx.common.amenities import normalize_many
from rentx.common.block_detect import detect_block
from rentx.common.browser import browser_context, human_pause
from rentx.common.config import Settings
from rentx.common.ids import agent_id as _agent_id
from rentx.common.logging_setup import log
from rentx.common.models import Agent, Listing, Review, Unit

NAME = "apartmentscom"

_LDJSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.DOTALL,
)
_UNIT_OPEN_RE = re.compile(
    r'<div class="priceGridModelWrapper js-unitContainer[^"]*"[^>]*>',
)
# Span we scan for one unit's metadata. Apartments.com nests several divs per
# unit (image / column1 / column2 / priceBedRangeInfo / actionLinksContainer),
# so a balanced-close regex is fragile — take a generous window instead.
_UNIT_WINDOW = 6000
_MODEL_NAME_RE = re.compile(r'class="modelName">([^<]+)<')
_RENT_RE = re.compile(r'class="rentLabel">\s*\$?([\d,]+)')
# Match each "<span>2 Beds</span>" / "<span>818 Sq Ft</span>" inside the
# unit window directly. Bracketing `detailsTextWrapper` with a regex is
# brittle because the inner spans are siblings without sibling separators.
_UNIT_DETAIL_SPAN_RE = re.compile(
    r"<span>([\d.,]+\s*(?:beds?|baths?|studio|sq\s*ft))</span>",
    re.IGNORECASE,
)
_STUDIO_SPAN_RE = re.compile(r"<span>(studio)</span>", re.IGNORECASE)
_AMENITY_LABEL_RE = re.compile(r'<p class="amenityLabel">([^<]+)</p>')
_PET_POLICY_RE = re.compile(
    r'<div class="component-body petPolicy[^"]*">(.*?)</div>',
    re.DOTALL,
)
_PARKING_RE = re.compile(
    r'<div class="component-body parking[^"]*">(.*?)</div>',
    re.DOTALL,
)
_UTILITIES_RE = re.compile(
    r'<div[^>]+class="[^"]*utilitiesCard[^"]*"[^>]*>(.*?)</div>\s*</div>\s*</div>',
    re.DOTALL,
)
_LIST_TEXT_RE = re.compile(r"<li[^>]*>([^<]+)</li>", re.DOTALL)
_PHOTO_BG_RE = re.compile(r'data-background-image="([^"]+)"')

# `<div class="propertyRatingWrapper">...<span content="4.2">` carries the
# aggregate rating value. Properties with no reviews have content="0" plus a
# "No Renter Ratings Yet" label.
_RATING_VALUE_RE = re.compile(
    r'class="propertyRatingWrapper".*?<span content="([\d.]+)"',
    re.DOTALL,
)
_NO_REVIEW_RE = re.compile(r'class="no-review-text"')
# Apartments.com renders the review count in a few places; try a small set
# of plausible patterns. We accept "N Reviews", "N Renter Reviews", etc.
_REVIEW_COUNT_RE = re.compile(
    r"\b(\d{1,4})\s+(?:Renter\s+)?Reviews?\b",
    re.IGNORECASE,
)
_RATING_BLOCK_RE = re.compile(
    r'class="propertyRatingWrapper"(.*?)</div>\s*</div>',
    re.DOTALL,
)
_GALLERY_IMG_RE = re.compile(
    r'<img[^>]+(?:src|data-src)="(https://images[^"]+\.(?:jpg|jpeg|png|webp)[^"]*)"',
    re.IGNORECASE,
)
_TAGS_RE = re.compile(r"<[^>]+>")


def _strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", _TAGS_RE.sub(" ", s)).strip()


def _parse_price(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = re.sub(r"[^0-9]", "", str(value))
    return int(digits) if digits else None


def _parse_int(s: str) -> int | None:
    """Pull the first integer from a string, tolerant of comma thousands
    separators (e.g. ``"1,189 Sq Ft"`` -> 1189)."""
    m = re.search(r"\d[\d,]*", s or "")
    if not m:
        return None
    return int(m.group().replace(",", ""))


def _parse_bed_count(text: str) -> int | None:
    """'Studio', '2 Beds', '4 Beds+' → int (None for studio = 0)."""
    if not text:
        return None
    if "studio" in text.lower():
        return 0
    return _parse_int(text)


def _parse_units(html: str) -> list[Unit]:
    """Pull floor-plan + per-unit details from ``js-unitContainer`` blocks.

    The container is too deeply nested for a regex to bracket cleanly, so we
    take a fixed-size window after each opening tag and pull fields from it.
    Two units on the same page never overlap in practice.
    """
    units: list[Unit] = []
    starts = [m.end() for m in _UNIT_OPEN_RE.finditer(html)]
    # Cap each window at the next unit's open so adjacent units don't bleed
    # into each other.
    bounds = starts + [len(html)]
    for i, start in enumerate(starts):
        end = min(start + _UNIT_WINDOW, bounds[i + 1])
        body = html[start:end]
        name = _MODEL_NAME_RE.search(body)
        rent = _RENT_RE.search(body)
        bed: int | None = None
        bath: float | None = None
        sqft: int | None = None
        if _STUDIO_SPAN_RE.search(body):
            bed = 0
        for piece in _UNIT_DETAIL_SPAN_RE.findall(body):
            low = piece.lower()
            if "studio" in low:
                bed = 0
            elif "bed" in low:
                bed = _parse_int(piece)
            elif "bath" in low:
                m = re.search(r"([\d.]+)", piece)
                if m:
                    try:
                        bath = float(m.group(1))
                    except ValueError:
                        pass
            elif "sq" in low and "ft" in low:
                sqft = _parse_int(piece)
        unit = Unit(
            bed=bed,
            bath=bath,
            sqft=sqft,
            price=_parse_price(rent.group(1)) if rent else None,
            unit_label=html_lib.unescape(name.group(1).strip()) if name else None,
        )
        # Drop trailing/empty fragments (e.g. a unit-marker partially captured
        # in another unit's window). A real unit has at least a name or price.
        if unit.unit_label or unit.price:
            units.append(unit)
    return units


def _parse_amenities(html: str) -> list[str]:
    raws = [
        html_lib.unescape(m.strip()) for m in _AMENITY_LABEL_RE.findall(html) if m.strip()
    ]
    return normalize_many(raws)


def _parse_pet_policy(html: str) -> str | None:
    """Best-effort extraction of the pet section's free-text body.

    apartments.com nests the pet block deeply (multiple component-rows
    inside ``component-body pets``); a balanced-tag regex is impossible.
    Take a generous window after the section opens, strip tags, and cap.
    """
    m = re.search(
        r'<div[^>]+class="[^"]*component-body\s+pets[^"]*"[^>]*>',
        html,
    )
    if not m:
        return None
    snippet = html[m.end() : m.end() + 4000]
    body = _strip_tags(snippet)
    return body[:400] if body else None


# Apartments.com has two pet-section markup variants:
#   (a) Structured: ``<h3>Cats Allowed</h3>`` headers inside
#       ``<div class="component-body pets">``.
#   (b) Compact:    ``<span>Cats</span>`` / ``<span>Dogs</span>`` inside
#       ``<div class="component-body pet-fees">``, with policy text below.
# We detect both — either presence of a species heading means that species
# is allowed.
_CATS_ALLOWED_RE = re.compile(r"\bCats?\s+Allowed\b", re.IGNORECASE)
_DOGS_ALLOWED_RE = re.compile(r"\bDogs?\s+Allowed\b", re.IGNORECASE)
_NO_PETS_RE = re.compile(r"\bNo\s+Pets?\s+Allowed\b", re.IGNORECASE)
_PET_SECTION_RE = re.compile(
    r'<div[^>]+class="[^"]*component-body\s+pets?(?:-fees)?[^"]*"[^>]*>',
)
# Compact-form species header: a header span containing just "Cats" / "Dogs".
_COMPACT_HEADER_RE = re.compile(
    r'<span\s+class="component-row\s+header-column[^"]*">\s*<span>\s*'
    r'(Cats?|Dogs?)\s*</span>',
    re.IGNORECASE | re.DOTALL,
)


def _parse_pet_flags(html: str) -> tuple[bool | None, bool | None]:
    """Return (cats_allowed, dogs_allowed). ``None`` means unknown.

    Looks at every pet-related section on the page (there can be more than
    one — fees + policies tabs). Combines signals across all variants.
    """
    cats: bool | None = None
    dogs: bool | None = None
    saw_no_pets = False
    for m in _PET_SECTION_RE.finditer(html):
        window = html[m.end() : m.end() + 6000]
        if _NO_PETS_RE.search(window):
            saw_no_pets = True
            continue
        if _CATS_ALLOWED_RE.search(window):
            cats = True
        if _DOGS_ALLOWED_RE.search(window):
            dogs = True
        for sp in (h.lower() for h in _COMPACT_HEADER_RE.findall(window)):
            if sp.startswith("cat"):
                cats = True
            elif sp.startswith("dog"):
                dogs = True
    if saw_no_pets and cats is None and dogs is None:
        return False, False
    if cats is None and dogs is None:
        return None, None
    # If only one species is detected, treat the other as not-allowed
    # (apartments.com renders an explicit section per allowed species).
    return cats or False, dogs or False


def _parse_parking(html: str) -> str | None:
    m = _PARKING_RE.search(html)
    if not m:
        return None
    body = _strip_tags(m.group(1))
    return body[:200] if body else None


def _parse_utilities(html: str) -> list[str]:
    m = _UTILITIES_RE.search(html)
    if not m:
        return []
    items = [
        html_lib.unescape(_strip_tags(li))
        for li in _LIST_TEXT_RE.findall(m.group(1))
    ]
    cleaned = [s for s in (i.strip() for i in items) if s and len(s) <= 60]
    return cleaned[:20]


def _parse_rating(html: str) -> tuple[float | None, int | None]:
    """Pull (avg_rating, review_count) from the renter-rating widget.

    Returns ``(None, 0)`` when the page renders the explicit "No Renter
    Ratings Yet" placard, otherwise tries to find a numeric rating + a
    nearby ``"N Reviews"`` count. Falls back to ``(None, None)`` when the
    rating widget isn't recognizable.
    """
    block = _RATING_BLOCK_RE.search(html)
    if block is None:
        return None, None
    body = block.group(1)
    no_reviews = bool(_NO_REVIEW_RE.search(body))
    val_match = _RATING_VALUE_RE.search(html)
    raw_value = val_match.group(1) if val_match else None
    rating: float | None = None
    if raw_value:
        try:
            v = float(raw_value)
        except ValueError:
            v = 0.0
        rating = v if v > 0 else None
    if no_reviews:
        return rating, 0
    count_match = _REVIEW_COUNT_RE.search(body)
    count = int(count_match.group(1)) if count_match else None
    return rating, count


def _parse_photo_urls(html: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for url in _PHOTO_BG_RE.findall(html):
        if url.startswith("http") and url not in seen:
            seen.add(url)
            out.append(html_lib.unescape(url))
    for url in _GALLERY_IMG_RE.findall(html):
        if url not in seen:
            seen.add(url)
            out.append(html_lib.unescape(url))
    return out


def _parse_realestate_listing(html: str) -> dict[str, Any] | None:
    """Pull the top-level Product/RealEstateListing from JSON-LD."""
    for body in _LDJSON_RE.findall(html):
        try:
            data = json.loads(body.strip())
        except json.JSONDecodeError:
            continue
        graph = data.get("@graph") if isinstance(data, dict) else None
        if not isinstance(graph, list):
            continue
        for node in graph:
            if not isinstance(node, dict):
                continue
            t = node.get("@type")
            if t == "RealEstateListing" or (
                isinstance(t, list) and "RealEstateListing" in t
            ):
                return node
    return None


def _reviews_from_jsonld(rel: dict[str, Any], listing_id_: str) -> list[Review]:
    """Build Review objects from ``RealEstateListing.review`` entries.

    Apartments.com pages with reviews ship them server-side inside the
    Product JSON-LD as a ``review: [...]`` array. Each entry has
    ``author.name``, ``datePublished``, and ``ReviewBody`` (note the
    capital R — schema.org casing is mixed in their template).
    """
    from rentx.common.ids import review_id
    from rentx.review.normalize import parse_date

    raw = rel.get("review") if isinstance(rel.get("review"), list) else None
    if not raw:
        return []
    out: list[Review] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = item.get("ReviewBody") or item.get("reviewBody") or item.get("description")
        if not isinstance(text, str) or not text.strip():
            continue
        rating_obj = item.get("reviewRating") or {}
        rating: int | None = None
        if isinstance(rating_obj, dict):
            rv = rating_obj.get("ratingValue")
            try:
                rating = int(float(rv)) if rv is not None else None
            except (TypeError, ValueError):
                rating = None
        author = item.get("author") or {}
        author_name: str | None = None
        if isinstance(author, dict):
            n = author.get("name")
            if isinstance(n, str):
                author_name = n
        out.append(
            Review(
                review_id=review_id(listing_id_, text),
                listing_id=listing_id_,
                source=NAME,
                text=text.strip(),
                rating=rating,
                date=parse_date(item.get("datePublished")),
                author_handle=author_name,
            )
        )
    return out


def _aggregate_from_jsonld(
    rel: dict[str, Any],
) -> tuple[float | None, int | None]:
    """Pull (avg_rating, review_count) from ``aggregateRating``."""
    agg = rel.get("aggregateRating")
    if not isinstance(agg, dict):
        return None, None
    rating: float | None = None
    rv = agg.get("ratingValue")
    if rv is not None:
        try:
            f = float(rv)
            rating = f if f > 0 else None
        except (TypeError, ValueError):
            pass
    count: int | None = None
    rc = agg.get("ratingCount") or agg.get("reviewCount")
    if rc is not None:
        try:
            count = int(rc)
        except (TypeError, ValueError):
            pass
    return rating, count


def parse_detail(
    html: str, listing: Listing
) -> tuple[Listing, list[Review], list[str]]:
    """Pure-function: take detail-page HTML, return enriched Listing, reviews,
    and the list of photo URLs. Reviews are not currently extracted from
    apartments.com — they're mounted by Knockout.js post-render and need a
    separate fetch — so we always return ``[]`` for now.
    """
    rel = _parse_realestate_listing(html) or {}
    me = rel.get("mainEntity") if isinstance(rel.get("mainEntity"), dict) else {}

    units = _parse_units(html)
    if not units:
        units = list(listing.units)

    amenities = _parse_amenities(html) or list(listing.amenities)

    pet_policy = _parse_pet_policy(html) or listing.pet_policy
    if pet_policy is None and isinstance(me.get("petsAllowed"), bool):
        pet_policy = "yes" if me["petsAllowed"] else "no"

    cats_allowed, dogs_allowed = _parse_pet_flags(html)
    if cats_allowed is None and dogs_allowed is None:
        # Fall back to the JSON-LD coarse boolean: if pets generally allowed,
        # mark both unknown-but-likely (None). If explicitly false, both False.
        if me.get("petsAllowed") is False:
            cats_allowed = False
            dogs_allowed = False
    cats_allowed = (
        cats_allowed if cats_allowed is not None else listing.cats_allowed
    )
    dogs_allowed = (
        dogs_allowed if dogs_allowed is not None else listing.dogs_allowed
    )

    parking = _parse_parking(html) or listing.parking
    utilities = _parse_utilities(html) or list(listing.utilities_included)

    photo_urls = _parse_photo_urls(html)
    photo_count = len(photo_urls) if photo_urls else listing.photo_count

    # Aggregate rating: JSON-LD first (authoritative), DOM-scan fallback
    # for older / oddly-rendered pages.
    avg_rating, review_count = _aggregate_from_jsonld(rel)
    if avg_rating is None and review_count is None:
        avg_rating, review_count = _parse_rating(html)

    raw_reviews = _reviews_from_jsonld(rel, listing.listing_id)

    phone = rel.get("telephone") or (listing.agent.phone if listing.agent else None)
    name = rel.get("name") or listing.name

    agent = listing.agent
    if phone and (agent is None or not agent.phone):
        agent = Agent(
            agent_id=f"apartmentscom:{_agent_id(name, phone)}",
            name=None,
            phone=phone.replace(" ", "").replace("-", ""),
        )

    enriched = listing.model_copy(
        update={
            "name": name or listing.name,
            "units": units,
            "amenities": amenities,
            "pet_policy": pet_policy,
            "cats_allowed": cats_allowed,
            "dogs_allowed": dogs_allowed,
            "parking": parking,
            "utilities_included": utilities,
            "photo_count": photo_count if photo_count is not None else listing.photo_count,
            "agent": agent or listing.agent,
            "agent_email_status": "form_only" if agent else listing.agent_email_status,
            "review_count": review_count if review_count is not None else listing.review_count,
            "avg_rating": avg_rating if avg_rating is not None else listing.avg_rating,
            "enriched_at": datetime.now(timezone.utc),
        }
    )
    return enriched, raw_reviews, photo_urls


def _disk_html_index(raw_dir: Path) -> dict[str, Path]:
    """Map ``lid[:16]`` -> latest cached detail HTML path."""
    detail_root = raw_dir / NAME / "detail"
    if not detail_root.exists():
        return {}
    out: dict[str, Path] = {}
    for p in detail_root.rglob("*.html"):
        prev = out.get(p.stem)
        if prev is None or p.stat().st_mtime > prev.stat().st_mtime:
            out[p.stem] = p
    return out


class ApartmentscomDetailSource:
    name = NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._run_dir: Path | None = None

    def _start_run_dir(self) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        date = ts[:8]
        out = (
            self.settings.raw_dir / NAME / "detail"
            / f"{date[:4]}-{date[4:6]}-{date[6:8]}" / ts
        )
        out.mkdir(parents=True, exist_ok=True)
        self._run_dir = out
        log.info("apt.detail.run_dir", path=str(out))
        return out

    async def _trigger_reviews_load(self, page: Any) -> None:
        """Click the top-nav Reviews anchor and wait for cards to mount.

        apartments.com defers review rendering — the section sits behind a
        Knockout binding (``data-bind="with: reviewsVm"``) that only fires
        once the user scrolls there. Clicking the sticky-header anchor (or
        scrolling ``#reviewsWrapper`` into view) triggers the XHR + render.

        Properties with zero reviews still show a "No Renter Ratings Yet"
        placard, so the wait must time out gracefully without failing.
        """
        try:
            # Prefer the explicit anchor button — it both scrolls and emits
            # the click event the Knockout view-model expects.
            btn = await page.query_selector(
                'button.js-stickyHeaderAnchor[data-sectionid="reviewsWrapper"]'
            )
            if btn:
                try:
                    await btn.scroll_into_view_if_needed()
                    await btn.click()
                except Exception:  # noqa: BLE001
                    pass
            else:
                await page.evaluate(
                    "() => { const e = document.getElementById('reviewsWrapper');"
                    " if (e) e.scrollIntoView({behavior: 'instant', block: 'start'}); }"
                )
            # Wait for either a populated review card or the explicit
            # no-reviews placard. Whichever lands first means the section
            # has rendered. Cap aggressively so we don't stall on properties
            # whose XHR never fires.
            try:
                await page.wait_for_selector(
                    '.js-Reviews [class*="review"], .reviewCard, '
                    '[data-bind*="paginatedReviews"] > div, .no-review-text',
                    timeout=4_000,
                )
            except PlaywrightTimeoutError:
                pass
            # Tiny settle so scrollIntoView completes its lazy loads.
            await human_pause(self.settings, scale=0.3)
        except Exception as e:  # noqa: BLE001
            log.debug("apt.detail.review_trigger_failed", err=str(e))

    async def _fetch(self, page: Any, url: str) -> tuple[str, bool]:
        """Navigate to a detail URL; prompt user on Akamai block."""
        for attempt in (1, 2, 3):
            t0 = time.monotonic()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            except PlaywrightTimeoutError as e:
                log.warning(
                    "apt.detail.goto_timeout",
                    err=str(e),
                    attempt=attempt,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
                if attempt == 3:
                    return "", False
                await asyncio.sleep(1)
                continue
            t_goto = time.monotonic() - t0
            try:
                await page.wait_for_load_state("networkidle", timeout=2_000)
            except PlaywrightTimeoutError:
                pass
            html = await page.content()
            block = detect_block(status=None, html=html, url=page.url)
            log.info(
                "apt.detail.fetched",
                t_goto_ms=int(t_goto * 1000),
                bytes=len(html),
                blocked=block.blocked,
            )
            if not block.blocked:
                # Reviews on apartments.com are Knockout-mounted lazily.
                # Clicking the sticky-header "Reviews" anchor scrolls to
                # the section and triggers the XHR / template render. After
                # that, page.content() includes any populated review cards.
                await self._trigger_reviews_load(page)
                html = await page.content()
                await human_pause(self.settings, scale=0.5)
                return html, True
            log.warning("apt.detail.blocked", reason=block.reason, attempt=attempt)
            html, unblocked = await wait_for_unblock(
                page, url, log_tag="apt.detail"
            )
            if unblocked:
                await self._trigger_reviews_load(page)
                html = await page.content()
                await human_pause(self.settings, scale=0.5)
                return html, True
            print(
                f"\n  ⚠ apartments.com still blocked on detail after 20 min "
                f"wait ({block.reason}). Solve in browser, Enter to retry, "
                "'s' to skip listing."
            )
            cmd = await asyncio.to_thread(input, "  > ")
            if cmd.strip().lower() == "s":
                return html, False
        return "", False

    async def _save_page(self, listing_id_: str, html: str, url: str) -> None:
        if self._run_dir is None:
            return
        prefix = listing_id_[:16]
        run_dir = self._run_dir

        def _write() -> None:
            try:
                (run_dir / f"{prefix}.html").write_text(html, encoding="utf-8")
                (run_dir / f"{prefix}.url.txt").write_text(url, encoding="utf-8")
            except OSError as e:
                log.warning("apt.detail.save_failed", err=str(e), id=prefix)

        await asyncio.to_thread(_write)

    def _photo_dir(self, listing_id_: str) -> Path:
        return self.settings.raw_dir / NAME / "photos" / listing_id_[:16]

    def _existing_photo_count(self, listing_id_: str) -> int:
        d = self._photo_dir(listing_id_)
        if not d.exists():
            return 0
        return sum(1 for p in d.iterdir() if p.is_file())

    async def _save_photos(
        self,
        ctx: Any,
        listing_id_: str,
        urls: list[str],
        max_n: int,
        captured: dict[str, bytes] | None = None,
        referer: str | None = None,
    ) -> int:
        """Save up to ``max_n`` photos.

        Tries the in-memory ``captured`` map first — the browser already
        loaded those images while rendering the detail page (full Referer /
        cookies, no extra request, no Akamai 403). Falls back to
        ``ctx.request.get`` (with explicit Referer) only for URLs the
        browser didn't fetch.
        """
        if max_n <= 0 or not urls:
            return 0
        prefix = listing_id_[:16]
        out_dir = self._photo_dir(listing_id_)
        out_dir.mkdir(parents=True, exist_ok=True)
        captured = captured or {}
        saved = 0
        from_browser = 0
        request = ctx.request
        headers = {
            "Referer": referer or "https://www.apartments.com/",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        for i, url in enumerate(urls[:max_n], 1):
            ext = ".jpg"
            for cand in (".webp", ".png", ".jpeg", ".jpg"):
                if url.lower().split("?", 1)[0].endswith(cand):
                    ext = cand
                    break
            out_path = out_dir / f"photo_{i:03d}{ext}"
            if out_path.exists():
                saved += 1
                continue

            body: bytes | None = captured.get(url)
            if body is not None:
                from_browser += 1
            else:
                try:
                    resp = await request.get(url, headers=headers, timeout=10_000)
                    if not resp.ok:
                        log.warning(
                            "apt.photo.bad_status",
                            id=prefix,
                            i=i,
                            status=resp.status,
                        )
                        continue
                    body = await resp.body()
                except Exception as e:  # noqa: BLE001
                    log.warning(
                        "apt.photo.fetch_failed", id=prefix, i=i, err=str(e)
                    )
                    continue

            try:
                await asyncio.to_thread(out_path.write_bytes, body)
                saved += 1
            except OSError as e:
                log.warning("apt.photo.write_failed", id=prefix, i=i, err=str(e))
        if saved:
            log.debug(
                "apt.photo.saved",
                id=prefix,
                saved=saved,
                from_browser=from_browser,
                from_request=saved - from_browser,
            )
        return saved

    async def iter_enrich(
        self,
        listings: list[Listing],
        limit: int | None = None,
        save_photos: bool = True,
        photos_max: int = 10,
    ):
        """Yield ``(enriched_listing, raw_reviews)`` per listing."""
        self._start_run_dir()
        target = listings if limit is None else listings[:limit]
        cache = _disk_html_index(self.settings.raw_dir)
        log.info("apt.detail.cache_index", entries=len(cache))
        async with browser_context(self.settings, NAME) as ctx:
            blocked_types = {"media", "font"}

            async def _block_assets(route, request):  # noqa: ANN001
                if request.resource_type in blocked_types:
                    await route.abort()
                else:
                    await route.continue_()

            await ctx.route("**/*", _block_assets)

            page = await ctx.new_page()
            page.set_default_timeout(15_000)
            page.set_default_navigation_timeout(20_000)

            # Capture image responses as the page loads them. The browser
            # fires real Referer/UA/cookies, so Akamai's image CDN doesn't
            # 403 us. We later look up captured bytes by URL when saving
            # photos — no second request needed.
            captured_images: dict[str, bytes] = {}

            async def _on_response(resp):  # noqa: ANN001
                try:
                    rt = resp.request.resource_type
                    if rt != "image":
                        return
                    if not resp.ok:
                        return
                    if "images" not in resp.url:
                        return
                    body = await resp.body()
                except Exception:  # noqa: BLE001
                    return
                captured_images[resp.url] = body

            page.on("response", _on_response)
            try:
                live_seen = False
                for i, listing in enumerate(target, 1):
                    cache_path = cache.get(listing.listing_id[:16])
                    from_cache = cache_path is not None
                    captured_images.clear()

                    if not from_cache and live_seen:
                        delay = random.uniform(7.0, 10.0)
                        log.debug("apt.detail.pause", seconds=round(delay, 2))
                        await asyncio.sleep(delay)

                    log.info(
                        "apt.detail.fetch",
                        i=i,
                        of=len(target),
                        url=listing.url[:160],
                        cached=from_cache,
                    )

                    html = ""
                    if from_cache:
                        try:
                            html = await asyncio.to_thread(
                                cache_path.read_text, encoding="utf-8"
                            )
                        except OSError as e:
                            log.warning(
                                "apt.detail.cache_read_failed",
                                err=str(e),
                                path=str(cache_path),
                            )
                            from_cache = False
                            html = ""

                    if not from_cache:
                        live_seen = True
                        html, ok = await self._fetch(page, listing.url)
                        if not ok:
                            yield (
                                listing.model_copy(update={"status": "stale"}),
                                [],
                            )
                            continue
                        await self._save_page(listing.listing_id, html, page.url)

                    enriched, reviews, photo_urls = parse_detail(html, listing)

                    saved_photos = 0
                    if save_photos and photo_urls:
                        existing = self._existing_photo_count(listing.listing_id)
                        if existing < min(photos_max, len(photo_urls)):
                            saved_photos = await self._save_photos(
                                ctx,
                                listing.listing_id,
                                photo_urls,
                                photos_max,
                                captured=captured_images,
                                referer=listing.url,
                            )
                        else:
                            saved_photos = existing

                    log.info(
                        "apt.detail.done",
                        id=listing.listing_id[:12],
                        from_cache=from_cache,
                        units=len(enriched.units),
                        amenities=len(enriched.amenities),
                        photos=saved_photos,
                    )

                    yield enriched, reviews
            finally:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass
