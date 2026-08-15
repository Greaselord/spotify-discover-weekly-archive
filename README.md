# Spotify Weekly Playlist Archive

Automatically archives Spotify playlists that refresh weekly (Discover Weekly, Release Radar, ...) into monthly and yearly private playlists — no Spotify Premium required.

For each source playlist, the script maintains:
- `<Name> Archive <Month Year>` (e.g. "Release Radar Archive August 2026")
- `<Name> Archive <Year>` (e.g. "Release Radar Archive 2026")

Archives are created automatically and only new tracks are added, so re-running is safe (idempotent).

It works on free accounts by driving the Spotify web player's own internal APIs — no Spotify Developer app needed.

## How it works

| Step | Method |
|---|---|
| Playlist contents | Web player GraphQL (`fetchPlaylistContents`, paginated) |
| Authentication | Playwright headless Chromium + saved browser session (cookies) |
| List playlists | Web player GraphQL (`libraryV3`) |
| Create playlist | Web player internal API (`spclient.wg.spotify.com`) |
| Add tracks | Web player GraphQL (`addToPlaylist`) — only missing tracks |

## Adding / removing playlists

Edit **`playlists.json`** — each entry needs a display name and the playlist URI:

```json
{
  "playlists": [
    { "name": "Discover Weekly", "uri": "spotify:playlist:37i9dQZEVXcFWVCk1lOSkW" },
    { "name": "Release Radar",   "uri": "spotify:playlist:37i9dQZEVXcFVDG7pvVZ1i" }
  ]
}
```

To get a playlist's URI: open it in the Spotify web player and copy the last part of the URL (`open.spotify.com/playlist/<id>`) into `spotify:playlist:<id>`.

## Setup (local)

1. **Install dependencies**
   ```
   pip install -r requirements.txt
   playwright install chromium
   ```

2. **Capture your Spotify session** (one-time)
   ```
   python export_auth.py
   ```
   A browser opens — log in to Spotify. The script auto-detects the login and saves the session to `auth_state.json` (gitignored).

3. **Run the archive**
   ```
   python main.py
   ```

## Setup (GitHub Actions)

1. Encode your auth state:
   ```
   certutil -encode auth_state.json temp.b64 && type temp.b64
   ```
2. Add it to GitHub → **Settings → Secrets and variables → Actions** as `AUTH_STATE`
3. Push — the workflow runs **daily at 7:23 AM UTC** (idempotent, so any playlist's refresh day is covered), with a manual trigger available in the Actions tab.

> **Note:** The session cookies last ~1 year. When the workflow starts failing with "Could not capture a web-player token", re-run `export_auth.py` and update the `AUTH_STATE` secret.

## How the pieces were reverse-engineered

Spotify's public Web API requires a Premium-owned developer app (2026 change), so this project uses the endpoints the web player itself calls:

- `POST api-partner.spotify.com/pathfinder/v2/query` — GraphQL with persisted-query hashes (captured from the web player UI)
- `POST spclient.wg.spotify.com/playlist/v2/playlist` — create playlist
- `POST spclient.wg.spotify.com/playlist/v2/user/{username}/rootlist/changes` — add playlist to library

The persisted-query hashes are constants in `main.py` and may need updating if Spotify ships a new web player version. To refresh them, drive the UI (Create → Playlist, add a track via the playlist page's search box) while capturing requests with a route interceptor.

## Troubleshooting

- **"Could not capture a web-player token"** — session expired; re-run `export_auth.py`
- **"no tracks found"** for a playlist — the URI is probably wrong; check `playlists.json` against the playlist's web URL
- **GraphQL errors** — Spotify may have rotated the persisted-query hashes; re-capture them from the web player UI
- **Test playlists left behind** — deleting playlists via these internal APIs is not implemented; clean up from the Spotify UI
