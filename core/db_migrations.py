"""SQLite schema version tracking and idempotent migration engine."""

from datetime import datetime, timezone
import os
import sqlite3
from typing import Any, Optional, Set

from core.db_models import SCHEMA_VERSION, initialize_normalized_schema

LEGACY_APP_COLUMNS = {
    "is_applied",
    "applied_at",
    "apply_channel",
    "apply_status",
    "apply_payload",
    "pending_questions",
}


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Return the current SQLite PRAGMA user_version."""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    """Persist the schema version via PRAGMA user_version."""
    conn.execute(f"PRAGMA user_version = {int(version)}")


def create_db_backup(db_path: str, backup_path: Optional[str] = None) -> str:
    """Create a consistent SQLite backup using the online backup API."""
    target = backup_path or f"{db_path}.bak"
    target_dir = os.path.dirname(os.path.abspath(target))
    if target_dir:
        os.makedirs(target_dir, exist_ok=True)
    src = sqlite3.connect(db_path, timeout=15)
    dst = sqlite3.connect(target, timeout=15)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def _table_columns(conn: sqlite3.Connection, table_name: str) -> Set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row[1] for row in rows}


def _count_rows(conn: sqlite3.Connection, table_name: str) -> int:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    if not exists:
        return 0
    return int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])


def _migrate_legacy_applications(conn: sqlite3.Connection) -> int:
    """Extract legacy application fields from jobs into applications."""
    job_cols = _table_columns(conn, "jobs")
    if not (job_cols & LEGACY_APP_COLUMNS):
        return 0

    def col_expr(name: str, default: str) -> str:
        return name if name in job_cols else default

    rows = conn.execute(
        f"""
        SELECT
            job_id,
            {col_expr('is_applied', '0')},
            {col_expr('apply_channel', 'NULL')},
            {col_expr('apply_status', "'unapplied'")},
            {col_expr('applied_at', 'NULL')},
            {col_expr('apply_payload', "'{}'")},
            {col_expr('pending_questions', "'[]'")},
            {col_expr('timestamp', 'NULL')}
        FROM jobs
        WHERE
            ({col_expr('is_applied', '0')} = 1)
            OR ({col_expr('applied_at', 'NULL')} IS NOT NULL)
            OR ({col_expr('apply_status', "'unapplied'")} IS NOT NULL AND {col_expr('apply_status', "'unapplied'")} != 'unapplied')
            OR ({col_expr('apply_payload', "'{}'")} IS NOT NULL AND {col_expr('apply_payload', "'{}'")} NOT IN ('', '{{}}'))
            OR ({col_expr('pending_questions', "'[]'")} IS NOT NULL AND {col_expr('pending_questions', "'[]'")} NOT IN ('', '[]'))
        """
    ).fetchall()

    now_iso = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for job_id, is_applied, channel, status, applied_at, payload, pending_q, ts in rows:
        existing = conn.execute(
            "SELECT 1 FROM applications WHERE job_id = ? LIMIT 1",
            (job_id,),
        ).fetchone()
        if existing:
            continue
        effective_status = status or ("applied" if is_applied else "unapplied")
        if is_applied and effective_status == "unapplied":
            effective_status = "applied"
        conn.execute(
            """
            INSERT INTO applications (
                job_id, channel, status, applied_at,
                payload_snapshot, pending_questions, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                channel,
                effective_status,
                applied_at,
                payload or "{}",
                pending_q or "[]",
                applied_at or ts or now_iso,
            ),
        )
        inserted += 1
    return inserted


def _validate_integrity(conn: sqlite3.Connection, expected_jobs_count: int) -> None:
    """Verify foreign key integrity and zero job row loss."""
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"Foreign key integrity check failed: {fk_errors}")
    current_jobs_count = _count_rows(conn, "jobs")
    if current_jobs_count < expected_jobs_count:
        raise RuntimeError(
            f"Job count regressed during migration: {current_jobs_count} < {expected_jobs_count}"
        )


def migrate_database(db_path: str, backup: bool = True) -> dict[str, Any]:
    """Migrate a SQLite database to SCHEMA_VERSION idempotently and atomically."""
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    existed = os.path.exists(db_path)

    conn = sqlite3.connect(db_path, timeout=15, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        previous_version = get_schema_version(conn)
        if previous_version >= SCHEMA_VERSION:
            return {
                "skipped": True,
                "previous_version": previous_version,
                "current_version": previous_version,
                "backup_path": None,
                "jobs_count": _count_rows(conn, "jobs"),
                "applications_migrated": 0,
            }

        backup_path = create_db_backup(db_path) if (existed and backup) else None
        pre_jobs_count = _count_rows(conn, "jobs")

        conn.execute("BEGIN")
        try:
            initialize_normalized_schema(conn)
            migrated = _migrate_legacy_applications(conn)
            _validate_integrity(conn, pre_jobs_count)
            set_schema_version(conn, SCHEMA_VERSION)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        return {
            "skipped": False,
            "previous_version": previous_version,
            "current_version": SCHEMA_VERSION,
            "backup_path": backup_path,
            "jobs_count": _count_rows(conn, "jobs"),
            "applications_migrated": migrated,
        }
    finally:
        conn.close()
