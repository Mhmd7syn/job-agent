"""Normalized relational SQLite schema definitions and record models."""

from dataclasses import dataclass
import sqlite3
from typing import Optional

SCHEMA_VERSION = 1

SCHEMA_DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS jobs (
        job_id TEXT PRIMARY KEY,
        title TEXT,
        company TEXT,
        location TEXT,
        job_url TEXT,
        apply_url TEXT,
        job_type TEXT,
        date_posted TEXT,
        site TEXT,
        relevance_score REAL,
        description TEXT,
        workplace_setup TEXT DEFAULT 'On-site',
        status TEXT DEFAULT 'pending',
        apply_type TEXT DEFAULT 'manual',
        is_easy_apply INTEGER DEFAULT 0,
        timestamp TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS applications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        channel TEXT,
        status TEXT NOT NULL DEFAULT 'unapplied',
        applied_at TEXT,
        payload_snapshot TEXT DEFAULT '{}',
        pending_questions TEXT DEFAULT '[]',
        response_log TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (job_id) REFERENCES jobs(job_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_profile (
        profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1),
        full_name TEXT,
        email TEXT,
        phone TEXT,
        location TEXT,
        linkedin_url TEXT,
        github_url TEXT,
        portfolio_url TEXT,
        profile_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS roles (
        role_id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        resume_path TEXT,
        keywords_json TEXT NOT NULL DEFAULT '[]',
        enabled INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_jobs_url ON jobs(job_url)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_apply_url ON jobs(apply_url)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_apply_type ON jobs(apply_type)",
    "CREATE INDEX IF NOT EXISTS idx_apps_job_id ON applications(job_id)",
    "CREATE INDEX IF NOT EXISTS idx_apps_status ON applications(status)",
    "CREATE INDEX IF NOT EXISTS idx_roles_enabled ON roles(enabled)",
]


@dataclass
class JobRecord:
    job_id: str
    title: str = ""
    company: str = ""
    location: str = ""
    job_url: str = ""
    apply_url: Optional[str] = None
    job_type: Optional[str] = None
    date_posted: Optional[str] = None
    site: Optional[str] = None
    relevance_score: Optional[float] = None
    description: str = ""
    workplace_setup: str = "On-site"
    status: str = "pending"
    apply_type: str = "manual"
    is_easy_apply: int = 0
    timestamp: Optional[str] = None


@dataclass
class ApplicationRecord:
    job_id: str
    created_at: str
    id: Optional[int] = None
    channel: Optional[str] = None
    status: str = "unapplied"
    applied_at: Optional[str] = None
    payload_snapshot: str = "{}"
    pending_questions: str = "[]"
    response_log: Optional[str] = None


@dataclass
class UserProfileRecord:
    updated_at: str
    profile_id: int = 1
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    location: Optional[str] = None
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    profile_json: str = "{}"


@dataclass
class RoleRecord:
    name: str
    updated_at: str
    role_id: Optional[int] = None
    resume_path: Optional[str] = None
    keywords_json: str = "[]"
    enabled: int = 1
    sort_order: int = 0


def initialize_normalized_schema(conn: sqlite3.Connection) -> None:
    """Enable foreign keys and apply all normalized DDL statements."""
    conn.execute("PRAGMA foreign_keys = ON")
    for statement in SCHEMA_DDL_STATEMENTS:
        conn.execute(statement)
