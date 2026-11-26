import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from core import read_tracklist


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "sync.db"


def now() -> str:
    return datetime.now(UTC).isoformat()


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def initialize():
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS tracks (
                id INTEGER PRIMARY KEY,
                source_key TEXT NOT NULL UNIQUE,
                source_row INTEGER NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                album TEXT NOT NULL DEFAULT '',
                year TEXT NOT NULL DEFAULT '',
                duration INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS youtube_items (
                video_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                duration INTEGER,
                position INTEGER,
                track_id INTEGER REFERENCES tracks(id),
                match_score REAL,
                detected_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_youtube_track ON youtube_items(track_id);
            CREATE TABLE IF NOT EXISTS spotify_playlist_items (
                uri TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                artists TEXT NOT NULL,
                album TEXT NOT NULL DEFAULT '',
                duration INTEGER NOT NULL DEFAULT 0,
                fetched_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS spotify_reviews (
                track_id INTEGER PRIMARY KEY REFERENCES tracks(id),
                status TEXT NOT NULL DEFAULT 'pending',
                spotify_uri TEXT,
                spotify_name TEXT,
                spotify_artists TEXT,
                spotify_album TEXT,
                spotify_duration INTEGER,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS playlist_pairs (
                video_id TEXT PRIMARY KEY REFERENCES youtube_items(video_id),
                status TEXT NOT NULL,
                confirmed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )


def import_tracklist(path: str | Path) -> int:
    tracks = read_tracklist(path)
    with connect() as db:
        db.execute("UPDATE tracks SET active = 0")
        for track in tracks:
            db.execute(
                """
                INSERT INTO tracks
                    (source_key, source_row, title, artist, album, year, duration, active)
                VALUES
                    (:source_key, :source_row, :title, :artist, :album, :year, :duration, 1)
                ON CONFLICT(source_key) DO UPDATE SET
                    source_row=excluded.source_row, title=excluded.title,
                    artist=excluded.artist, album=excluded.album,
                    year=excluded.year, duration=excluded.duration, active=1
                """,
                track,
            )
    return len(tracks)


def setting_get(key: str, default=None):
    with connect() as db:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except json.JSONDecodeError:
        return row["value"]


def setting_set(key: str, value):
    encoded = json.dumps(value)
    with connect() as db:
        db.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, encoded),
        )
