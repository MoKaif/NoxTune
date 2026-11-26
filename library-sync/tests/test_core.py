import tempfile
import unittest
from pathlib import Path

from core import normalize, read_tracklist, spotify_match_score, youtube_match_score


class MatchingTests(unittest.TestCase):
    def test_normalize_handles_punctuation_and_accents(self):
        self.assertEqual(normalize("Don’t Stop ’Til"), "dont stop til")

    def test_youtube_official_audio_is_a_strong_match(self):
        track = {"title": "Samurai", "artist": "Lupe Fiasco", "duration": 194}
        score = youtube_match_score(track, "Lupe Fiasco - Samurai (Official Audio)", 194)
        self.assertGreater(score, 0.9)

    def test_youtube_live_version_is_penalized(self):
        track = {"title": "Samurai", "artist": "Lupe Fiasco", "duration": 194}
        studio = youtube_match_score(track, "Lupe Fiasco - Samurai (Official Audio)", 194)
        live = youtube_match_score(track, "Lupe Fiasco - Samurai Live", 240)
        self.assertGreater(studio, live)

    def test_spotify_duration_affects_ranking(self):
        track = {"title": "Funny Guy", "artist": "Schoolboy Q", "album": "Blue Lips", "duration": 196}
        correct = {"name": "Funny Guy", "artists": ["ScHoolboy Q"], "album": "BLUE LIPS", "duration": 196}
        wrong = {**correct, "duration": 158}
        self.assertGreater(spotify_match_score(track, correct), spotify_match_score(track, wrong))

    def test_csv_import_preserves_exact_duplicate_rows(self):
        content = "\ufeffTitle;Artist;Album;Year;LengthSeconds\nSong;Artist;Album;2020;200\nSong;Artist;Album;2020;200\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tracks.csv"
            path.write_text(content, encoding="utf-8")
            rows = read_tracklist(path)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["source_key"], rows[1]["source_key"])


if __name__ == "__main__":
    unittest.main()

