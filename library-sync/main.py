import asyncio
import base64
import json
import os
import secrets
import shutil
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core import normalize, spotify_match_score, youtube_match_score
from database import connect, import_tracklist, initialize, now, setting_get, setting_set


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

TRACKLIST_PATH = Path(os.getenv("TRACKLIST_PATH", "../TrackList.csv"))
if not TRACKLIST_PATH.is_absolute():
    TRACKLIST_PATH = (BASE_DIR / TRACKLIST_PATH).resolve()
YOUTUBE_PLAYLIST_ID = os.getenv("YOUTUBE_PLAYLIST_ID", "PLw_mzEPso867fRXTG4Crtjtq1JZhiI72_")
SPOTIFY_PLAYLIST_ID = os.getenv("SPOTIFY_PLAYLIST_ID", "4DPzta4ikMhnzg3vGBbZp8")
SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")
SPOTIFY_REDIRECT_URI = os.getenv(
    "SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8787/auth/spotify/callback"
)
SPOTIFY_MANUAL_MODE = os.getenv("SPOTIFY_MANUAL_MODE", "false").lower() in {
    "1", "true", "yes", "on"
}
SPOTIFY_SCOPES = "playlist-read-private playlist-modify-public playlist-modify-private"

app = FastAPI(title="NoxTune Library Sync", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


class SpotifyChoice(BaseModel):
    uri: str
    name: str
    artists: list[str]
    album: str = ""
    duration: int = 0


class LinkChoice(BaseModel):
    track_id: int


def mark_track_paired(db, track_id: int, status: str):
    db.execute(
        """
        INSERT INTO playlist_pairs(video_id, status, confirmed_at)
        SELECT video_id, ?, ? FROM youtube_items WHERE track_id=?
        ON CONFLICT(video_id) DO UPDATE SET
            status=excluded.status, confirmed_at=excluded.confirmed_at
        """,
        (status, now(), track_id),
    )


def require_spotify_config():
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        raise HTTPException(503, "Spotify credentials are not configured in library-sync/.env")


def track_rows() -> list[dict]:
    with connect() as db:
        return [dict(row) for row in db.execute("SELECT * FROM tracks WHERE active=1")]


def token_index(tracks: list[dict]):
    index: dict[str, set[int]] = {}
    by_id = {track["id"]: track for track in tracks}
    for track in tracks:
        tokens = set(normalize(f'{track["title"]} {track["artist"]}').split())
        for token in tokens:
            if len(token) > 1:
                index.setdefault(token, set()).add(track["id"])
    return index, by_id


def likely_tracks(label: str, index: dict[str, set[int]], by_id: dict[int, dict]) -> list[dict]:
    ids: set[int] = set()
    for token in normalize(label).split():
        if len(token) > 1:
            ids.update(index.get(token, ()))
    return [by_id[item_id] for item_id in ids] if ids else list(by_id.values())


def spotify_token_expired(token: dict) -> bool:
    return not token.get("access_token") or float(token.get("expires_at", 0)) < time.time() + 30


async def refresh_spotify_token(token: dict) -> dict:
    require_spotify_config()
    refresh_token = token.get("refresh_token")
    if not refresh_token:
        raise HTTPException(401, "Spotify is not connected")
    auth = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh_token},
            headers={"Authorization": f"Basic {auth}"},
        )
    if response.is_error:
        raise HTTPException(response.status_code, f"Spotify token refresh failed: {response.text}")
    fresh = response.json()
    fresh["refresh_token"] = fresh.get("refresh_token", refresh_token)
    fresh["expires_at"] = time.time() + int(fresh.get("expires_in", 3600))
    setting_set("spotify_token", fresh)
    return fresh


async def get_spotify_token() -> dict:
    token = setting_get("spotify_token", {})
    if not token:
        raise HTTPException(401, "Spotify is not connected. Open Connect Spotify on the host computer.")
    if spotify_token_expired(token):
        token = await refresh_spotify_token(token)
    return token


async def spotify_request(method: str, path: str, **kwargs) -> dict:
    token = await get_spotify_token()
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = f'Bearer {token["access_token"]}'
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.request(
            method, f"https://api.spotify.com/v1{path}", headers=headers, **kwargs
        )
    if response.status_code == 429:
        wait = response.headers.get("Retry-After", "a short while")
        raise HTTPException(429, f"Spotify rate limit reached; retry after {wait} seconds")
    if response.is_error:
        raise HTTPException(response.status_code, f"Spotify API error: {response.text}")
    return response.json() if response.content else {}


@app.on_event("startup")
def startup():
    initialize()
    if TRACKLIST_PATH.exists():
        import_tracklist(TRACKLIST_PATH)


@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/auth/spotify/start")
def spotify_login():
    require_spotify_config()
    state = secrets.token_urlsafe(24)
    setting_set("spotify_oauth_state", state)
    params = {
        "client_id": SPOTIFY_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": SPOTIFY_REDIRECT_URI,
        "scope": SPOTIFY_SCOPES,
        "state": state,
    }
    return RedirectResponse("https://accounts.spotify.com/authorize?" + urlencode(params))


@app.get("/auth/spotify/callback")
async def spotify_callback(code: str = "", state: str = "", error: str = ""):
    require_spotify_config()
    expected = setting_get("spotify_oauth_state")
    if error:
        raise HTTPException(400, f"Spotify authorization declined: {error}")
    if not code or not state or not secrets.compare_digest(state, expected or ""):
        raise HTTPException(400, "Invalid Spotify OAuth callback state")
    auth = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            "https://accounts.spotify.com/api/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": SPOTIFY_REDIRECT_URI,
            },
            headers={"Authorization": f"Basic {auth}"},
        )
    if response.is_error:
        raise HTTPException(response.status_code, f"Spotify authorization failed: {response.text}")
    token = response.json()
    token["expires_at"] = time.time() + int(token.get("expires_in", 3600))
    setting_set("spotify_token", token)
    setting_set("spotify_oauth_state", "")
    return RedirectResponse("/?spotify=connected")


@app.post("/api/import")
def import_csv():
    if not TRACKLIST_PATH.exists():
        raise HTTPException(404, f"Track list not found: {TRACKLIST_PATH}")
    return {"imported": import_tracklist(TRACKLIST_PATH)}


async def run_ytdlp() -> list[dict]:
    bundled = Path(sys.executable).parent / "yt-dlp"
    executable = shutil.which("yt-dlp") or (str(bundled) if bundled.exists() else None)
    if not executable:
        raise HTTPException(503, "yt-dlp is not installed. Run: pip install -r requirements.txt")
    url = f"https://www.youtube.com/playlist?list={YOUTUBE_PLAYLIST_ID}"
    process = await asyncio.create_subprocess_exec(
        executable,
        "--flat-playlist",
        "--dump-single-json",
        "--no-warnings",
        "--skip-download",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=240)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise HTTPException(504, "YouTube playlist refresh timed out")
    if process.returncode:
        message = stderr.decode(errors="replace").strip()
        raise HTTPException(502, f"yt-dlp could not read the playlist: {message}")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise HTTPException(502, "yt-dlp returned invalid playlist data") from exc
    return [entry for entry in payload.get("entries", []) if entry and entry.get("id")]


@app.post("/api/youtube/sync")
async def sync_youtube():
    entries = await run_ytdlp()
    tracks = track_rows()
    index, by_id = token_index(tracks)
    with connect() as db:
        known = {
            row["video_id"]: dict(row)
            for row in db.execute("SELECT video_id, track_id FROM youtube_items")
        }
        assigned = {
            row["track_id"]
            for row in db.execute("SELECT track_id FROM youtube_items WHERE track_id IS NOT NULL")
        }
        added = 0
        unmatched = 0
        for position, entry in enumerate(entries):
            video_id = entry["id"]
            title = entry.get("title") or video_id
            duration = int(entry.get("duration") or 0) or None
            if video_id in known:
                db.execute(
                    "UPDATE youtube_items SET title=?, duration=?, position=? WHERE video_id=?",
                    (title, duration, position, video_id),
                )
                continue
            candidates = [
                track for track in likely_tracks(title, index, by_id) if track["id"] not in assigned
            ]
            scored = sorted(
                ((youtube_match_score(track, title, duration), track) for track in candidates),
                key=lambda item: item[0],
                reverse=True,
            )
            score, match = scored[0] if scored else (0, None)
            track_id = match["id"] if match and score >= 0.70 else None
            if track_id:
                assigned.add(track_id)
            else:
                unmatched += 1
            db.execute(
                """
                INSERT INTO youtube_items
                    (video_id, title, duration, position, track_id, match_score, detected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (video_id, title, duration, position, track_id, score, now()),
            )
            added += 1
    setting_set("youtube_last_sync", now())
    return {"playlist_items": len(entries), "new_items": added, "unmatched_new_items": unmatched}


def spotify_track(entry: dict) -> dict | None:
    item = entry.get("item") or entry.get("track") or entry
    if not item or item.get("type") not in (None, "track"):
        return None
    return {
        "uri": item.get("uri", ""),
        "name": item.get("name", ""),
        "artists": [artist.get("name", "") for artist in item.get("artists", [])],
        "album": (item.get("album") or {}).get("name", ""),
        "duration": int(item.get("duration_ms") or 0) // 1000,
        "url": ((item.get("external_urls") or {}).get("spotify")),
        "image": next(
            (image.get("url") for image in (item.get("album") or {}).get("images", []) if image.get("url")),
            None,
        ),
    }


class InitialStateParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "initialState":
            self.inside = True

    def handle_endtag(self, tag):
        if tag == "script" and self.inside:
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)


async def sync_spotify_public():
    url = f"https://open.spotify.com/playlist/{SPOTIFY_PLAYLIST_ID}"
    async with httpx.AsyncClient(
        timeout=30,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (NoxTune read-only playlist check)"},
    ) as client:
        response = await client.get(url)
    if response.is_error:
        raise HTTPException(response.status_code, "Spotify's public playlist page could not be read")
    parser = InitialStateParser()
    parser.feed(response.text)
    if not parser.parts:
        raise HTTPException(502, "Spotify's public page did not contain playlist state")
    try:
        state = json.loads(base64.b64decode("".join(parser.parts)))
        uri = f"spotify:playlist:{SPOTIFY_PLAYLIST_ID}"
        entity = state["entities"]["items"][uri]
        count = int(entity["content"]["totalCount"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(502, "Spotify changed its public playlist page format") from exc
    setting_set("spotify_public_count", count)
    setting_set("spotify_last_sync", now())
    return {"playlist_items": count, "read_only": True}


@app.post("/api/spotify/sync")
async def sync_spotify():
    if SPOTIFY_MANUAL_MODE:
        return await sync_spotify_public()
    items = []
    offset = 0
    while True:
        payload = await spotify_request(
            "GET", f"/playlists/{SPOTIFY_PLAYLIST_ID}/items?limit=50&offset={offset}"
        )
        page = payload.get("items", [])
        items.extend(page)
        if not payload.get("next") or not page:
            break
        offset += len(page)

    parsed = [track for entry in items if (track := spotify_track(entry)) and track["uri"]]
    tracks = track_rows()
    index, by_id = token_index(tracks)
    with connect() as db:
        db.execute("DELETE FROM spotify_playlist_items")
        matched = 0
        for candidate in parsed:
            db.execute(
                """INSERT INTO spotify_playlist_items
                   (uri, name, artists, album, duration, fetched_at) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    candidate["uri"], candidate["name"], json.dumps(candidate["artists"]),
                    candidate["album"], candidate["duration"], now(),
                ),
            )
            options = likely_tracks(f'{candidate["name"]} {" ".join(candidate["artists"])}', index, by_id)
            scores = sorted(
                ((spotify_match_score(track, candidate), track) for track in options),
                key=lambda item: item[0], reverse=True,
            )
            if scores and scores[0][0] >= 0.84:
                track = scores[0][1]
                db.execute(
                    """
                    INSERT INTO spotify_reviews
                        (track_id, status, spotify_uri, spotify_name, spotify_artists,
                         spotify_album, spotify_duration, updated_at)
                    VALUES (?, 'already_present', ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(track_id) DO UPDATE SET
                        status='already_present', spotify_uri=excluded.spotify_uri,
                        spotify_name=excluded.spotify_name,
                        spotify_artists=excluded.spotify_artists,
                        spotify_album=excluded.spotify_album,
                        spotify_duration=excluded.spotify_duration,
                        updated_at=excluded.updated_at
                    """,
                    (
                        track["id"], candidate["uri"], candidate["name"],
                        json.dumps(candidate["artists"]), candidate["album"],
                        candidate["duration"], now(),
                    ),
                )
                matched += 1
    setting_set("spotify_last_sync", now())
    return {"playlist_items": len(parsed), "matched_csv_tracks": matched}


@app.get("/api/tracks/{track_id}/spotify-candidates")
async def spotify_candidates(track_id: int):
    with connect() as db:
        row = db.execute("SELECT * FROM tracks WHERE id=? AND active=1", (track_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Track not found")
    track = dict(row)
    query = f'track:"{track["title"]}" artist:"{track["artist"]}"'
    payload = await spotify_request(
        "GET", "/search", params={"q": query, "type": "track", "limit": 10}
    )
    candidates = []
    for raw in (payload.get("tracks") or {}).get("items", []):
        candidate = spotify_track(raw)
        if candidate:
            candidate["score"] = spotify_match_score(track, candidate)
            candidates.append(candidate)
    candidates.sort(key=lambda item: item["score"], reverse=True)
    return {"track": track, "candidates": candidates}


@app.post("/api/tracks/{track_id}/spotify-add")
async def spotify_add(track_id: int, choice: SpotifyChoice):
    with connect() as db:
        track = db.execute("SELECT id FROM tracks WHERE id=? AND active=1", (track_id,)).fetchone()
        existing = db.execute(
            "SELECT uri FROM spotify_playlist_items WHERE uri=?", (choice.uri,)
        ).fetchone()
    if not track:
        raise HTTPException(404, "Track not found")
    status = "already_present"
    if not existing:
        await spotify_request(
            "POST", f"/playlists/{SPOTIFY_PLAYLIST_ID}/items", json={"uris": [choice.uri]}
        )
        status = "added"
    with connect() as db:
        db.execute(
            """
            INSERT INTO spotify_reviews
                (track_id, status, spotify_uri, spotify_name, spotify_artists,
                 spotify_album, spotify_duration, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(track_id) DO UPDATE SET
                status=excluded.status, spotify_uri=excluded.spotify_uri,
                spotify_name=excluded.spotify_name,
                spotify_artists=excluded.spotify_artists,
                spotify_album=excluded.spotify_album,
                spotify_duration=excluded.spotify_duration,
                updated_at=excluded.updated_at
            """,
            (
                track_id, status, choice.uri, choice.name, json.dumps(choice.artists),
                choice.album, choice.duration, now(),
            ),
        )
        db.execute(
            """INSERT OR IGNORE INTO spotify_playlist_items
               (uri, name, artists, album, duration, fetched_at) VALUES (?, ?, ?, ?, ?, ?)""",
            (choice.uri, choice.name, json.dumps(choice.artists), choice.album, choice.duration, now()),
        )
        mark_track_paired(db, track_id, status)
    return {"status": status}


@app.post("/api/tracks/{track_id}/spotify-unavailable")
def spotify_unavailable(track_id: int):
    with connect() as db:
        if not db.execute("SELECT id FROM tracks WHERE id=?", (track_id,)).fetchone():
            raise HTTPException(404, "Track not found")
        db.execute(
            """INSERT INTO spotify_reviews(track_id, status, updated_at)
               VALUES (?, 'unavailable', ?)
               ON CONFLICT(track_id) DO UPDATE SET status='unavailable', updated_at=excluded.updated_at""",
            (track_id, now()),
        )
    return {"status": "unavailable"}


@app.post("/api/tracks/{track_id}/spotify-manual-added")
def spotify_manual_added(track_id: int):
    with connect() as db:
        track = db.execute(
            "SELECT * FROM tracks WHERE id=? AND active=1", (track_id,)
        ).fetchone()
        if not track:
            raise HTTPException(404, "Track not found")
        db.execute(
            """
            INSERT INTO spotify_reviews
                (track_id, status, spotify_name, spotify_artists, spotify_album,
                 spotify_duration, updated_at)
            VALUES (?, 'manual_added', ?, ?, ?, ?, ?)
            ON CONFLICT(track_id) DO UPDATE SET
                status='manual_added', spotify_uri=NULL,
                spotify_name=excluded.spotify_name,
                spotify_artists=excluded.spotify_artists,
                spotify_album=excluded.spotify_album,
                spotify_duration=excluded.spotify_duration,
                updated_at=excluded.updated_at
            """,
            (
                track_id, track["title"], json.dumps([track["artist"]]),
                track["album"], track["duration"], now(),
            ),
        )
        mark_track_paired(db, track_id, "manual_added")
    return {"status": "manual_added"}


@app.post("/api/sync/confirm-baseline")
def confirm_sync_baseline():
    spotify_count = setting_get("spotify_public_count")
    with connect() as db:
        youtube_count = db.execute("SELECT count(*) FROM youtube_items").fetchone()[0]
        if spotify_count is None:
            raise HTTPException(409, "Check Spotify before confirming the baseline")
        if youtube_count != spotify_count:
            raise HTTPException(
                409,
                f"Playlist counts differ: YouTube {youtube_count}, Spotify {spotify_count}",
            )
        db.execute(
            """
            INSERT INTO playlist_pairs(video_id, status, confirmed_at)
            SELECT video_id, 'baseline_confirmed', ? FROM youtube_items WHERE 1
            ON CONFLICT(video_id) DO UPDATE SET
                status='baseline_confirmed', confirmed_at=excluded.confirmed_at
            """,
            (now(),),
        )
        db.execute(
            """
            INSERT INTO spotify_reviews(track_id, status, updated_at)
            SELECT DISTINCT track_id, 'baseline_confirmed', ?
            FROM youtube_items WHERE track_id IS NOT NULL
            ON CONFLICT(track_id) DO UPDATE SET
                status='baseline_confirmed', updated_at=excluded.updated_at
            """,
            (now(),),
        )
    setting_set("sync_baseline_count", youtube_count)
    setting_set("sync_baseline_at", now())
    return {"status": "baseline_confirmed", "playlist_items": youtube_count}


@app.post("/api/youtube/{video_id}/link")
def link_youtube(video_id: str, choice: LinkChoice):
    with connect() as db:
        if not db.execute("SELECT id FROM tracks WHERE id=? AND active=1", (choice.track_id,)).fetchone():
            raise HTTPException(404, "Track not found")
        result = db.execute(
            "UPDATE youtube_items SET track_id=?, match_score=1 WHERE video_id=?",
            (choice.track_id, video_id),
        )
        if not result.rowcount:
            raise HTTPException(404, "YouTube item not found")
    return {"status": "linked"}


@app.get("/api/tracks/search")
def search_tracks(q: str = Query(min_length=1), limit: int = Query(20, ge=1, le=50)):
    words = [f"%{word}%" for word in normalize(q).split()[:5]]
    if not words:
        return []
    clauses = " AND ".join("lower(title || ' ' || artist) LIKE ?" for _ in words)
    with connect() as db:
        rows = db.execute(
            f"SELECT * FROM tracks WHERE active=1 AND {clauses} ORDER BY source_row LIMIT ?",
            (*words, limit),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/dashboard")
def dashboard(state: str = "needs_review", limit: int = Query(50, ge=1, le=200)):
    with connect() as db:
        total = db.execute("SELECT count(*) FROM tracks WHERE active=1").fetchone()[0]
        youtube = db.execute(
            "SELECT count(DISTINCT track_id) FROM youtube_items WHERE track_id IS NOT NULL"
        ).fetchone()[0]
        youtube_items = db.execute("SELECT count(*) FROM youtube_items").fetchone()[0]
        unmatched = db.execute(
            "SELECT count(*) FROM youtube_items WHERE track_id IS NULL"
        ).fetchone()[0]
        completed = db.execute(
            "SELECT count(*) FROM spotify_reviews "
            "WHERE status IN ('added','already_present','manual_added','baseline_confirmed')"
        ).fetchone()[0]
        unavailable = db.execute(
            "SELECT count(*) FROM spotify_reviews WHERE status='unavailable'"
        ).fetchone()[0]
        where = {
            "needs_review": "y.video_id IS NOT NULL AND COALESCE(s.status, 'pending')='pending'",
            "complete": "s.status IN ('added','already_present','manual_added','baseline_confirmed')",
            "unavailable": "s.status='unavailable'",
            "not_youtube": "y.video_id IS NULL",
        }.get(state, "y.video_id IS NOT NULL")
        reviews = db.execute(
            f"""
            SELECT t.*, y.video_id, y.title AS youtube_title, y.match_score,
                   COALESCE(s.status, 'pending') AS spotify_status,
                   s.spotify_uri, s.spotify_name, s.spotify_artists, s.spotify_album
            FROM tracks t
            LEFT JOIN youtube_items y ON y.track_id=t.id
            LEFT JOIN spotify_reviews s ON s.track_id=t.id
            WHERE t.active=1 AND {where}
            GROUP BY t.id
            ORDER BY COALESCE(y.position, 999999), t.source_row
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        paired = db.execute("SELECT count(*) FROM playlist_pairs").fetchone()[0]
        unmatched_rows = db.execute(
            """
            SELECT y.* FROM youtube_items y
            LEFT JOIN playlist_pairs p ON p.video_id=y.video_id
            WHERE y.track_id IS NULL AND p.video_id IS NULL
            ORDER BY y.position LIMIT 50
            """
        ).fetchall()
    spotify_public_count = setting_get("spotify_public_count")
    return {
        "counts": {
            "total": total,
            "youtube": youtube,
            "not_youtube": max(0, total - youtube),
            "complete": completed,
            "needs_review": max(0, youtube - completed - unavailable),
            "unavailable": unavailable,
            "unmatched_youtube": unmatched,
        },
        "spotify_connected": bool(setting_get("spotify_token")),
        "spotify_mode": "manual" if SPOTIFY_MANUAL_MODE else "api",
        "playlist_counts": {
            "youtube": youtube_items,
            "spotify": spotify_public_count,
            "count_aligned": (
                spotify_public_count is not None and spotify_public_count == youtube_items
            ),
            "paired": paired,
            "pending": max(0, youtube_items - paired),
        },
        "youtube_last_sync": setting_get("youtube_last_sync"),
        "spotify_last_sync": setting_get("spotify_last_sync"),
        "reviews": [dict(row) for row in reviews],
        "unmatched": [dict(row) for row in unmatched_rows],
    }
