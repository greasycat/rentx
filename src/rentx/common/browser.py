from __future__ import annotations

import asyncio
import random
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from playwright.async_api import BrowserContext, async_playwright

from .config import Settings


@asynccontextmanager
async def browser_context(
    settings: Settings, source: str
) -> AsyncIterator[BrowserContext]:
    profile_dir = settings.anti_bot.storage_state_dir / source
    profile_dir.mkdir(parents=True, exist_ok=True)
    proxy = (
        {"server": settings.anti_bot.proxy_url} if settings.anti_bot.proxy_url else None
    )
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=not settings.anti_bot.headed,
            user_agent=settings.search.user_agent,
            viewport={
                "width": settings.search.viewport_width,
                "height": settings.search.viewport_height,
            },
            proxy=proxy,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            yield ctx
        finally:
            await ctx.close()


async def human_pause(settings: Settings, scale: float = 1.0) -> None:
    lo = settings.anti_bot.min_action_ms
    hi = settings.anti_bot.max_action_ms
    ms = random.uniform(lo, hi) * scale
    await asyncio.sleep(ms / 1000.0)


async def page_idle(settings: Settings) -> None:
    lo = settings.anti_bot.page_idle_min_ms
    hi = settings.anti_bot.page_idle_max_ms
    await asyncio.sleep(random.uniform(lo, hi) / 1000.0)


def storage_state_path(settings: Settings, source: str) -> Path:
    return settings.anti_bot.storage_state_dir / f"{source}_state.json"
