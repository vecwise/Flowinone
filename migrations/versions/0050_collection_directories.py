"""Directory presentation, explicit membership and disposable face framing."""
from alembic import op

revision = '0050_collection_directories'
down_revision = '0049_bookmark_domains'
branch_labels = None
depends_on = None


def upgrade():
    # Existing custom fields and their mappings stay intact, including on downgrade.
    op.execute("INSERT OR IGNORE INTO catalog_fields VALUES ('studio','Studio','multi','[]')")
    op.execute("""CREATE TABLE manual_collections(
        id TEXT PRIMARY KEY NOT NULL, mode TEXT NOT NULL, label TEXT NOT NULL,
        description TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(mode,label))""")
    op.execute("""CREATE TABLE manual_collection_items(
        collection_id TEXT NOT NULL REFERENCES manual_collections(id) ON DELETE CASCADE,
        item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, PRIMARY KEY(collection_id,item_id))""")
    op.execute("""CREATE INDEX idx_manual_order ON manual_collection_items(collection_id,position)""")
    op.execute("""CREATE TABLE directory_preferences(
        target TEXT PRIMARY KEY NOT NULL, favorite INTEGER NOT NULL DEFAULT 0,
        cover_id TEXT REFERENCES catalog_items(id) ON DELETE SET NULL,
        x REAL DEFAULT 50, y REAL DEFAULT 50, zoom REAL DEFAULT 1)""")
    op.execute("""CREATE TABLE album_face_crops(
        album_id TEXT PRIMARY KEY NOT NULL REFERENCES catalog_album_face_profiles(album_id) ON DELETE CASCADE,
        photo_key TEXT NOT NULL, quality REAL NOT NULL, x REAL NOT NULL, y REAL NOT NULL, zoom REAL NOT NULL)""")


def downgrade():
    conn = op.get_bind()
    if conn.exec_driver_sql('SELECT 1 FROM manual_collections UNION ALL SELECT 1 FROM directory_preferences LIMIT 1').first():
        raise RuntimeError('Export and remove collection choices before downgrading.')
    for table in ('album_face_crops', 'directory_preferences', 'manual_collection_items', 'manual_collections'):
        op.execute('DROP TABLE ' + table)
