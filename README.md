# Spotify Discover Weekly Archive

Automatically archives your Spotify **Discover Weekly** playlist into monthly and yearly private playlists — no Spotify Premium required.

The script:
1. **Scrapes** the Discover Weekly playlist page (public web page, no auth needed)
2. **Authenticates** using a saved browser session (Playwright)
3. **Archives** the week's tracks into `Discover Weekly Archive <Month Year>` and `Discover Weekly Archive <Year>` playlists, creating them on the fly

It works on free accounts by driving the Spotify web player's own internal APIs — no Spotify Developer app needed.

## How it works

| Step | Method |
|---|---|
| Get this week's tracks | BeautifulSoup scrape of the Discover Weekly page |
| Authentication | Playwright headless Chromium + saved browser session (cookies) |
| List playlists | Web player GraphQL (`libraryV3`) |
| Create playlist | Web player internal API (`spclient.wg.spotify.com`) |
| Add tracks | Web player GraphQL (`addToPlaylist`) |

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
3. Push — the `archive-discover-weekly.yml` workflow runs **every Monday at 8:00 AM UTC** (right after Discover Weekly refreshes), with a manual trigger available in the Actions tab.

> **Note:** The session cookies last ~1 year. When the workflow starts failing with "Could not capture a web-player token", re-run `export_auth.py` and update the `AUTH_STATE` secret.

## How the pieces were reverse-engineered

Spotify's public Web API requires a Premium-owned developer app (2026 change), so this project uses the endpoints the web player itself calls:

- `POST api-partner.spotify.com/pathfinder/v2/query` — GraphQL with persisted-query hashes (captured from the web player UI)
- `POST spclient.wg.spotify.com/playlist/v2/playlist` — create playlist
- `POST spclient.wg.spotify.com/playlist/v2/user/{username}/rootlist/changes` — add playlist to library

The persisted-query hashes are constants in `main.py` and may need updating if Spotify ships a new web player version. To refresh them, drive the UI (Create → Playlist, add a track via the playlist page's search box) while capturing requests with a route interceptor.

## Troubleshooting

- **"Could not capture a web-player token"** — session expired; re-run `export_auth.py`
- **No tracks scraped** — Spotify may have changed the Discover Weekly page markup; check `main.py`'s `get_discover_weekly_tracks()`
- **GraphQL errors** — Spotify may have rotated the persisted-query hashes; re-capture them from the web player UI
- **Test playlists left behind** — deleting playlists via these internal APIs is not implemented; clean up from the Spotify UI
