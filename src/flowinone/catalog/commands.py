"""Catalog maintenance commands, separate from HTTP handlers."""

from __future__ import annotations

from pathlib import Path

import click
from flask import Flask

from .album_face_scan import DEFAULT_SAMPLES
from .artifacts import CatalogArtifactService
from .discovery import DiscoveryService
from .http import _database
from .query import CATALOG_SOURCES
from .similarity import CatalogSimilarityService
from .sync import CatalogSyncService


def register_catalog_commands(app: Flask) -> None:
    @app.cli.command('catalog-refresh-visual-index')
    @click.option('--source', type=click.Choice(['local', 'eagle']), required=True)
    @click.option('--force', is_flag=True)
    def refresh_visual_index(source, force):
        """Encode new or changed images with local CLIP weights."""
        from .visual_index import encoder, refresh
        try:
            stats = refresh(_database(), source, encoder(),
                            lambda n, total, counts: click.echo(f'{n}/{total} {counts}', err=True), force)
        except (ImportError, ValueError, RuntimeError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(stats)

    @app.cli.command('catalog-register-people')
    @click.option('--mode', required=True, type=click.Choice(['general','nsfw','music']))
    def register_people(mode):
        from .person_registry import refresh
        from .user_state import user_state_transaction
        with user_state_transaction(_database()) as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            count = refresh(conn,mode)
        click.echo(f'registered={count}')

    @app.cli.command('catalog-replay-albums')
    @click.option('--mode',required=True,type=click.Choice(['general','nsfw','music']))
    @click.option('--seed',type=int,default=101)
    @click.option('--runs',type=click.IntRange(1,25),default=5)
    def replay_albums(mode,seed,runs):
        """Read-only comparison of full and staged album grouping."""
        import json
        from .album_replay import report
        click.echo(json.dumps(report(_database(),mode,seed,runs)))

    @app.cli.command('catalog-tune-albums')
    @click.option('--mode', required=True, type=click.Choice(['general','nsfw','music']))
    @click.option('--apply', is_flag=True)
    @click.option('--rollback', is_flag=True)
    def tune_albums(mode,apply,rollback):
        """Preview album groups. Both write options create a dated backup first."""
        import json
        from .album_rollout import execute
        try:
            click.echo(json.dumps(execute(_database(),mode,apply,rollback)))
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    @app.cli.command('catalog-face-coverage')
    @click.option('--mode', required=True, type=click.Choice(['general','nsfw','music']))
    def face_coverage(mode):
        """Compare saved Eagle matches with current shared face groups, read only."""
        from .face_coverage import coverage
        import json
        try:
            click.echo(json.dumps(coverage(_database(), mode)))
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    @app.cli.command('catalog-refresh-face-index')
    @click.option('--mode', required=True, type=click.Choice(['general', 'nsfw', 'music']))
    @click.option('--model-dir', type=click.Path(path_type=Path, file_okay=False, exists=True), required=True)
    @click.option('--workers', type=click.IntRange(1, 6), default=3)
    @click.option('--photos', type=click.IntRange(2, 256), default=4, show_default=True)
    @click.option('--frames', type=click.IntRange(1, 64), default=3, show_default=True)
    @click.option('--force', is_flag=True, help='Rescan unchanged works.')
    @click.option('--retry-missing-videos', is_flag=True, help='Only resample indexed videos with no detected faces.')
    def refresh_face_index(mode, model_dir, workers, photos, frames, force, retry_missing_videos):
        """Index visible Eagle photos and video frames for person review."""
        import json
        import shutil
        from filelock import FileLock, Timeout
        from .face_index import refresh

        db = _database()
        def progress(done, total, errors):
            click.echo(f'{done}/{total}，讀取失敗 {errors}', err=True)

        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise click.ClickException('請先安裝 FFmpeg。')
        try:
            with FileLock(str(db.path) + '.faces.lock', timeout=0):
                stats = refresh(db, mode, model_dir, workers, ffmpeg, progress,
                                photos=photos, frames=frames, force=force, retry_missing_videos=retry_missing_videos)
                from .face_jobs import enabled
                from .album_worker import update
                with db.engine.connect() as conn:
                    library = enabled(conn).get(mode)
                if library and not stats['errors']:
                    stats['albums'] = update(db,mode,library)
        except Timeout as exc:
            raise click.ClickException('已有另一個人臉索引作業。') from exc
        except (ImportError, ValueError, RuntimeError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(stats))
        if stats['errors']:
            raise click.ClickException('部分作品未能讀取，重跑可接續。')

    @app.cli.command('catalog-refresh-person-portraits')
    @click.option('--mode', required=True, type=click.Choice(['general', 'nsfw', 'music']))
    @click.option('--model-dir', type=click.Path(path_type=Path, file_okay=False, exists=True), required=True)
    @click.option('--workers', type=click.IntRange(1, 6), default=3)
    @click.option('--force', is_flag=True, help='Rescan unchanged works.')
    @click.option('--retry-missing', is_flag=True, help='Sample more frames in solo videos without a portrait.')
    @click.option('--vectors-only', is_flag=True, help='Index existing face covers without reading original media.')
    def refresh_person_portraits(mode, model_dir, workers, force, retry_missing, vectors_only):
        """Pick clear faces in indexed Eagle photos and video frames without grouping."""
        import json
        import shutil
        from .person_portraits import refresh
        from .portrait_references import refresh as refresh_vectors

        def progress(done, total, errors):
            click.echo(f'{done}/{total}，讀取失敗 {errors}', err=True)

        ffmpeg = shutil.which('ffmpeg')
        if vectors_only and (force or retry_missing):
            raise click.UsageError('--vectors-only 無法與 --force 或 --retry-missing 合用。')
        if not ffmpeg and not vectors_only:
            raise click.ClickException('請先安裝 FFmpeg。')
        try:
            db = _database()
            stats = {} if vectors_only else refresh(db, mode, model_dir, workers, ffmpeg, progress,
                                                    force=force, retry_missing=retry_missing)
            stats['cover_vectors'] = refresh_vectors(db, mode, model_dir, workers)
        except (ImportError, ValueError, RuntimeError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(stats))

    @app.cli.command('catalog-refresh-album-face-groups')
    @click.option('--model-dir', type=click.Path(path_type=Path, file_okay=False, exists=True), required=True)
    @click.option('--samples', type=click.IntRange(min=3), default=DEFAULT_SAMPLES, show_default=True,
                  help='Maximum evenly spaced originals per album.')
    @click.option('--all-photos', is_flag=True, help='Use every indexed original instead of sampling.')
    @click.option('--workers', type=click.IntRange(1, 8), default=4, show_default=True)
    def catalog_refresh_album_face_groups(model_dir, samples, all_photos, workers):
        """Find same-person album candidates offline and update only Flowinone."""
        import json

        from .album_face_groups import refresh_album_face_groups

        try:
            from filelock import Timeout

            def progress(done, total):
                click.echo(f'{done}/{total} 本相簿已掃描', err=True)

            result = refresh_album_face_groups(_database(), model_dir, 0 if all_photos else samples,
                                               workers, progress)
        except ImportError as exc:
            raise click.ClickException('請先在 py3.11 安裝 face-groups 選用套件。') from exc
        except Timeout as exc:
            raise click.ClickException('已有相簿人臉掃描正在執行。') from exc
        except (OSError, RuntimeError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(result, ensure_ascii=False))

    @app.cli.command('catalog-refresh-video-face-groups')
    @click.option('--eagle-id', 'eagle_ids', multiple=True, help='Eagle video item ID, repeatable.')
    @click.option('--selection', type=click.Path(path_type=Path, exists=True, dir_okay=False),
                  help='Local JSON report with Eagle item IDs and exact sampling windows.')
    @click.option('--model-dir', type=click.Path(path_type=Path, file_okay=False, exists=True), required=True)
    @click.option('--workers', type=click.IntRange(1,8), default=4, show_default=True)
    def catalog_refresh_video_face_groups(eagle_ids, selection, model_dir, workers):
        """Compare selected Eagle originals offline and save only Flowinone results."""
        import json
        from shutil import which

        try:
            from filelock import Timeout
            from .video_face_groups import refresh_video_face_groups
            from .video_face_scan import selection_from_report
            if bool(eagle_ids) == bool(selection):
                raise click.UsageError('請指定 --eagle-id 或 --selection 其中一種。')
            ffmpeg = which('ffmpeg')
            if not ffmpeg:
                raise click.ClickException('找不到本機 FFmpeg。')
            choices = selection_from_report(selection) if selection else dict.fromkeys(eagle_ids, ())
            result = refresh_video_face_groups(_database(), choices, model_dir, ffmpeg, workers,
                                               lambda done,total: click.echo(f'{done}/{total} 部已掃描', err=True))
        except ImportError as exc:
            raise click.ClickException('請先在 py3.11 安裝 face-groups 選用套件。') from exc
        except Timeout as exc:
            raise click.ClickException('已有影片人臉掃描正在執行。') from exc
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(result,ensure_ascii=False))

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
