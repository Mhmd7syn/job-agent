"""Unit tests for normalized SQLite schema and migration engine."""

import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.db_migrations import get_schema_version, migrate_database
from core.db_models import (
    SCHEMA_VERSION,
    ApplicationRecord,
    JobRecord,
    RoleRecord,
    UserProfileRecord,
    initialize_normalized_schema,
)


class TestDatabaseMigration(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "jobs_state.db")

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _create_legacy_db(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY, title TEXT, company TEXT, location TEXT,
                job_url TEXT, job_type TEXT, date_posted TEXT, site TEXT,
                relevance_score REAL, description TEXT, status TEXT DEFAULT 'pending',
                timestamp TEXT, is_applied INTEGER DEFAULT 0, apply_type TEXT DEFAULT 'manual',
                apply_payload TEXT DEFAULT '{}', applied_at TEXT, apply_channel TEXT,
                apply_status TEXT DEFAULT 'unapplied', pending_questions TEXT DEFAULT '[]',
                apply_url TEXT, is_easy_apply INTEGER DEFAULT 0, workplace_setup TEXT DEFAULT 'On-site'
            )"""
        )
        conn.executemany(
            """INSERT INTO jobs (
                job_id, title, company, status, timestamp, is_applied,
                apply_channel, apply_status, applied_at, apply_payload, pending_questions
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                ("job-1", "Backend Engineer", "Acme", "liked", "2026-12-01T10:00:00",
                 1, "email", "applied", "2026-12-02T12:00:00", '{"email": "hr@acme.example"}', "[]"),
                ("job-2", "ML Engineer", "Beta", "pending", "2026-12-01T11:00:00",
                 0, None, "unapplied", None, "{}", '[{"q": "Years of Python?"}]'),
                ("job-3", "Data Analyst", "Gamma", "pending", "2026-12-01T12:00:00",
                 0, None, "unapplied", None, "{}", "[]"),
            ],
        )
        conn.commit()
        conn.close()

    def test_fresh_schema_init_creates_tables_indices_and_version(self):
        result = migrate_database(self.db_path)
        self.assertFalse(result["skipped"])
        self.assertEqual(result["previous_version"], 0)
        self.assertEqual(result["current_version"], SCHEMA_VERSION)
        self.assertIsNone(result["backup_path"])

        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertTrue({"jobs", "applications", "user_profile", "roles"}.issubset(tables))
            indices = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
            }
            self.assertTrue({"idx_jobs_url", "idx_apps_job_id", "idx_roles_enabled"}.issubset(indices))
        finally:
            conn.close()

    def test_foreign_key_constraint_and_cascade_delete(self):
        conn = sqlite3.connect(":memory:")
        try:
            initialize_normalized_schema(conn)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO applications (job_id, status, created_at) VALUES (?, ?, ?)",
                    ("missing-job", "applied", "2026-12-01T00:00:00"),
                )
            conn.execute("INSERT INTO jobs (job_id, title) VALUES (?, ?)", ("j1", "Engineer"))
            conn.execute(
                "INSERT INTO applications (job_id, channel, status, created_at) VALUES (?, ?, ?, ?)",
                ("j1", "ats", "applied", "2026-12-01T00:00:00"),
            )
            conn.execute("DELETE FROM jobs WHERE job_id = ?", ("j1",))
            count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            conn.close()

    def test_legacy_flat_jobs_migration_with_backup(self):
        self._create_legacy_db()
        result = migrate_database(self.db_path, backup=True)
        self.assertFalse(result["skipped"])
        self.assertEqual(result["jobs_count"], 3)
        self.assertEqual(result["applications_migrated"], 2)
        self.assertTrue(result["backup_path"] and os.path.exists(result["backup_path"]))

        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            apps = conn.execute(
                "SELECT job_id, channel, status FROM applications ORDER BY job_id"
            ).fetchall()
            self.assertEqual(apps, [("job-1", "email", "applied"), ("job-2", None, "unapplied")])
        finally:
            conn.close()

    def test_migration_is_idempotent(self):
        self._create_legacy_db()
        first = migrate_database(self.db_path, backup=True)
        second = migrate_database(self.db_path, backup=True)
        self.assertEqual(first["applications_migrated"], 2)
        self.assertTrue(second["skipped"])
        self.assertIsNone(second["backup_path"])

        conn = sqlite3.connect(self.db_path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
            self.assertEqual(count, 2)
        finally:
            conn.close()

    def test_migration_rolls_back_on_validation_failure(self):
        self._create_legacy_db()
        with patch("core.db_migrations._validate_integrity", side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                migrate_database(self.db_path, backup=True)

        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(get_schema_version(conn), 0)
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertNotIn("applications", tables)
        finally:
            conn.close()

    def test_dataclass_records_defaults(self):
        job = JobRecord(job_id="j1", title="AI Engineer")
        app = ApplicationRecord(job_id="j1", created_at="2026-12-01T00:00:00")
        profile = UserProfileRecord(updated_at="2026-12-01T00:00:00")
        role = RoleRecord(name="AI Engineer", updated_at="2026-12-01T00:00:00")
        self.assertEqual(job.status, "pending")
        self.assertEqual(app.status, "unapplied")
        self.assertEqual(profile.profile_id, 1)
        self.assertEqual(role.enabled, 1)


if __name__ == "__main__":
    unittest.main()
