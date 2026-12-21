"""Offline local CLIP indexing and scoped nearest-image queries."""
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy import text

from src.file_handler.item_db import fetch_item_paths
from .album_face_scan import _original
from .similarity import _dhash64, _full_sha256, _input_signature, _MAX_IMAGE_PIXELS
from .video_face_candidates import SOURCE_REVISION

MODEL = 'openai/ViT-B-32'
WEIGHTS = Path.home() / '.cache' / 'clip' / 'ViT-B-32.pt'
ORIGINS = """ FROM catalog_items i JOIN catalog_origins o ON i.id=o.catalog_item_id
    LEFT JOIN catalog_sync_state s ON s.source_kind=o.source_kind
"""
ELIGIBLE = """ WHERE i.is_deleted=0 AND o.stale=0 AND i.item_type='image'
    AND o.source_kind=:source"""
LIBRARY = "CASE WHEN o.source_kind='eagle' THEN s.source_signature ELSE '' END"
REVISION = f'CAST({SOURCE_REVISION} AS TEXT)'
INPUT = ORIGINS + ELIGIBLE
LIVE = ORIGINS + ' JOIN visual_index v ON v.item_id=i.id AND v.source=o.source_kind' + ELIGIBLE + f"""
    AND v.source_key=o.source_key AND v.model=:model AND v.library=({LIBRARY})
    AND v.revision={REVISION}"""


def encoder():
    import clip
    import torch

    if not WEIGHTS.is_file():
        raise ValueError('缺少 ViT-B-32.pt，請先依 README 安裝 CLIP 權重。')
    from src.allinone_core.vision.buffalo import verify_digest
    verify_digest(WEIGHTS, '40d365715913c9da98579312b702a82c18be219cc2a73407c4526f58eba950af')
    model, preprocess = clip.load(str(WEIGHTS), device='cpu', jit=False)

    @torch.inference_mode()
    def encode(images):
        batch = torch.stack([preprocess(image) for image in images])
        features = model.encode_image(batch).float()
        return torch.nn.functional.normalize(features, dim=1).numpy().astype('<f4')
    return encode


def refresh(db, source, encode, progress, force=False, item_id=None):
    import numpy as np

    params = dict(source=source, model=MODEL)
    restrict = ' AND i.id=:item' if item_id else ''
    params['item'] = item_id
    with db.engine.connect() as conn:
        if source == 'eagle':
            from .video_face_scan import indexed_root
            _, root = indexed_root(db, conn)
        rows = conn.execute(text(f"""SELECT i.id,o.source_key,({LIBRARY}) library,
            {REVISION} revision,json_extract(o.metadata_json,'$.ext') ext""" + INPUT + restrict +
            ' ORDER BY i.id'), params).all()
        known = dict(conn.execute(text('SELECT i.id,v.signature' + LIVE + restrict), params).tuples().all())
    stats = dict(indexed=0, skipped=0, failed=0)
    for start in range(0, len(rows), 16):
        batch = rows[start:start+16]
        local = fetch_item_paths(row.source_key for row in batch) if source == 'local' else {}
        pending, images = [], []
        for row in batch:
            try:
                if source == 'local':
                    path = Path(local[row.source_key]['absolute_path'])
                else:
                    path = _original(root, row.source_key, row.ext or '')
                signature = _input_signature(path)
                if not force and signature == known.get(row.id):
                    stats['skipped'] += 1
                    continue
                with Image.open(path) as image:
                    if image.width * image.height > _MAX_IMAGE_PIXELS:
                        raise ValueError('圖片過大')
                    image.thumbnail((768, 768))
                    rgb = ImageOps.exif_transpose(image).convert('RGB')
                hashes = _dhash64(path), _full_sha256(path)
                if signature != _input_signature(path):
                    raise ValueError('讀取時圖片已變更')
            except (KeyError, OSError, TypeError, ValueError, Image.DecompressionBombError):
                stats['failed'] += 1
                continue
            images.append(rgb)
            pending.append((row, signature, hashes))
        if pending:
            vectors = encode(images)
            if vectors.shape != (len(images), 512) or not np.isfinite(vectors).all():
                raise ValueError('CLIP 向量格式錯誤')
            with db.write_transaction() as conn:
                for (row, signature, hashes), vector in zip(pending, vectors):
                    conn.exec_driver_sql('INSERT OR REPLACE INTO visual_index VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (row.id, source, row.source_key, row.library, row.revision, signature,
                         MODEL, vector.astype('<f4').tobytes(), *hashes))
                    stats['indexed'] += 1
        progress(start + len(batch), len(rows), stats)
    return stats


def nearest(conn, sources, visible, seed, duplicates):
    if not duplicates:
        import numpy as np

    params = [dict(model=MODEL, source=s) for s in sources]
    columns = 'SELECT i.id,v.dhash,v.digest' if duplicates else 'SELECT i.id,v.embedding'
    target = next((row for p in params if (row := conn.execute(
        text(columns + LIVE + ' AND i.id=:seed'), dict(p, seed=seed)).first())), None)
    if not target:
        return None
    scores = {}
    for p in params:
        for batch in conn.execute(text(columns + LIVE), p).partitions(1024):
            rows = [r for r in batch if r.id in visible and r.id != seed]
            if not rows:
                continue
            if duplicates:
                for row in rows:
                    distance = (int(target.dhash, 16) ^ int(row.dhash, 16)).bit_count()
                    if distance <= 8:
                        score = 1 if row.digest == target.digest else -distance
                        scores[row.id] = max(scores.get(row.id, -9), score)
            else:
                matrix = np.stack([np.frombuffer(r.embedding, '<f4') for r in rows])
                for row, score in zip(rows, matrix @ np.frombuffer(target.embedding, '<f4')):
                    scores[row.id] = max(scores.get(row.id, -2), float(score))
    return {key: scores[key] for key in sorted(scores, key=lambda k: (-scores[k], k))[:48]}
