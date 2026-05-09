"""Akamai cooldown helper.

apartments.com gates with Akamai Bot Manager. Unlike Zillow's PerimeterX,
there is **no challenge UI to solve** — we just get an "Access Denied" page.
The block typically resets after a cooldown (~5-15 min) when the IP /
fingerprint heuristic stops being suspicious. This helper waits out that
cooldown before falling back to a user prompt.
"""
from __future__ import annotations

import asyncio
from typing import Any

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from rentx.common.block_detect import detect_block
from rentx.common.logging_setup import log


async def wait_for_unblock(
    page: Any,
    url: str,
    *,
    log_tag: str,
    sleep_seconds: int = 600,
    attempts: int = 2,
    goto_timeout_ms: int = 20_000,
) -> tuple[str, bool]:
    """Sleep, then re-fetch ``url`` to check whether the block has lifted.

    Repeats ``attempts`` times. On success returns ``(html, True)``; on
    failure returns the last seen html + ``False`` so the caller can prompt
    the user. Total wait ≈ ``attempts * sleep_seconds`` (default 20 min).

    ``log_tag`` is prepended to log keys so search vs detail callers stay
    distinguishable in the structured-log output.
    """
    last_html = ""
    for attempt in range(1, attempts + 1):
        log.warning(
            f"{log_tag}.wait_for_unblock",
            attempt=attempt,
            of=attempts,
            sleep_seconds=sleep_seconds,
        )
        total_min = (sleep_seconds * attempt) // 60
        print(
            f"\n  ⏸  apartments.com access denied. Sleeping "
            f"{sleep_seconds // 60} min for Akamai cooldown "
            f"(attempt {attempt}/{attempts}, total wait so far ~{total_min} min)..."
        )
        await asyncio.sleep(sleep_seconds)
        log.info(f"{log_tag}.wait_retry", attempt=attempt, url=url[:160])
        try:
            resp = await page.goto(
                url, wait_until="domcontentloaded", timeout=goto_timeout_ms
            )
        except PlaywrightTimeoutError as e:
            log.warning(f"{log_tag}.wait_retry_goto_timeout", err=str(e))
            continue
        try:
            await page.wait_for_load_state("networkidle", timeout=2_000)
        except PlaywrightTimeoutError:
            pass
        last_html = await page.content()
        status = resp.status if resp else None
        block = detect_block(status=status, html=last_html, url=page.url)
        if not block.blocked:
            log.info(
                f"{log_tag}.unblocked", attempt=attempt, total_wait_min=total_min
            )
            print(f"  ✓ unblocked after ~{total_min} min wait.")
            return last_html, True
        log.warning(
            f"{log_tag}.still_blocked",
            attempt=attempt,
            reason=block.reason,
            status=status,
        )
    return last_html, False
