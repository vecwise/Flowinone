"""Extensible classification, provenance, and direct album membership."""
from alembic import op

revision = "0016_catalog_classification"
down_revision = "0015_bookmark_archives"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_fields (
        key TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL
        CHECK(kind IN ('multi','text','select')), options_json TEXT NOT NULL DEFAULT '[]')""")
    op.execute("""CREATE TABLE catalog_field_mappings (
        domain TEXT NOT NULL, source_label TEXT NOT NULL,
        field_key TEXT NOT NULL REFERENCES catalog_fields(key) ON DELETE CASCADE,
        PRIMARY KEY(domain,source_label))""")
    op.execute("""CREATE TABLE catalog_field_values (
        catalog_item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        field_key TEXT NOT NULL REFERENCES catalog_fields(key) ON DELETE CASCADE,
        source TEXT NOT NULL, values_json TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(catalog_item_id,field_key,source))""")
    op.execute("CREATE INDEX idx_catalog_field_values_lookup ON catalog_field_values(field_key,catalog_item_id)")
    op.execute("""CREATE TABLE catalog_metadata_inputs (
        catalog_item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        source TEXT NOT NULL, original_url TEXT NOT NULL, raw_description TEXT NOT NULL,
        parser_version TEXT NOT NULL, unrecognized_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY(catalog_item_id,source))""")
    op.execute("""CREATE TABLE catalog_album_members (
        album_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        PRIMARY KEY(album_id,member_id), CHECK(album_id!=member_id))""")
    op.execute("CREATE INDEX idx_catalog_album_members_member ON catalog_album_members(member_id,album_id)")
    op.execute("""WITH album_folders AS MATERIALIZED (
        SELECT a.id,json_extract(ao.metadata_json,'$.folder_id') folder_id
        FROM catalog_origins ao JOIN catalog_items a ON a.id=ao.catalog_item_id
        WHERE ao.source_kind='eagle' AND ao.stale=0 AND a.item_type='album' AND a.is_deleted=0
        AND json_valid(ao.metadata_json)),
        asset_folders AS MATERIALIZED (
        SELECT i.id,f.value folder_id FROM catalog_origins mo JOIN catalog_items i ON i.id=mo.catalog_item_id,
        json_each(CASE WHEN json_valid(mo.metadata_json) THEN json_extract(mo.metadata_json,'$.folders') ELSE '[]' END) f
        WHERE mo.source_kind='eagle' AND mo.stale=0 AND i.item_type IN ('image','video') AND i.is_deleted=0)
        INSERT OR IGNORE INTO catalog_album_members SELECT a.id,m.id FROM album_folders a JOIN asset_folders m ON m.folder_id=a.folder_id""")
    op.execute("""INSERT INTO catalog_fields VALUES
        ('people','人物','multi','[]'),
        ('country','作品國家／地區','multi','[]'),
        ('censorship','有無碼','select','["有碼","無碼","未知"]'),
        ('topics','題材','multi','[]')""")
    for key, labels in {
        'people': ['人物', '演員', '演员', '出演者', 'actors', 'actress', 'performers',
                   'models', 'celebrities', 'metadata.models', 'metadata.actors', 'metadata.celebrities',
                   'metadata.tagdetails.performer', 'metadata.tagdetails.actor'],
        'country': ['作品國家', '作品国家', '國家', '国家', 'country', 'country of origin', 'metadata.country'],
        'censorship': ['有無碼', '有无码', 'censorship', 'censored', '修正',
                      'iscensored', 'metadata.censorship', 'metadata.censored', 'metadata.iscensored'],
        'topics': ['題材', '题材', 'genres', 'genre', 'categories', 'tags', 'tagdetails',
                   'metadata.categories', 'metadata.tags', 'metadata.tagdetails', 'metadata.tagdetails.tag'],
    }.items():
        from sqlalchemy import text
        op.get_bind().execute(text("INSERT INTO catalog_field_mappings VALUES('*',:label,:key)"),
                              [{"label": label, "key": key} for label in labels])


def downgrade():
    for table in ('catalog_album_members', 'catalog_metadata_inputs', 'catalog_field_values',
                  'catalog_field_mappings', 'catalog_fields'):
        op.execute(f"DROP TABLE {table}")
