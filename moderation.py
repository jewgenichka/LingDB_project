"""Persistent moderation records for the direct AI-search path."""

import sqlite3

from db import DB


def ensure_moderation_tables() -> None:
    with sqlite3.connect(DB) as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS ai_search_bans (
                user_id INTEGER PRIMARY KEY,
                reason TEXT,
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS ai_search_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                query_excerpt TEXT NOT NULL,
                reason TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')


def is_banned(user_id: int) -> bool:
    with sqlite3.connect(DB) as conn:
        row = conn.execute(
            "SELECT 1 FROM ai_search_bans WHERE user_id = ?", (int(user_id),)
        ).fetchone()
    return row is not None


def add_ban(user_id: int, reason: str = "", created_by: int | None = None) -> bool:
    with sqlite3.connect(DB) as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO ai_search_bans(user_id, reason, created_by) "
            "VALUES (?, ?, ?)",
            (int(user_id), (reason or "")[:300], created_by),
        )
    return cursor.rowcount > 0


def remove_ban(user_id: int) -> bool:
    with sqlite3.connect(DB) as conn:
        cursor = conn.execute(
            "DELETE FROM ai_search_bans WHERE user_id = ?", (int(user_id),)
        )
    return cursor.rowcount > 0


def record_suspicious_query(user_id: int, query: str, reason: str = "") -> None:
    with sqlite3.connect(DB) as conn:
        conn.execute(
            "INSERT INTO ai_search_reports(user_id, query_excerpt, reason) "
            "VALUES (?, ?, ?)",
            (int(user_id), (query or "")[:500], (reason or "")[:160]),
        )
