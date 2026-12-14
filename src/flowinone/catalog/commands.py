"""Catalog maintenance commands, separate from HTTP handlers."""

from __future__ import annotations

from pathlib import Path

import click
from flask import Flask

from .artifacts import CatalogArtifactService
from .discovery import DiscoveryService
from .http import _database
from .query import CATALOG_SOURCES
from .similarity import CatalogSimilarityService
from .sync import CatalogSyncService


def register_catalog_commands(app: Flask) -> None:
    @app.cli.command('catalog-refresh-topic-collections')
    def catalog_refresh_topic_collections():
        """Build the evidence-based Collections from locally indexed metadata."""
        from .topic_collections import TopicCollectionService

        service = TopicCollectionService(_database())
        service.refresh()
        for entry in service.list():
            count = sum(row['matched'] and not row['excluded'] for row in service.records(entry.key))
            click.echo(f'{entry.label}  {count}')

    @app.cli.command('catalog-compare-recommendations')
    @click.option('--samples', default=40, type=click.IntRange(1, 200), show_default=True)
    @click.option('--seed', default=41, type=int, show_default=True)
    @click.option('--review-sheet', type=click.Path(path_type=Path, dir_okay=False))
    @click.option('--judgments', type=click.Path(path_type=Path, exists=True, dir_okay=False))
    def catalog_compare_recommendations(samples, seed, review_sheet, judgments):
        """Compare each ranker's first four cards; optionally export a blind review sheet."""
        import json
        from .recommendation_evaluation import compare_top_four

        try:
            with app.test_request_context():
                report = compare_top_four(_database(), samples=samples, seed=seed,
                                          review_sheet=review_sheet, judgments=judgments)
        except (KeyError, OSError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(report, ensure_ascii=False, indent=2))

    @app.cli.command('catalog-album-credit-scan')
    def catalog_album_credit_scan():
        """Scan Eagle folder notes into the album credit review queue."""
        from .album_credit_review import AlbumCreditReviewService
        from .eagle_library import EagleLibraryError
        from src.file_handler.models import ExternalServiceError

        try:
            stats = AlbumCreditReviewService(_database()).scan()
        except (EagleLibraryError, ExternalServiceError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo({key: value for key, value in stats.items() if key != 'library_signature'})

    @app.cli.command('catalog-media-review-import')
    @click.argument('path', type=click.Path(path_type=Path, exists=True, dir_okay=False))
    def catalog_media_review_import(path):
        """Load a local confirmation checklist; preserve previously saved decisions."""
        import json
        from .media_review import MediaReviewService
        try:
            result = MediaReviewService(_database()).import_items(json.loads(path.read_text(encoding='utf-8')))
        except (ValueError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(result)

    @app.cli.command('catalog-metrics-import')
    def catalog_metrics_import():
        """Import website counts from saved annotations, without network requests."""
        from .web_metrics import WebMetricsService
        click.echo(WebMetricsService(_database()).import_saved())

    @app.cli.command('catalog-classification-reparse')
    def catalog_classification_reparse():
        """Reparse saved Eagle descriptions and tags, preserving user overrides."""
        from .classification import ClassificationService
        click.echo({'reparsed': ClassificationService(_database()).reparse()})

    @app.cli.command("catalog-sync")
    @click.option("--source", "sources", multiple=True, type=click.Choice((*CATALOG_SOURCES, "all")), default=("all",))
    @click.option(
        "--full-rescan",
        is_flag=True,
        help="Discard any Eagle checkpoint and rebuild every Eagle projection.",
    )
    @click.option("--refresh-local-index", is_flag=True, help="Scan Local files before updating the Catalog.")
    def catalog_sync(sources: tuple[str, ...], full_rescan: bool, refresh_local_index: bool) -> None:
        selected = CATALOG_SOURCES if "all" in sources else sources
        click.echo(
            CatalogSyncService(_database()).refresh_sources(
                selected, full_rescan=full_rescan, refresh_local_index=refresh_local_index
            )
        )

    @app.cli.command('catalog-video-durations')
    @click.option('--source', 'sources', multiple=True, type=click.Choice(('local', 'eagle')), default=('local', 'eagle'))
    def catalog_video_durations(sources):
        """Fill missing lengths for indexed Local and Eagle videos using ffprobe."""
        from shutil import which
        from .video_durations import backfill_video_durations

        if not which('ffprobe'):
            raise click.ClickException('請先安裝 ffprobe。')
        click.echo(backfill_video_durations(_database(), sources=sources))

    @app.cli.command("catalog-relations-rebuild")
    def catalog_relations_rebuild() -> None:
        click.echo(DiscoveryService(_database()).rebuild_item_relations())

    @app.cli.command("catalog-ocr")
    @click.argument("item_id")
    @click.argument("path", type=click.Path(path_type=Path, exists=True, dir_okay=False))
    def catalog_ocr(item_id: str, path: Path) -> None:
        click.echo(CatalogArtifactService(_database()).run_ocr(item_id, path))

    @app.cli.command("catalog-similarity-rebuild")
    @click.option("--force", is_flag=True, help="重新計算所有本機圖片，而不只變更過的檔案。")
    @click.option("--limit", default=20_000, type=click.IntRange(1, 50_000), show_default=True)
    def catalog_similarity_rebuild(force: bool, limit: int) -> None:
        click.echo(
            CatalogSimilarityService(_database()).analyze_local_images(
                limit=limit, force=force
            )
        )
