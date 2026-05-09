"""One-shot recon: headed Playwright session that saves every .js response
served by apartments.com so we can beautify + grep for the bbox encoder.

Usage:
    uv run python scripts/apt_capture_bundles.py [URL]

Default URL is the Tucson search page. The first run may show a PerimeterX
"press & hold" challenge — solve it in the browser, then press Enter in
this terminal.
"""
from __future__ import annotations

import asyncio
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from rentx.common.browser import browser_context
from rentx.common.config import load_settings
from rentx.common.logging_setup import configure as configure_logging, log


URL_DEFAULT = "https://www.apartments.com/tucson-az/"
OUT_DIR = Path("data/raw/apartmentscom/bundles")


def _safe_name(url: str) -> str:
    p = urlsplit(url)
    # Build a path that mirrors the URL but is filesystem-safe.
    base = (p.netloc + p.path).strip("/").replace("/", "__")
    base = re.sub(r"[^A-Za-z0-9._\-]", "_", base)
    return base[:200] or "index.js"


async def main(url: str) -> int:
    configure_logging("INFO")
    settings = load_settings()
    settings.anti_bot.headed = True
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = OUT_DIR / ts
    run_dir.mkdir(parents=True, exist_ok=True)

    saved: dict[str, int] = {}

    async with browser_context(settings, "apartmentscom") as ctx:
        page = await ctx.new_page()
        page.set_default_timeout(20_000)
        page.set_default_navigation_timeout(30_000)

        async def on_response(resp):  # noqa: ANN001
            ct = (resp.headers.get("content-type") or "").lower()
            url_ = resp.url
            if not (url_.endswith(".js") or "javascript" in ct):
                return
            if not resp.ok:
                return
            if url_ in saved:
                return
            try:
                body = await resp.body()
            except Exception as e:  # noqa: BLE001
                log.warning("apt.js_read_failed", url=url_[:100], err=str(e))
                return
            name = _safe_name(url_)
            path = run_dir / name
            try:
                path.write_bytes(body)
                saved[url_] = len(body)
                log.info(
                    "apt.js_saved", path=str(path.relative_to(OUT_DIR)),
                    bytes=len(body),
                )
            except OSError as e:
                log.warning("apt.js_write_failed", err=str(e))

        page.on("response", on_response)

        log.info("apt.goto", url=url)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        except Exception as e:  # noqa: BLE001
            log.warning("apt.goto_err", err=str(e))

        # Save the rendered HTML for context.
        try:
            (run_dir / "page.html").write_text(
                await page.content(), encoding="utf-8"
            )
        except Exception as e:  # noqa: BLE001
            log.warning("apt.html_save_failed", err=str(e))

        print(
            "\nSolve any challenge in the browser, then pan/zoom the map "
            "a couple times to trigger the bbox encoder. When done, press "
            "Enter here to finish capture."
        )
        await asyncio.to_thread(input, "  > ")

        # Save current rendered HTML again after interaction.
        try:
            (run_dir / "page_post.html").write_text(
                await page.content(), encoding="utf-8"
            )
        except Exception as e:  # noqa: BLE001
            log.warning("apt.html_post_save_failed", err=str(e))

        # Save the final URL — its query string usually contains the encoded bbox.
        (run_dir / "final_url.txt").write_text(page.url, encoding="utf-8")
        log.info("apt.final_url", url=page.url[:200])

    log.info("apt.summary", run_dir=str(run_dir), files=len(saved))
    return 0 if saved else 1


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else URL_DEFAULT
    sys.exit(asyncio.run(main(url)))
