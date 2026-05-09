from __future__ import annotations

import asyncio
from pathlib import Path

import typer

from rentx.common.config import load_settings
from rentx.common.logging_setup import configure as configure_logging
from rentx.rank.crime import TUCSON_CITY_ID, fetch_features, feature_summary
from rentx.rank.profiles import PROFILES
from rentx.rank.rank import (
    FilterConfig,
    attach_crime,
    format_markdown,
    load_listings,
    parse_weights_csv,
    rank as rank_listings,
    score_multi,
    write_csv,
    write_multi_parquet,
)
from rentx.report.viz import build_viz
from rentx.review.orchestrator import run_review
from rentx.search.orchestrator import (
    build_sources,
    run_search,
    run_search_interactive,
)
from rentx.search.query import BBox, SearchQuery

app = typer.Typer(no_args_is_help=True, add_completion=False)
search_app = typer.Typer(no_args_is_help=True, add_completion=False, help="Stage 1: search")
app.add_typer(search_app, name="search")
review_app = typer.Typer(no_args_is_help=False, add_completion=False, help="Stage 2: review")
app.add_typer(review_app, name="review")
report_app = typer.Typer(
    no_args_is_help=True, add_completion=False, help="Stage 3: report / viz"
)
app.add_typer(report_app, name="report")


@app.callback()
def _root(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    configure_logging(level="DEBUG" if verbose else "INFO")


@search_app.callback(invoke_without_command=True)
def search(
    region: str = typer.Option(..., help="Zillow region slug, e.g. tucson-az"),
    region_id: int | None = typer.Option(None, help="Zillow region ID"),
    search_term: str | None = typer.Option(None, help="usersSearchTerm e.g. 'Tucson AZ'"),
    price_min: int | None = typer.Option(None),
    price_max: int | None = typer.Option(None),
    beds_min: int | None = typer.Option(None),
    air_conditioning: bool = typer.Option(False, "--ac"),
    pets: bool = typer.Option(False),
    bbox: str | None = typer.Option(None, help="west,south,east,north"),
    sources: str = typer.Option("zillow", help="Comma-separated source list"),
    out: Path = typer.Option(
        Path("data/processed/listings_raw.parquet"),
        help="Output Parquet path",
    ),
    config: Path | None = typer.Option(None, help="YAML config file"),
    limit: int | None = typer.Option(None),
    headed: bool = typer.Option(False, help="Run browser headed"),
    interactive: bool = typer.Option(
        False,
        "--interactive",
        "-i",
        help="User-guided tiling: pan map, Enter to record each tile, q to start scraping.",
    ),
    tile_file: Path | None = typer.Option(
        None,
        "--tile-file",
        help="JSON file: load tiles from it if present, otherwise save defined tiles to it.",
    ),
) -> None:
    settings = load_settings(config)
    if headed:
        settings.anti_bot.headed = True

    bbox_obj: BBox | None = None
    if bbox:
        w, s, e, n = (float(x) for x in bbox.split(","))
        bbox_obj = BBox(west=w, south=s, east=e, north=n)

    query = SearchQuery(
        region_slug=region,
        region_id=region_id,
        users_search_term=search_term,
        bbox=bbox_obj,
        price_min=price_min,
        price_max=price_max,
        beds_min=beds_min,
        require_air_conditioning=air_conditioning,
        pets_allowed=pets,
    )
    if interactive:
        # Use the first source listed for interactive dispatch. Most users
        # pass a single source for tile-driven crawls.
        source_list = [s.strip() for s in sources.split(",") if s.strip()]
        primary = source_list[0] if source_list else "zillow"
        rows = asyncio.run(
            run_search_interactive(
                settings,
                query,
                out,
                tile_file=tile_file,
                limit=limit,
                source=primary,
            )
        )
    else:
        src_list = build_sources(
            settings, [s.strip() for s in sources.split(",") if s.strip()]
        )
        rows = asyncio.run(run_search(settings, query, src_list, out, limit=limit))
    typer.echo(f"wrote {rows} listings to {out}")


@review_app.callback(invoke_without_command=True)
def review(
    in_path: Path = typer.Option(
        Path("data/processed/listings_raw.parquet"),
        "--in",
        help="Input listings Parquet from stage 1",
    ),
    out: Path = typer.Option(
        Path("data/processed/listings_enriched.parquet"),
        "--out",
        help="Output enriched listings Parquet",
    ),
    reviews_out: Path = typer.Option(
        Path("data/processed/reviews.parquet"),
        "--reviews-out",
        help="Output reviews Parquet",
    ),
    limit: int | None = typer.Option(None, help="Max listings to enrich"),
    sentiment_model: str = typer.Option(
        "vader", "--sentiment", help="vader (MVP). distilbert reserved."
    ),
    only: str | None = typer.Option(
        None,
        "--only",
        help="Comma-separated listing_ids to re-process",
    ),
    headed: bool = typer.Option(True, help="Run browser headed"),
    photos: bool = typer.Option(True, help="Download listing photos to disk"),
    photos_max: int = typer.Option(
        10, "--photos-max", help="Max photos saved per listing"
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-enrich listings even if already in --out (default: skip)",
    ),
    checkpoint_every: int = typer.Option(
        10,
        "--checkpoint-every",
        help="Flush enriched parquet every N listings",
    ),
    gmaps: bool = typer.Option(
        False,
        "--gmaps",
        help="Also pull aggregate rating + reviews from Google Places (uses GOOGLE_PLACE_API; cached)",
    ),
    config: Path | None = typer.Option(None, help="YAML config file"),
) -> None:
    settings = load_settings(config)
    settings.anti_bot.headed = headed
    listing_ids = (
        [s.strip() for s in only.split(",") if s.strip()] if only else None
    )
    listings_total, reviews_total = asyncio.run(
        run_review(
            settings,
            in_path=in_path,
            out_listings=out,
            out_reviews=reviews_out,
            limit=limit,
            sentiment_model=sentiment_model,
            listing_ids=listing_ids,
            save_photos=photos,
            photos_max=photos_max,
            force=force,
            checkpoint_every=checkpoint_every,
            gmaps=gmaps,
        )
    )
    typer.echo(
        f"enriched {listings_total} listings -> {out}; {reviews_total} reviews -> {reviews_out}"
    )


@report_app.command("serve")
def report_serve(
    listings: Path = typer.Option(
        Path("data/processed/listings_enriched.parquet"),
        "--listings",
        help="Enriched listings Parquet",
    ),
    photos_dir: Path = typer.Option(
        Path("data/raw/zillow/photos"),
        "--photos-dir",
        help="Per-listing photo directory",
    ),
    multi: Path = typer.Option(
        Path("data/processed/ranked_multi.parquet"),
        "--multi",
        help="Multi-profile scores parquet (optional)",
    ),
    bookmarks: Path = typer.Option(
        Path("data/processed/bookmarks.json"),
        "--bookmarks",
        help="Server-side bookmarks file",
    ),
    static_html: Path = typer.Option(
        Path("data/viz/listings.html"),
        "--static-html",
        help="Pre-built viz HTML to serve at /",
    ),
    agent_reviews: Path = typer.Option(
        Path("data/processed/agent_reviews.json"),
        "--agent-reviews",
        help="Agent-style review JSON served at /api/agent_reviews",
    ),
    emails_sent: Path = typer.Option(
        Path("data/processed/emails_sent.json"),
        "--emails-sent",
        help="Server-side store of which emails have been marked sent",
    ),
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8765, "--port"),
    open_browser: bool = typer.Option(True, "--open/--no-open"),
) -> None:
    """Run the Flask app: serves the viz at / + JSON API at /api/*.

    Bookmarks persist to ``--bookmarks`` (JSON file) so they survive across
    browsers and viz regenerations.
    """
    import threading
    import webbrowser

    from rentx.report.server import create_app

    app = create_app(
        listings_path=listings,
        photos_dir=photos_dir,
        multi_path=multi if multi.exists() else None,
        bookmarks_path=bookmarks,
        static_html_path=static_html,
        agent_reviews_path=agent_reviews,
        emails_sent_path=emails_sent,
    )
    url = f"http://{host}:{port}/"
    typer.echo(f"flask serving {url}")
    typer.echo(f"  listings: {listings}")
    typer.echo(f"  bookmarks: {bookmarks}")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    app.run(host=host, port=port, debug=False, use_reloader=False)


@report_app.command("viz")
def report_viz(
    in_path: Path = typer.Option(
        Path("data/processed/listings_enriched.parquet"),
        "--in",
        help="Enriched listings Parquet (falls back to listings_raw if absent)",
    ),
    out: Path = typer.Option(
        Path("data/viz/listings.html"),
        "--out",
        help="Output HTML path",
    ),
    photos_dir: Path = typer.Option(
        Path("data/raw/zillow/photos"),
        "--photos-dir",
        help="Per-listing photo directory used for popup thumbnails",
    ),
    multi: Path = typer.Option(
        Path("data/processed/ranked_multi.parquet"),
        "--multi",
        help="Optional per-profile scores parquet (from `rentx rank --multi`)",
    ),
) -> None:
    src = in_path
    if not src.exists():
        fallback = Path("data/processed/listings_raw.parquet")
        if fallback.exists():
            typer.echo(f"{in_path} missing, falling back to {fallback}")
            src = fallback
        else:
            raise typer.BadParameter(f"no parquet at {in_path} or {fallback}")
    n = build_viz(src, out, photos_dir, multi_path=multi if multi.exists() else None)
    typer.echo(f"wrote {n} markers to {out}")


@app.command("rank")
def rank_cmd(
    in_path: Path = typer.Option(
        Path("data/processed/listings_enriched.parquet"),
        "--in",
        help="Enriched listings Parquet",
    ),
    out: Path = typer.Option(
        Path("data/processed/ranked.csv"),
        "--out",
        help="Where to write the ranked CSV",
    ),
    top: int = typer.Option(25, "--top", help="Print top N as markdown"),
    bed_min: int | None = typer.Option(None, "--bed-min"),
    bed_max: int | None = typer.Option(None, "--bed-max"),
    price_max: int | None = typer.Option(None, "--price-max"),
    strict_pets: bool = typer.Option(
        False,
        "--strict-pets",
        help="Drop listings with no parsed pet info (default: include unknown)",
    ),
    weights: str | None = typer.Option(
        None,
        "--weights",
        help="Override scoring weights, e.g. 'rating=0.4,price=0.2'",
    ),
    crime: bool = typer.Option(
        True,
        "--crime/--no-crime",
        help="Fetch + use NeighborhoodScout crime data (cached)",
    ),
    crime_force_refresh: bool = typer.Option(
        False, "--crime-refresh", help="Re-fetch crime data even if cached"
    ),
    multi: bool = typer.Option(
        False,
        "--multi",
        help="Score every profile (balanced/quality/budget/safety) and "
        "write data/processed/ranked_multi.parquet for the viz",
    ),
    multi_out: Path = typer.Option(
        Path("data/processed/ranked_multi.parquet"),
        "--multi-out",
        help="Path for the multi-profile parquet (used by the viz)",
    ),
    config: Path | None = typer.Option(None, help="YAML config file"),
) -> None:
    settings = load_settings(config)
    df = load_listings(in_path)
    if crime:
        try:
            features = asyncio.run(
                fetch_features(
                    settings, TUCSON_CITY_ID, force=crime_force_refresh
                )
            )
            typer.echo(f"crime: {feature_summary(features)}")
            df = attach_crime(df, features)
        except Exception as e:  # noqa: BLE001
            typer.echo(f"warning: crime fetch failed: {e}")
    fc = FilterConfig(
        require_cats=True,
        include_unknown_pets=not strict_pets,
        bed_min=bed_min,
        bed_max=bed_max,
        price_max=price_max,
    )
    ranked = rank_listings(df, weights=parse_weights_csv(weights), filt=fc)
    n = write_csv(ranked, out)
    typer.echo(f"\nwrote {n} ranked listings to {out}\n")
    typer.echo(format_markdown(ranked, top_n=top))

    if multi:
        multi_df = score_multi(df, PROFILES, filt=fc)
        m = write_multi_parquet(multi_df, multi_out, PROFILES)
        typer.echo(
            f"\nwrote multi-profile scores ({len(PROFILES)} profiles, "
            f"{m} listings) to {multi_out}"
        )


if __name__ == "__main__":
    app()
