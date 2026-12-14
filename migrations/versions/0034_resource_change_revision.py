"""Track Resource projection changes without scanning resources on each poll."""

from alembic import op


revision = "0034_resource_change_revision"
down_revision = "0033_catalog_recency_paging"
branch_labels = None
depends_on = None

_TRACKED_TABLES = ("resources", "resource_tags", "resource_contents")
_LEGACY_SIGNATURE = "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM resources"


def _begin():
    conn = op.get_bind()
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    return conn


def _saved_signature(conn):
    return conn.exec_driver_sql("""
        SELECT CASE WHEN json_valid(metadata_json)
                    THEN json_extract(metadata_json, '$.sources.resources.signature') END
        FROM runtime_state WHERE component = 'catalog_source_watcher'
    """).scalar_one_or_none()


def _replace_signature(conn, signature):
    conn.exec_driver_sql("""
        UPDATE runtime_state
        SET metadata_json = json_set(metadata_json, '$.sources.resources.signature', ?)
        WHERE component = 'catalog_source_watcher'
    """, (signature,))


def upgrade():
    conn = _begin()
    op.execute("""
        CREATE TABLE resource_change_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            generation TEXT NOT NULL,
            revision INTEGER NOT NULL
        )
    """)
    # Keep durable job keys distinct if the database is downgraded and upgraded again.
    generation = conn.exec_driver_sql("SELECT lower(hex(randomblob(16)))").scalar_one()
    conn.exec_driver_sql(
        "INSERT INTO resource_change_state (id, generation, revision) VALUES (1, ?, 0)",
        (generation,),
    )

    for table in _TRACKED_TABLES:
        columns = [
            row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")
            if table != "resources" or row[1] not in {"updated_at", "last_checked_at"}
        ]
        # A timestamp-only refresh or an UPDATE with equal values is not a change.
        # IS NOT also detects changes to or from NULL.
        changed = " OR ".join(f'OLD."{column}" IS NOT NEW."{column}"' for column in columns)
        for event in ("insert", "update", "delete"):
            condition = f"WHEN {changed}" if event == "update" else ""
            op.execute(f"""
                CREATE TRIGGER resource_change_{table}_{event}
                AFTER {event} ON {table} {condition}
                BEGIN
                    UPDATE resource_change_state SET revision = revision + 1 WHERE id = 1;
                END
            """)

    # Translate a matching legacy fingerprint once. Leave a stale observation
    # intact so the next poll still queues changes made before the upgrade.
    saved = _saved_signature(conn)
    if isinstance(saved, str) and saved.partition(":")[0].isdigit():
        count, updated_at = conn.exec_driver_sql(_LEGACY_SIGNATURE).one()
        if saved == f"{count}:{updated_at}":
            _replace_signature(conn, f"resources-revision:{generation}:0")


def downgrade():
    conn = _begin()
    generation, current = conn.exec_driver_sql(
        "SELECT generation, revision FROM resource_change_state WHERE id=1"
    ).one()
    if _saved_signature(conn) == f"resources-revision:{generation}:{current}":
        count, updated_at = conn.exec_driver_sql(_LEGACY_SIGNATURE).one()
        _replace_signature(conn, f"{count}:{updated_at}")
    for table in _TRACKED_TABLES:
        for event in ("insert", "update", "delete"):
            op.execute(f"DROP TRIGGER resource_change_{table}_{event}")
    op.drop_table("resource_change_state")
