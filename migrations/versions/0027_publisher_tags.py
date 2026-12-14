"""Move effective publisher values to ordinary collection tags."""

from alembic import op
from sqlalchemy import text

from src.flowinone.catalog.browse import CATALOG_BROWSE_CACHE_COMPONENT
from src.flowinone.catalog.classification import _refresh_tag_indexes
from src.flowinone.catalog.query import _normalize_tag
from src.flowinone.resource_library.models import new_id, utc_now_text

revision = '0027_publisher_tags'
down_revision = '0026_album_publisher'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    values = conn.execute(text("""
        SELECT DISTINCT field.catalog_item_id, value.value AS name
        FROM catalog_field_values field, json_each(field.values_json) value
        WHERE field.field_key='publisher' AND value.type='text'
          AND (field.source='user' OR NOT EXISTS (
              SELECT 1 FROM catalog_field_values manual
              WHERE manual.catalog_item_id=field.catalog_item_id
                AND manual.field_key='publisher' AND manual.source='user'))
    """)).all()
    now = utc_now_text()
    affected = set()
    for item_id, value in values:
        name = value.strip()[:160].rstrip()
        normalized = _normalize_tag(name)
        if not normalized:
            continue
        conn.execute(text('INSERT OR IGNORE INTO catalog_tags VALUES (:id,:name,:normalized,:now)'),
                     dict(id=new_id(), name=name, normalized=normalized, now=now))
        conn.execute(text("""INSERT OR IGNORE INTO catalog_item_tags
            SELECT :item,id,'user',NULL,:now FROM catalog_tags WHERE normalized_name=:normalized"""),
                     dict(item=item_id, normalized=normalized, now=now))
        affected.add(item_id)
    if affected:
        # This revision runs before the indexed FTS rowid mapping exists.
        documents = {
            row['catalog_item_id']: row
            for row in conn.execute(text("SELECT rowid, * FROM catalog_fts ORDER BY rowid")).mappings()
        }
        for item_id in affected:
            _refresh_tag_indexes(conn, item_id, find_document=documents.get)
    op.execute("DELETE FROM catalog_fields WHERE key='publisher'")
    conn.execute(text("""
        INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
        VALUES(:component,:now,json_object('revision',:revision))
        ON CONFLICT(component) DO UPDATE SET
            heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json
    """), dict(component=CATALOG_BROWSE_CACHE_COMPONENT, now=now, revision=new_id()))


def downgrade():
    op.execute("INSERT OR IGNORE INTO catalog_fields VALUES ('publisher','發布商','multi','[]')")
