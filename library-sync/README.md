# NoxTune Library Sync

A small LAN dashboard that treats additions to a YouTube playlist as the signal
to review the same song for Spotify. It does not play or download media.

## What it does

1. Imports `../TrackList.csv` into a local SQLite ledger.
2. Reads the public YouTube playlist with `yt-dlp` in metadata-only mode.
3. Matches YouTube entries to CSV rows by title, artist, and duration.
4. In API mode, imports the existing Spotify playlist and ranks Spotify matches.
5. In manual mode, opens an exact Spotify search and records **I added it** or
   **Unavailable** without using Spotify's Web API.

Progress and OAuth tokens are stored in `data/sync.db`. The database and `.env`
are ignored by Git.

## Setup

Spotify requires the app owner to have Premium in Development Mode.

If you do not have Premium, set `SPOTIFY_MANUAL_MODE=true` in `.env`. You do not
need to connect Spotify or provide API credentials in this mode. After adding a
track through the normal Spotify app or website, press **I added it** in this
dashboard to preserve progress.

In manual mode, **Check Spotify** reads the total item count shown by the public
playlist page and compares it with the full YouTube playlist count. Spotify's
public page does not expose the complete playlist contents, so equal counts are
reported as count-aligned rather than track-by-track verified.

`POST /api/sync/confirm-baseline` records an equal-count, user-confirmed starting
point. It never changes either remote playlist. New YouTube additions remain
pending until **I added it** is recorded for Spotify.

For API mode only:

1. In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard),
   create a Web API app.
2. Add this exact redirect URI:

   ```text
   http://127.0.0.1:8787/auth/spotify/callback
   ```

   Spotify does not allow `localhost` as the loopback redirect hostname.
3. Rotate any client secret that has been pasted into chat or otherwise shared.
4. Create the local environment and configuration:

   ```bash
   cd library-sync
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   ```

5. Put the new Spotify Client ID and Client Secret in `.env`. Do not commit it.
6. Start the service:

   ```bash
   ./start.sh
   ```

7. On the host computer, visit `http://127.0.0.1:8787` and select
   **Connect Spotify**. The OAuth callback uses the host's loopback interface.
8. On another LAN device, visit `http://HOST_LAN_IP:8787`.

Use this only on a trusted home LAN. The current lightweight version has no
login screen; anyone who can reach the port can operate the review dashboard.

## First run

Run the operations in this order:

1. **Refresh YouTube** — the first run can take a while for a large playlist.
2. In API mode, **Connect Spotify** on the host and **Refresh Spotify**.
3. In manual mode, open each Spotify search, add the correct result using
   Spotify, and press **I added it** in the dashboard.

Later, after adding a song in YouTube, press **Refresh YouTube** again. Only its
previously unseen video ID is inserted into the ledger.

## Tests

The matching tests use only Python's standard library:

```bash
python -m unittest discover -s tests -v
```

API documentation is available locally at `http://127.0.0.1:8787/api/docs`.
