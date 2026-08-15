"""
Archive Spotify's Discover Weekly playlist into monthly & yearly playlists.

Works for free-tier accounts by driving the Spotify web player:
  1. Scrapes the Discover Weekly page for track URIs (no auth needed).
  2. Opens a headless browser with a saved session (auth_state.json).
  3. Uses the web player's internal APIs (GraphQL pathfinder + spclient)
     to find/create playlists and add tracks.

One-time setup: run export_auth.py to capture auth_state.json.
"""

import os
import re
import json
import time
from datetime import datetime

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from dotenv import load_dotenv

load_dotenv()

DISCOVER_WEEKLY_URL = os.getenv("discover_weekly_url")

PATHFINDER = "https://api-partner.spotify.com/pathfinder/v2/query"
SPCLIENT = "https://spclient.wg.spotify.com"

# Persisted-query hashes captured from the web player UI (2026-08).
HASH_PROFILE_ATTRIBUTES = "08ffb4730af3746e04a8301396f20875dbbce10c75243803091a9274eacc8ac0"
HASH_LIBRARY_V3 = "390c78e5b951029bad359785e69b07b536a509c581cbcd0aded5e5067f187455"
HASH_ADD_TO_PLAYLIST = "47b2a1234b17748d332dd0431534f22450e9ecbb3d5ddcdacbd83368636a0990"


# ---------------------------------------------------------------------------
# Step 1 — scrape Discover Weekly tracks (no auth required)
# ---------------------------------------------------------------------------

def get_discover_weekly_tracks():
    response = requests.get(DISCOVER_WEEKLY_URL)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    tracks = []

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("/track/"):
            track_id = href.split("/track/")[1].split("?")[0]
            uri = f"spotify:track:{track_id}"
            if uri not in tracks:
                tracks.append(uri)

    print(f"No of tracks found: {len(tracks)}")
    return tracks


# ---------------------------------------------------------------------------
# Step 2 — browser session + web player API calls
# ---------------------------------------------------------------------------

class WebPlayerClient:
    """Wraps Playwright + the web player's internal APIs."""

    def __init__(self):
        # In CI the auth state arrives base64-encoded in the AUTH_STATE
        # env var; locally it lives in auth_state.json.
        if not os.path.isfile("auth_state.json"):
            auth_b64 = os.getenv("AUTH_STATE")
            if not auth_b64:
                raise RuntimeError(
                    "auth_state.json not found. Run export_auth.py first "
                    "(or set the AUTH_STATE secret in CI)."
                )
            import base64
            with open("auth_state.json", "w") as f:
                f.write(base64.b64decode(auth_b64).decode())
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        )
        self._context = self._browser.new_context(
            storage_state="auth_state.json"
        )
        self._page = self._context.new_page()

        # Capture the bearer token from the page's own requests.
        self._token = None
        self._username = None

    def start(self):
        def capture(route):
            if not self._token:
                auth = route.request.headers.get("authorization", "")
                if auth.startswith("Bearer "):
                    self._token = auth.split("Bearer ", 1)[1]
            route.continue_()

        self._page.route("**/*", capture)
        self._page.goto(
            "https://open.spotify.com/collection/playlists",
            wait_until="load",
            timeout=30000,
        )
        try:
            self._page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        self._page.wait_for_timeout(5000)

        if not self._token:
            self.close()
            raise RuntimeError(
                "Could not capture a web-player token — the session may "
                "have expired. Re-run export_auth.py."
            )
        print("Web-player token obtained")
        return self

    def close(self):
        try:
            self._browser.close()
        except Exception:
            pass
        try:
            self._playwright.stop()
        except Exception:
            pass

    # -- raw calls ----------------------------------------------------------

    def _graphql(self, operation_name, sha256_hash, variables):
        """POST a persisted GraphQL query via the browser context."""
        body = {
            "variables": variables,
            "operationName": operation_name,
            "extensions": {
                "persistedQuery": {"version": 1, "sha256Hash": sha256_hash}
            },
        }
        result = self._page.evaluate(
            """
            async ({token, url, body}) => {
                const resp = await fetch(url, {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + token
                    },
                    body: JSON.stringify(body),
                    credentials: "include"
                });
                const text = await resp.text();
                return { status: resp.status, text };
            }
            """,
            {"token": self._token, "url": PATHFINDER, "body": body},
        )
        if result["status"] != 200:
            raise RuntimeError(
                f"GraphQL {operation_name} failed: {result['status']} "
                f"{result['text'][:200]}"
            )
        return json.loads(result["text"])

    def _spclient(self, method, path, body):
        """POST/PUT to spclient endpoints via the browser context."""
        result = self._page.evaluate(
            """
            async ({token, url, method, body}) => {
                const resp = await fetch(url, {
                    method,
                    headers: {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + token
                    },
                    body: JSON.stringify(body),
                    credentials: "include"
                });
                const text = await resp.text();
                return { status: resp.status, text };
            }
            """,
            {
                "token": self._token,
                "url": SPCLIENT + path,
                "method": method,
                "body": body,
            },
        )
        if result["status"] not in (200, 201, 202, 204):
            raise RuntimeError(
                f"spclient {method} {path} failed: {result['status']} "
                f"{result['text'][:200]}"
            )
        text = (result["text"] or "").strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            print(f"  [warning: non-JSON response from {path}: {text[:120]}]")
            return {"raw": text}

    # -- high-level operations ---------------------------------------------

    def get_username(self):
        if self._username:
            return self._username
        data = self._graphql(
            "profileAttributes", HASH_PROFILE_ATTRIBUTES, {}
        )
        # Response shape: data.me.profile.username
        self._username = data["data"]["me"]["profile"]["username"]
        print(f"Username: {self._username}")
        return self._username

    def list_playlists(self):
        """Return {name: uri} for the user's library via libraryV3."""
        out = {}
        offset = 0
        while True:
            variables = {
                "order": None,
                "textFilter": "",
                "features": ["LIKED_SONGS", "YOUR_EPISODES_V2",
                             "PRERELEASES", "PRERELEASES_V2", "CLIPS",
                             "EVENTS"],
                "limit": 50,
                "offset": offset,
                "flatten": False,
                "expandedFolders": [],
                "folderUri": None,
                "includeFoldersWhenFlattening": True,
            }
            data = self._graphql("libraryV3", HASH_LIBRARY_V3, variables)

            items = data["data"]["me"]["libraryV3"].get("items", [])
            if not items:
                break
            for entry in items:
                inner = entry.get("item", {})
                data_inner = inner.get("data", {}) or {}
                uri = data_inner.get("uri")
                name = data_inner.get("name")
                if uri and name and uri.startswith("spotify:playlist:"):
                    out[name] = uri
            if len(items) < 50:
                break
            offset += 50
        return out

    def create_playlist(self, name):
        """Create a playlist, add it to the rootlist, return its URI."""
        # 1 — create with the desired name
        resp = self._spclient(
            "POST",
            "/playlist/v2/playlist",
            {
                "ops": [{
                    "kind": "UPDATE_LIST_ATTRIBUTES",
                    "updateListAttributes": {
                        "newAttributes": {"values": {"name": name}}
                    },
                }]
            },
        )
        # The response contains the new playlist URI (observed shape:
        # {"playlist": {"uri": "spotify:playlist:..."}} — search for it).
        uri = self._find_uri(resp)

        # 2 — add to the user's rootlist so it shows in the library
        username = self.get_username()
        self._spclient(
            "POST",
            f"/playlist/v2/user/{username}/rootlist/changes",
            {
                "deltas": [{
                    "ops": [{
                        "kind": "ADD",
                        "add": {
                            "items": [{"uri": uri}],
                            "addFirst": True,
                        },
                    }],
                    "info": {"source": {"client": "WEBPLAYER"}},
                }]
            },
        )
        return uri

    def add_tracks(self, playlist_uri, track_uris):
        """Add tracks to a playlist via the addToPlaylist GraphQL op."""
        self._graphql(
            "addToPlaylist",
            HASH_ADD_TO_PLAYLIST,
            {
                "playlistItemUris": track_uris,
                "playlistUri": playlist_uri,
                "newPosition": {
                    "moveType": "BOTTOM_OF_PLAYLIST",
                    "fromUid": None,
                },
            },
        )

    @staticmethod
    def _find_uri(data):
        """Search a JSON structure or raw text for a spotify:playlist: URI."""
        if isinstance(data, str):
            if data.startswith("spotify:playlist:"):
                return data
            return None
        if isinstance(data, dict):
            # Raw (protobuf-ish) responses carry the URI in the text.
            raw = data.get("raw", "")
            match = re.search(r"spotify:playlist:[A-Za-z0-9]+", raw)
            if match:
                return match.group(0)
            for value in data.values():
                found = WebPlayerClient._find_uri(value)
                if found:
                    return found
        elif isinstance(data, list):
            for item in data:
                found = WebPlayerClient._find_uri(item)
                if found:
                    return found
        raise RuntimeError(
            f"Could not find playlist URI in create response: {data}"
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("Script started")

    # 1 — scrape
    tracks = get_discover_weekly_tracks()
    if not tracks:
        raise RuntimeError("No tracks were scraped from Discover Weekly.")

    # 2 — browser session
    client = WebPlayerClient().start()
    try:
        # 3 — ensure archive playlists exist
        now = datetime.now()
        month_year = now.strftime("%B %Y")
        year = now.strftime("%Y")

        monthly_name = f"Discover Weekly Archive {month_year}"
        yearly_name = f"Discover Weekly Archive {year}"

        playlists = client.list_playlists()

        monthly_uri = playlists.get(monthly_name)
        if monthly_uri:
            print(f"Playlist already exists: {monthly_name}")
        else:
            monthly_uri = client.create_playlist(monthly_name)
            print(f"Created new playlist: {monthly_name}")

        yearly_uri = playlists.get(yearly_name)
        if yearly_uri:
            print(f"Playlist already exists: {yearly_name}")
        else:
            yearly_uri = client.create_playlist(yearly_name)
            print(f"Created new playlist: {yearly_name}")

        # 4 — add tracks to both
        client.add_tracks(monthly_uri, tracks)
        print(f"Added {len(tracks)} tracks to playlist: {monthly_name}")

        client.add_tracks(yearly_uri, tracks)
        print(f"Added {len(tracks)} tracks to playlist: {yearly_name}")

        print("Script executed successfully!")
    finally:
        client.close()


if __name__ == "__main__":
    main()
