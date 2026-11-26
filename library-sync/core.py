import csv
import hashlib
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path


NOISE_WORDS = re.compile(
    r"\b(official|music|lyric|lyrics|audio|video|visualizer|hd|hq|vevo)\b",
    re.IGNORECASE,
)
VERSION_WORDS = re.compile(
    r"\b(live|remix|sped up|slowed|reverb|karaoke|cover|instrumental|nightcore)\b",
    re.IGNORECASE,
)


def normalize(value: str | None) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = value.encode("ascii", "ignore").decode().lower()
    value = value.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def clean_video_title(value: str) -> str:
    value = re.sub(r"[\[(].*?[\])]", " ", value)
    return normalize(NOISE_WORDS.sub(" ", value))


def similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


def youtube_match_score(track: dict, video_title: str, video_duration: int | None = None) -> float:
    title = normalize(track.get("title"))
    artist = normalize(track.get("artist"))
    candidate = clean_video_title(video_title)
    combined = max(
        similarity(candidate, f"{artist} {title}"),
        similarity(candidate, f"{title} {artist}"),
    )
    title_score = similarity(title, candidate)
    if title and title in candidate:
        title_score = max(title_score, 0.94)
    artist_score = 1.0 if artist and artist in candidate else similarity(artist, candidate)
    score = 0.50 * title_score + 0.30 * artist_score + 0.20 * combined

    expected_duration = int(track.get("duration") or 0)
    if video_duration and expected_duration:
        difference = abs(video_duration - expected_duration)
        duration_score = max(0.0, 1.0 - difference / 45)
        score = 0.85 * score + 0.15 * duration_score

    expected_has_version = bool(VERSION_WORDS.search(track.get("title") or ""))
    candidate_has_version = bool(VERSION_WORDS.search(video_title))
    if candidate_has_version and not expected_has_version:
        score -= 0.18
    return round(max(0.0, min(score, 1.0)), 4)


def spotify_match_score(track: dict, candidate: dict) -> float:
    title = similarity(normalize(track.get("title")), normalize(candidate.get("name")))
    expected_artists = normalize(track.get("artist"))
    actual_artists = normalize(" ".join(candidate.get("artists") or []))
    artist = similarity(expected_artists, actual_artists)
    if expected_artists and expected_artists in actual_artists:
        artist = max(artist, 0.95)
    album = similarity(normalize(track.get("album")), normalize(candidate.get("album")))
    expected_duration = int(track.get("duration") or 0)
    actual_duration = int(candidate.get("duration") or 0)
    duration = 0.5
    if expected_duration and actual_duration:
        duration = max(0.0, 1.0 - abs(expected_duration - actual_duration) / 30)
    score = 0.45 * title + 0.30 * artist + 0.15 * duration + 0.10 * album
    expected_has_version = bool(VERSION_WORDS.search(track.get("title") or ""))
    candidate_has_version = bool(VERSION_WORDS.search(candidate.get("name") or ""))
    if candidate_has_version and not expected_has_version:
        score -= 0.15
    return round(max(0.0, min(score, 1.0)), 4)


def read_tracklist(path: str | Path) -> list[dict]:
    path = Path(path)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=";")
        required = {"Title", "Artist", "Album", "Year", "LengthSeconds"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(f"Expected semicolon-delimited columns: {', '.join(sorted(required))}")
        occurrences: defaultdict[str, int] = defaultdict(int)
        tracks = []
        for row_number, row in enumerate(reader, 2):
            raw_key = "|".join(
                normalize(row.get(field))
                for field in ("Title", "Artist", "Album", "Year", "LengthSeconds")
            )
            occurrences[raw_key] += 1
            source_key = hashlib.sha256(
                f"{raw_key}|{occurrences[raw_key]}".encode()
            ).hexdigest()[:24]
            try:
                duration = int(float(row.get("LengthSeconds") or 0))
            except ValueError:
                duration = 0
            tracks.append(
                {
                    "source_key": source_key,
                    "source_row": row_number,
                    "title": (row.get("Title") or "").strip(),
                    "artist": (row.get("Artist") or "").strip(),
                    "album": (row.get("Album") or "").strip(),
                    "year": (row.get("Year") or "").strip(),
                    "duration": duration,
                }
            )
        return tracks

