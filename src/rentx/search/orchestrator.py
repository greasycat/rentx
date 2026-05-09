from __future__ import annotations

import json
from contextlib import aclosing
from pathlib import Path
from typing import Any

from rentx.common.config import Settings
from rentx.common.logging_setup import log
from rentx.common.models import Listing
from rentx.search.dedupe import dedupe
from rentx.search.query import SearchQuery
from rentx.search.sources.base import SearchSource
from rentx.search.sources.zillow import ZillowSource
from rentx.search.store import upsert_parquet


def build_sources(settings: Settings, names: list[str]) -> list[SearchSource]:
    out: list[SearchSource] = []
    for n in names:
        if n == "zillow":
            out.append(ZillowSource(settings))
        elif n == "gmaps":
            from rentx.search.sources.gmaps import GMapsSource

            out.append(GMapsSource(settings))
        elif n == "apartmentscom":
            from rentx.search.sources.apartmentscom import ApartmentscomSource

            out.append(ApartmentscomSource(settings))
        else:
            raise ValueError(f"unknown source: {n}")
    return out


async def run_search(
    settings: Settings,
    query: SearchQuery,
    sources: list[SearchSource],
    out_path: Path,
    limit: int | None = None,
) -> int:
    settings.ensure_dirs()
    collected: list[Listing] = []
    for src in sources:
        log.info("source.start", name=src.name)
        async with aclosing(src.search(query)) as gen:
            async for listing in gen:
                collected.append(listing)
                if limit is not None and len(collected) >= limit:
                    break
        log.info("source.done", name=src.name, count=len(collected))
        if limit is not None and len(collected) >= limit:
            break
    return _persist(collected, out_path)


async def run_search_interactive(
    settings: Settings,
    base_query: SearchQuery,
    out_path: Path,
    tile_file: Path | None = None,
    limit: int | None = None,
    source: str = "zillow",
) -> int:
    """User-guided tiling. Phase 1 defines tiles, phase 2 scrapes them.

    If `tile_file` exists, phase 1 is skipped and tiles are loaded from it.
    If `tile_file` is set but doesn't exist, defined tiles are saved on completion.

    ``source`` selects which backend's interactive flow to run. Each source
    serializes its own tile-state shape (Zillow: searchQueryState dict;
    apartments.com: ``{"url": "..."}``) — keep one tile file per source.
    """
    settings.ensure_dirs()
    settings.anti_bot.headed = True

    preset: list[dict[str, Any]] | None = None
    if tile_file and tile_file.exists():
        loaded = json.loads(tile_file.read_text())
        if not isinstance(loaded, list):
            raise ValueError(f"{tile_file} must contain a JSON list of states")
        preset = loaded
        log.info("tiles.loaded", path=str(tile_file), count=len(preset))

    def _on_tiles_defined(t: list[dict[str, Any]]) -> None:
        # Persist immediately so Phase-2 crashes don't lose user input.
        if not tile_file or not t:
            return
        if tile_file.exists():
            return
        tile_file.parent.mkdir(parents=True, exist_ok=True)
        tile_file.write_text(json.dumps(t, indent=2))
        log.info("tiles.saved", path=str(tile_file), count=len(t))
        print(f"  saved {len(t)} tiles to {tile_file}")

    if source == "zillow":
        src = ZillowSource(settings)
        gen = src.search_interactive(
            base_query, preset_tiles=preset, on_tiles_defined=_on_tiles_defined
        )
    elif source == "apartmentscom":
        from rentx.search.sources.apartmentscom import ApartmentscomSource

        src = ApartmentscomSource(settings)
        gen = src.search_interactive(
            base_query, preset_tiles=preset, on_tiles_defined=_on_tiles_defined
        )
    else:
        raise ValueError(f"interactive mode not supported for source: {source}")

    collected: list[Listing] = []
    async with aclosing(gen) as g:
        async for listing in g:
            collected.append(listing)
            if limit is not None and len(collected) >= limit:
                break

    return _persist(collected, out_path)


def _persist(collected: list[Listing], out_path: Path) -> int:
    deduped = dedupe(collected)
    log.info("dedupe", before=len(collected), after=len(deduped))
    rows = upsert_parquet(deduped, out_path)
    log.info("write_parquet", path=str(out_path), rows=rows)
    return rows
