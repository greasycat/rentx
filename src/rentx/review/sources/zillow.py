from __future__ import annotations

import asyncio
import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from rentx.common.amenities import normalize_many
from rentx.common.block_detect import detect_block
from rentx.common.browser import browser_context, human_pause
from rentx.common.config import Settings
from rentx.common.ids import review_id
from rentx.common.logging_setup import log
from rentx.common.models import Agent, Listing, Review, Unit
from rentx.review.normalize import parse_date

NAME = "zillow"

_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
# Anchored at ``mailto:`` to avoid catastrophic backtracking on large HTML.
# A free-form email regex over 1.5MB pages can spin for tens of seconds —
# every literal email on Zillow is a mailto: link anyway.
_MAILTO_RE = re.compile(
    r'mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})'
)
_CONTACT_FORM_HINT = re.compile(r"contact[^<]{0,40}form", re.IGNORECASE)

_PET_KEYS = ("petPolicy", "pets", "petsAllowed")
_PARKING_KEYS = ("parking", "parkingType", "parkingDescription")
_UTIL_KEYS = ("utilitiesIncluded", "includedUtilities")


def _extract_next_data(html: str) -> dict[str, Any] | None:
    m = _NEXT_DATA_RE.search(html)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


class _ScanResult:
    """Bag of fields collected in a single walk of __NEXT_DATA__."""

    __slots__ = (
        "plans",
        "amenities",
        "pet_policy",
        "parking",
        "utilities",
        "photo_count",
        "photo_list_count",
        "photo_urls",
        "agent_name",
        "agent_phone",
        "agent_email",
        "agency",
        "form_url",
        "reviews",
        "single_home",
    )

    def __init__(self) -> None:
        self.plans: list[Any] | None = None
        self.amenities: list[str] = []
        self.pet_policy: str | None = None
        self.parking: str | None = None
        self.utilities: list[str] = []
        self.photo_count: int | None = None
        self.photo_list_count: int | None = None
        self.photo_urls: list[str] = []
        self.agent_name: str | None = None
        self.agent_phone: str | None = None
        self.agent_email: str | None = None
        self.agency: str | None = None
        self.form_url: str | None = None
        self.reviews: list[dict[str, Any]] = []
        self.single_home: dict[str, Any] | None = None


_AMENITY_KEY = "amenities"
_PLANS_KEY = "floorPlans"
_REVIEW_KEYS = ("reviews", "tenantReviews", "buildingReviews")
_PHOTO_LIST_KEYS = ("photos", "originalPhotos", "responsivePhotos")


def _best_photo_url(item: Any) -> str | None:
    """Pick the best-resolution URL from a Zillow photo entry.

    Shapes seen in __NEXT_DATA__:
      - bare string URL
      - {"url": "..."}
      - {"mixedSources": {"jpeg": [{"url", "width"}, ...], "webp": [...]}}
      - {"caption", "subjectType", "url"}
    """
    if isinstance(item, str) and item.startswith("http"):
        return item
    if not isinstance(item, dict):
        return None
    mixed = item.get("mixedSources")
    if isinstance(mixed, dict):
        for fmt in ("jpeg", "jpg", "webp"):
            arr = mixed.get(fmt)
            if isinstance(arr, list) and arr:
                # Prefer the largest width.
                best = max(
                    (x for x in arr if isinstance(x, dict) and isinstance(x.get("url"), str)),
                    key=lambda x: x.get("width") or 0,
                    default=None,
                )
                if best:
                    return best["url"]
    for k in ("url", "src", "href"):
        v = item.get(k)
        if isinstance(v, str) and v.startswith("http"):
            return v
    return None


def _photo_urls_from_list(items: list[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        u = _best_photo_url(it)
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _scan(root: Any) -> _ScanResult:
    """Single iterative DFS over the JSON tree — collects every field we need.

    Each previous extractor walked the whole tree independently; on Zillow's
    1-3 MB ``__NEXT_DATA__`` payloads that compounded to tens of seconds per
    listing. This one-pass scan is roughly 8x cheaper.
    """
    res = _ScanResult()
    stack: list[Any] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            # ---- collect interesting keys on this node ----
            if res.plans is None:
                v = node.get(_PLANS_KEY)
                if isinstance(v, list):
                    res.plans = v

            v = node.get(_AMENITY_KEY)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        res.amenities.append(item)
                    elif isinstance(item, dict):
                        n = item.get("name")
                        if isinstance(n, str):
                            res.amenities.append(n)
                        items = item.get("items")
                        if isinstance(items, list):
                            res.amenities.extend(
                                s for s in items if isinstance(s, str)
                            )

            if res.pet_policy is None:
                for k in _PET_KEYS:
                    val = node.get(k)
                    if isinstance(val, str) and val.strip():
                        res.pet_policy = val.strip()
                        break
                    if isinstance(val, bool):
                        res.pet_policy = "yes" if val else "no"
                        break
            if res.parking is None:
                for k in _PARKING_KEYS:
                    val = node.get(k)
                    if isinstance(val, str) and val.strip():
                        res.parking = val.strip()
                        break
                    if isinstance(val, bool):
                        res.parking = "yes" if val else "no"
                        break
            if not res.utilities:
                for k in _UTIL_KEYS:
                    val = node.get(k)
                    if isinstance(val, list) and all(isinstance(x, str) for x in val):
                        res.utilities = list(val)
                        break

            if res.photo_count is None:
                pc = node.get("photoCount")
                if isinstance(pc, int):
                    res.photo_count = pc
            if res.photo_list_count is None:
                for k in _PHOTO_LIST_KEYS:
                    val = node.get(k)
                    if isinstance(val, list) and val:
                        res.photo_list_count = len(val)
                        if not res.photo_urls:
                            res.photo_urls = _photo_urls_from_list(val)
                        break

            if res.agent_name is None:
                for k in ("agentName", "listedBy", "brokerName"):
                    val = node.get(k)
                    if isinstance(val, str) and val.strip():
                        res.agent_name = val.strip()
                        break
            if res.agent_phone is None:
                for k in ("agentPhoneNumber", "phoneNumber", "phone"):
                    val = node.get(k)
                    if isinstance(val, str) and val.strip():
                        res.agent_phone = val.strip()
                        break
            if res.agent_email is None:
                for k in ("agentEmail", "email"):
                    val = node.get(k)
                    if isinstance(val, str) and "@" in val:
                        res.agent_email = val.strip()
                        break
            if res.agency is None:
                for k in ("brokerageName", "agencyName"):
                    val = node.get(k)
                    if isinstance(val, str) and val.strip():
                        res.agency = val.strip()
                        break
            if res.form_url is None:
                for k in ("contactFormUrl", "contactUrl"):
                    val = node.get(k)
                    if isinstance(val, str) and val.startswith("http"):
                        res.form_url = val
                        break

            for k in _REVIEW_KEYS:
                val = node.get(k)
                if isinstance(val, list):
                    res.reviews.extend(x for x in val if isinstance(x, dict))

            if (
                res.single_home is None
                and "bedrooms" in node
                and "bathrooms" in node
            ):
                res.single_home = node

            # ---- recurse into containers only ----
            for v in node.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(node, list):
            for v in node:
                if isinstance(v, (dict, list)):
                    stack.append(v)
    return res


def _parse_price(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = re.sub(r"[^0-9]", "", str(value))
    return int(digits) if digits else None


def _units_from_plans(plans: list[Any]) -> list[Unit]:
    """Build Unit list from a ``floorPlans`` array. Splits out subunits when
    present, otherwise emits one Unit per floor plan."""
    units: list[Unit] = []
    for fp in plans:
        if not isinstance(fp, dict):
            continue
        label = fp.get("name") or fp.get("floorPlanName")
        beds = fp.get("beds") if isinstance(fp.get("beds"), int) else fp.get("bedrooms")
        baths = (
            fp.get("baths")
            if isinstance(fp.get("baths"), (int, float))
            else fp.get("bathrooms")
        )
        sqft = fp.get("sqft") or fp.get("squareFeet")
        avail = parse_date(fp.get("availableFrom") or fp.get("dateAvailable"))
        sub = fp.get("units")
        if isinstance(sub, list) and sub:
            for u in sub:
                units.append(
                    Unit(
                        bed=u.get("beds") if isinstance(u.get("beds"), int) else beds,
                        bath=u.get("baths")
                        if isinstance(u.get("baths"), (int, float))
                        else baths,
                        sqft=u.get("sqft") or sqft,
                        price=_parse_price(u.get("price") or u.get("monthlyRent")),
                        available_from=parse_date(u.get("availableFrom")) or avail,
                        unit_label=u.get("unitNumber") or u.get("unit") or label,
                    )
                )
        else:
            price_range = fp.get("priceRange") if isinstance(fp.get("priceRange"), dict) else {}
            units.append(
                Unit(
                    bed=beds,
                    bath=baths,
                    sqft=sqft,
                    price=_parse_price(fp.get("price") or price_range.get("min")),
                    available_from=avail,
                    unit_label=label,
                )
            )
    return units


def _agent_from_scan(scan: _ScanResult, html: str) -> tuple[Agent | None, str]:
    name, phone, agency, form_url = (
        scan.agent_name,
        scan.agent_phone,
        scan.agency,
        scan.form_url,
    )
    email = scan.agent_email
    if email is None:
        m = _MAILTO_RE.search(html)
        if m:
            email = m.group(1)

    has_form = bool(form_url) or bool(_CONTACT_FORM_HINT.search(html))
    if email:
        status = "direct"
    elif has_form:
        status = "form_only"
    else:
        status = "none"

    if not (name or phone or email or agency or form_url):
        return None, status

    from rentx.common.ids import agent_id as _agent_id

    return (
        Agent(
            agent_id=f"zillow:{_agent_id(name, email or phone)}",
            name=name,
            phone=phone,
            email=email,
            agency=agency,
            contact_form_url=form_url,
        ),
        status,
    )


def _reviews_from_scan(
    raw: list[dict[str, Any]], listing_id_: str
) -> list[Review]:
    out: list[Review] = []
    for c in raw:
        text = (
            c.get("text")
            or c.get("body")
            or c.get("comment")
            or c.get("review")
            or c.get("description")
        )
        if not isinstance(text, str) or not text.strip():
            continue
        rating = c.get("rating") or c.get("stars") or c.get("overallRating")
        try:
            rating_int = int(rating) if rating is not None else None
        except (TypeError, ValueError):
            rating_int = None
        out.append(
            Review(
                review_id=review_id(listing_id_, text),
                listing_id=listing_id_,
                source=NAME,
                text=text.strip(),
                rating=rating_int,
                date=parse_date(c.get("date") or c.get("createdAt") or c.get("postedAt")),
                author_handle=(
                    c.get("authorHandle") or c.get("author") or c.get("userName")
                ),
            )
        )
    return out


def parse_detail(
    html: str, listing: Listing
) -> tuple[Listing, list[Review], list[str]]:
    """Pure-function: take detail-page HTML, return enriched Listing, reviews,
    and the list of photo URLs found in the embedded JSON.

    Safe to call on any input — unrecognized shapes simply yield no enrichment.
    """
    data = _extract_next_data(html)
    if data is None:
        return listing, [], []

    scan = _scan(data)

    if scan.plans:
        units = _units_from_plans(scan.plans)
    else:
        units = []
        if scan.single_home:
            hdp = scan.single_home
            units.append(
                Unit(
                    bed=hdp.get("bedrooms"),
                    bath=hdp.get("bathrooms"),
                    sqft=hdp.get("livingArea") or hdp.get("sqft"),
                    price=_parse_price(hdp.get("price") or hdp.get("rentZestimate")),
                )
            )
    if not units:
        units = list(listing.units)

    amenities = normalize_many(scan.amenities) or list(listing.amenities)
    pet = scan.pet_policy or listing.pet_policy
    parking = scan.parking or listing.parking
    utilities = scan.utilities or list(listing.utilities_included)
    photo_count = (
        scan.photo_count
        if scan.photo_count is not None
        else scan.photo_list_count
    )
    agent, status = _agent_from_scan(scan, html)
    reviews = _reviews_from_scan(scan.reviews, listing.listing_id)

    enriched = listing.model_copy(
        update={
            "units": units,
            "amenities": amenities,
            "pet_policy": pet,
            "parking": parking,
            "utilities_included": utilities,
            "photo_count": photo_count if photo_count is not None else listing.photo_count,
            "agent": agent or listing.agent,
            "agent_email_status": status if agent else listing.agent_email_status,
            "enriched_at": datetime.now(timezone.utc),
        }
    )
    return enriched, reviews, list(scan.photo_urls)


def _disk_html_index(raw_dir: Path) -> dict[str, Path]:
    """Map ``lid[:16]`` -> latest cached HTML path under raw/zillow/detail.

    When a listing has been fetched in any prior run (even one that died
    before the parquet upsert), its HTML lives at
    ``raw/zillow/detail/<date>/<run>/<lid_prefix>.html``. Re-runs prefer
    that cache over a live fetch.
    """
    detail_root = raw_dir / NAME / "detail"
    if not detail_root.exists():
        return {}
    out: dict[str, Path] = {}
    for p in detail_root.rglob("*.html"):
        prev = out.get(p.stem)
        # Latest mtime wins so stale partial-fetches don't shadow good ones.
        if prev is None or p.stat().st_mtime > prev.stat().st_mtime:
            out[p.stem] = p
    return out


class ZillowDetailSource:
    name = NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._run_dir: Path | None = None

    def _start_run_dir(self) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        date = ts[:8]
        out = self.settings.raw_dir / NAME / "detail" / f"{date[:4]}-{date[4:6]}-{date[6:8]}" / ts
        out.mkdir(parents=True, exist_ok=True)
        self._run_dir = out
        log.info("zillow.detail.run_dir", path=str(out))
        return out

    async def _fetch(self, page: Any, url: str) -> tuple[str, bool]:
        """Navigate, settle, return (html, ok). Prompts on bot challenge.

        Strategy: SSR'd ``__NEXT_DATA__`` is in the initial HTML, so we just
        need the script tag in the DOM — not full DOMContentLoaded. We poll
        for it and bail early. Resource blocking (set up at context level)
        keeps goto fast by skipping images/fonts/css.
        """
        for attempt in (1, 2, 3):
            t0 = time.monotonic()
            try:
                # ``commit`` returns as soon as the navigation response is
                # received — much earlier than domcontentloaded. We then
                # poll for __NEXT_DATA__ ourselves.
                await page.goto(url, wait_until="commit", timeout=12_000)
            except PlaywrightTimeoutError as e:
                log.warning(
                    "zillow.detail.goto_timeout",
                    err=str(e),
                    attempt=attempt,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
                if attempt == 3:
                    return "", False
                await asyncio.sleep(1)
                continue
            t_goto = time.monotonic() - t0

            # Wait for the SSR'd payload script tag to be parsed into the DOM.
            t1 = time.monotonic()
            try:
                await page.wait_for_selector(
                    "script#__NEXT_DATA__", state="attached", timeout=5_000
                )
                next_data_found = True
            except PlaywrightTimeoutError:
                next_data_found = False
            t_next = time.monotonic() - t1

            html = await page.content()
            block = detect_block(status=None, html=html, url=page.url)
            log.info(
                "zillow.detail.fetched",
                t_goto_ms=int(t_goto * 1000),
                t_next_data_ms=int(t_next * 1000),
                next_data=next_data_found,
                blocked=block.blocked,
                bytes=len(html),
            )
            if not block.blocked:
                await human_pause(self.settings, scale=0.5)
                return html, True
            log.warning("zillow.detail.blocked", reason=block.reason, attempt=attempt)
            print(
                f"\n  ⚠ challenge on detail page ({block.reason}). "
                "Solve in browser, then Enter to retry. 's' to skip listing."
            )
            cmd = await asyncio.to_thread(input, "  > ")
            if cmd.strip().lower() == "s":
                return html, False
        return "", False

    # Selectors that uniquely identify a late-injected challenge overlay.
    # The page may be otherwise loaded; the popup mounts on top after some
    # delay — page-level detect_block (run during goto) can't see it.
    _LATE_CHALLENGE_SELECTORS = (
        "#px-captcha",
        "#px-captcha-container",
        '[id*="px-captcha"]',
        '[class*="px-captcha"]',
        "[data-pxcaptcha]",
        "#challenge-form",
        "#challenge-running",
        'div[class*="captcha" i]',
    )
    _LATE_TITLE_PATTERNS = (
        "just a moment",
        "access denied",
        "captcha",
        "robot or human",
        "before we continue",
        "attention required",
    )
    _LATE_BODY_PATTERNS = (
        "before we continue",
        "press & hold to confirm",
        "press and hold",
        "verify you are human",
        "are you a robot",
    )

    async def _detect_late_challenge(self, page: Any) -> str | None:
        """Look for a challenge mounted *after* page load. Cheap-to-call.

        Returns a human-readable reason, or None if the page looks clean.
        Uses targeted selectors + title + a 5KB body-text slice rather than
        ``page.content()`` so it's fast even on large detail pages.
        """
        try:
            for sel in self._LATE_CHALLENGE_SELECTORS:
                try:
                    el = await page.query_selector(sel)
                except Exception:  # noqa: BLE001
                    continue
                if el:
                    return f"selector:{sel}"
            try:
                title = (await page.title()) or ""
            except Exception:  # noqa: BLE001
                title = ""
            tl = title.lower()
            for pat in self._LATE_TITLE_PATTERNS:
                if pat in tl:
                    return f"title:{pat}"
            # Push the substring search into the page so we scan the full
            # body without serializing it back to Python. Returns the first
            # matching pattern or null.
            patterns_js = json.dumps(list(self._LATE_BODY_PATTERNS))
            try:
                hit = await page.evaluate(
                    f"""
                    (() => {{
                        const pats = {patterns_js};
                        const text = (document.body && document.body.innerText) || '';
                        const lower = text.toLowerCase();
                        for (const p of pats) {{
                            if (lower.indexOf(p) !== -1) return p;
                        }}
                        return null;
                    }})()
                    """
                )
            except Exception:  # noqa: BLE001
                hit = None
            if hit:
                return f"body:{hit}"
        except Exception as e:  # noqa: BLE001
            log.debug("zillow.detail.late_check_failed", err=str(e))
        return None

    async def _prompt_late_solve(self, reason: str) -> None:
        """Block until the operator clears a popup challenge."""
        print(
            f"\n  ⚠ late challenge between listings ({reason}). "
            "Solve in browser, then press Enter to continue."
        )
        await asyncio.to_thread(input, "  > ")

    async def _save_page(self, listing_id_: str, html: str, url: str) -> None:
        if self._run_dir is None:
            return
        prefix = listing_id_[:16]
        # 1.5MB writes off the event loop — keeps fetch loop snappy.
        run_dir = self._run_dir

        def _write() -> None:
            try:
                (run_dir / f"{prefix}.html").write_text(html, encoding="utf-8")
                (run_dir / f"{prefix}.url.txt").write_text(url, encoding="utf-8")
            except OSError as e:
                log.warning("zillow.detail.save_failed", err=str(e), id=prefix)

        await asyncio.to_thread(_write)

    def _photo_dir(self, listing_id_: str) -> Path:
        """Stable per-listing photo dir, shared across runs.

        Lives outside the per-run detail dir so re-runs find earlier downloads
        and skip them.
        """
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
    ) -> int:
        """Download up to ``max_n`` photo URLs to a stable per-listing dir.

        Uses the browser context's request session so cookies/UA match the
        page that fetched the metadata. Returns count saved. Failures on
        individual photos are logged but never raised.
        """
        if max_n <= 0 or not urls:
            return 0
        prefix = listing_id_[:16]
        out_dir = self._photo_dir(listing_id_)
        out_dir.mkdir(parents=True, exist_ok=True)
        saved = 0
        request = ctx.request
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
            try:
                resp = await request.get(url, timeout=10_000)
                if not resp.ok:
                    log.warning(
                        "zillow.photo.bad_status",
                        id=prefix,
                        i=i,
                        status=resp.status,
                    )
                    continue
                body = await resp.body()
            except Exception as e:  # noqa: BLE001
                log.warning("zillow.photo.fetch_failed", id=prefix, i=i, err=str(e))
                continue
            try:
                await asyncio.to_thread(out_path.write_bytes, body)
                saved += 1
            except OSError as e:
                log.warning("zillow.photo.write_failed", id=prefix, i=i, err=str(e))
        return saved

    async def iter_enrich(
        self,
        listings: list[Listing],
        limit: int | None = None,
        save_photos: bool = True,
        photos_max: int = 10,
    ):
        """Yield ``(enriched_listing, raw_reviews)`` per listing.

        Sequential by design — concurrent detail fetches multiply bot-detection
        risk. Caller drives checkpointing and persistence semantics.
        """
        self._start_run_dir()
        target = listings if limit is None else listings[:limit]
        cache = _disk_html_index(self.settings.raw_dir)
        log.info("zillow.detail.cache_index", entries=len(cache))
        async with browser_context(self.settings, NAME) as ctx:
            # Block fonts + audio/video — keep images & stylesheets so the
            # headed browser renders the page normally for the operator.
            blocked_types = {"media", "font"}

            async def _block_assets(route, request):  # noqa: ANN001
                if request.resource_type in blocked_types:
                    await route.abort()
                else:
                    await route.continue_()

            await ctx.route("**/*", _block_assets)

            page = await ctx.new_page()
            page.set_default_timeout(10_000)
            page.set_default_navigation_timeout(12_000)
            try:
                live_seen = False
                for i, listing in enumerate(target, 1):
                    cache_path = cache.get(listing.listing_id[:16])
                    from_cache = cache_path is not None

                    if not from_cache and live_seen:
                        # Inter-listing floor: never poll Zillow faster than
                        # ~7s apart. Jittered up to 10s so the cadence isn't
                        # robotic. Skipped on the first live fetch and on any
                        # listing served entirely from disk cache.
                        delay = random.uniform(7.0, 10.0)
                        log.debug("zillow.detail.pause", seconds=round(delay, 2))
                        await asyncio.sleep(delay)

                    log.info(
                        "zillow.detail.fetch",
                        i=i,
                        of=len(target),
                        url=listing.url[:120],
                        cached=from_cache,
                    )

                    if from_cache:
                        try:
                            html = await asyncio.to_thread(
                                cache_path.read_text, encoding="utf-8"
                            )
                        except OSError as e:
                            log.warning(
                                "zillow.detail.cache_read_failed",
                                err=str(e),
                                path=str(cache_path),
                            )
                            from_cache = False
                            html = ""

                    t_save_ms = 0
                    if not from_cache:
                        live_seen = True
                        html, ok = await self._fetch(page, listing.url)
                        if not ok:
                            yield (
                                listing.model_copy(update={"status": "stale"}),
                                [],
                            )
                            continue
                        t_save = time.monotonic()
                        await self._save_page(
                            listing.listing_id, html, page.url
                        )
                        t_save_ms = int((time.monotonic() - t_save) * 1000)

                    t_parse = time.monotonic()
                    enriched, reviews, photo_urls = parse_detail(html, listing)
                    t_parse_ms = int((time.monotonic() - t_parse) * 1000)

                    saved_photos = 0
                    t_photos_ms = 0
                    if save_photos and photo_urls:
                        # Skip the download if the photos dir already has files
                        # from a prior run — keeps re-runs cheap.
                        existing = self._existing_photo_count(listing.listing_id)
                        if existing < min(photos_max, len(photo_urls)):
                            t_photos = time.monotonic()
                            saved_photos = await self._save_photos(
                                ctx, listing.listing_id, photo_urls, photos_max
                            )
                            t_photos_ms = int((time.monotonic() - t_photos) * 1000)
                        else:
                            saved_photos = existing

                    log.info(
                        "zillow.detail.done",
                        id=listing.listing_id[:12],
                        from_cache=from_cache,
                        units=len(enriched.units),
                        t_save_ms=t_save_ms,
                        t_parse_ms=t_parse_ms,
                        t_photos_ms=t_photos_ms,
                        photos=saved_photos,
                        reviews=len(reviews),
                    )

                    # Late-popup gate: PerimeterX / similar overlays often
                    # mount seconds after page load — too late for the
                    # in-fetch detect_block. Catch them before the next
                    # navigation. Skip on cache-served iterations (no live
                    # page state to inspect).
                    if not from_cache:
                        chal = await self._detect_late_challenge(page)
                        if chal:
                            log.warning(
                                "zillow.detail.late_challenge",
                                reason=chal,
                                after=listing.listing_id[:12],
                            )
                            await self._prompt_late_solve(chal)

                    yield enriched, reviews
            finally:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass
