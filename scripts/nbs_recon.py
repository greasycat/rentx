"""One-off recon for neighborhoodscout.com crime page.

Loads the Tucson crime page in Playwright, dumps:
  - main page HTML
  - every iframe's src URL
  - every iframe's HTML content (where readable)
  - any XHR/fetch responses with JSON content type

Run:
    uv run python scripts/nbs_recon.py
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from rentx.common.browser import browser_context
from rentx.common.config import load_settings
from rentx.common.logging_setup import configure as configure_logging, log

URL = "https://www.neighborhoodscout.com/az/tucson/crime"
OUT_DIR = Path("data/raw/neighborhoodscout/recon")


def _safe_name(url: str) -> str:
    p = urlsplit(url)
    base = (p.netloc + p.path).strip("/").replace("/", "__")
    base = re.sub(r"[^A-Za-z0-9._\-]", "_", base) or "frame"
    return base[:200]


async def main() -> int:
    configure_logging("INFO")
    settings = load_settings()
    settings.anti_bot.headed = False  # headless OK for recon
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = OUT_DIR / ts
    run_dir.mkdir(parents=True, exist_ok=True)

    captured_xhr: list[dict] = []

    async with browser_context(settings, "neighborhoodscout") as ctx:
        page = await ctx.new_page()
        page.set_default_timeout(20_000)
        page.set_default_navigation_timeout(30_000)

        async def on_response(resp):  # noqa: ANN001
            ct = (resp.headers.get("content-type") or "").lower()
            if "json" not in ct:
                return
            if not resp.ok:
                return
            try:
                body = await resp.text()
            except Exception:  # noqa: BLE001
                return
            # Save large/interesting JSONs to their own files (full body).
            url = resp.url
            if any(seg in url for seg in ("bundled_features", "neighbors.json", "/crime")):
                fname = "xhr_" + _safe_name(url) + ".json"
                try:
                    (run_dir / fname).write_text(body, encoding="utf-8")
                except Exception:  # noqa: BLE001
                    pass
            captured_xhr.append({"url": url, "ct": ct, "len": len(body), "body": body[:5000]})

        page.on("response", on_response)
        log.info("nbs.goto", url=URL)
        try:
            await page.goto(URL, wait_until="domcontentloaded", timeout=30_000)
        except Exception as e:  # noqa: BLE001
            log.warning("nbs.goto_err", err=str(e))
        try:
            await page.wait_for_load_state("networkidle", timeout=8_000)
        except Exception:  # noqa: BLE001
            pass

        await asyncio.sleep(2)  # let lazy iframes mount

        # Save the main page
        try:
            (run_dir / "page.html").write_text(await page.content(), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            log.warning("nbs.page_save_failed", err=str(e))

        # Enumerate iframes
        frames = page.frames
        log.info("nbs.frames_found", n=len(frames))
        meta: list[dict] = []
        for i, f in enumerate(frames):
            entry = {"i": i, "url": f.url, "name": f.name}
            try:
                html = await f.content()
                fname = f"frame_{i:02d}_{_safe_name(f.url)}.html"
                (run_dir / fname).write_text(html, encoding="utf-8")
                entry["bytes"] = len(html)
                entry["html_path"] = fname
            except Exception as e:  # noqa: BLE001
                entry["err"] = str(e)
            meta.append(entry)

        (run_dir / "frames.json").write_text(
            json.dumps(meta, indent=2), encoding="utf-8"
        )
        (run_dir / "xhr.json").write_text(
            json.dumps(captured_xhr, indent=2), encoding="utf-8"
        )

        log.info("nbs.summary", frames=len(meta), xhr=len(captured_xhr), out=str(run_dir))
        # Print a digest to stdout for the operator.
        print(f"\nRun dir: {run_dir}")
        print(f"Frames: {len(meta)}  XHR JSON responses: {len(captured_xhr)}")
        for f in meta:
            url = f.get("url", "")[:140]
            print(f"  frame {f['i']:>2}  bytes={f.get('bytes', '-')}  {url}")
        print()
        for x in captured_xhr[:10]:
            print(f"  xhr {x['url'][:140]}  bytes={x['len']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
