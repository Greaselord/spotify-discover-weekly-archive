"""
Archive Spotify playlists that refresh weekly (Discover Weekly, Release
Radar, ...) into monthly and yearly playlists.

Works for free-tier accounts by driving the Spotify web player:
  1. Opens a headless browser with a saved session (auth_state.json).
  2. Uses the web player's internal APIs (GraphQL pathfinder + spclient)
     to fetch playlist contents, find/create archives and add tracks.

Configuration: edit playlists.json to add or remove source playlists.

One-time setup: run export_auth.py to capture auth_state.json.
"""

import os
import re
import json
from datetime import datetime

from playwright.sync_api import sync_playwright

PATHFINDER = "https://api-partner.spotify.com/pathfinder/v2/query"
SPCLIENT = "https://spclient.wg.spotify.com"

# Persisted-query hashes captured from the web player UI (2026-08).
HASH_PROFILE_ATTRIBUTES = "08ffb4730af3746e04a8301396f20875dbbce10c75243803091a9274eacc8ac0"
HASH_LIBRARY_V3 = "390c78e5b951029bad359785e69b07b536a509c581cbcd0aded5e5067f187455"
HASH_ADD_TO_PLAYLIST = "47b2a1234b17748d332dd0431534f22450e9ecbb3d5ddcdacbd83368636a0990"
HASH_FETCH_PLAYLIST_CONTENTS = "86dde7b9d9356e2369414647cf6950cfed96e778e129cfdfc99aea6c1613b3b0"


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

        # Captured from the page's own requests.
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
        """Return {name: uri} for the user's playlists via libraryV3."""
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

    def fetch_playlist_tracks(self, uri):
        """Return all track URIs in a playlist via fetchPlaylistContents."""
        tracks = []
        offset = 0
        while True:
            data = self._graphql(
                "fetchPlaylistContents",
                HASH_FETCH_PLAYLIST_CONTENTS,
                {
                    "uri": uri,
                    "offset": offset,
                    "limit": 50,
                    "includeEpisodeContentRatingsV2": True,
                },
            )
            found = self._find_track_uris(data)
            if not found:
                break
            tracks.extend(found)
            if len(found) < 50:
                break
            offset += 50

        # Deduplicate, preserving order.
        seen = set()
        return [t for t in tracks if not (t in seen or seen.add(t))]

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
        # The response carries the new playlist URI in a protobuf-ish body.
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

    @staticmethod
    def _find_track_uris(data):
        """Recursively collect spotify:track: URIs from a response."""
        results = []
        if isinstance(data, str):
            for match in re.finditer(r"spotify:track:[A-Za-z0-9]+", data):
                uri = match.group(0)
                if uri not in results:
                    results.append(uri)
        elif isinstance(data, dict):
            for value in data.values():
                results.extend(WebPlayerClient._find_track_uris(value))
        elif isinstance(data, list):
            for item in data:
                results.extend(WebPlayerClient._find_track_uris(item))
        return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def load_config():
    with open("playlists.json") as f:
        config = json.load(f)
    return config["playlists"]


def main():
    print("Script started")

    entries = load_config()
    print(f"Playlists to archive: {len(entries)}")

    client = WebPlayerClient().start()
    try:
        now = datetime.now()
        month_year = now.strftime("%B %Y")
        year = now.strftime("%Y")

        existing = client.list_playlists()

        for entry in entries:
            name = entry["name"]
            source_uri = entry["uri"]
            print(f"\n=== {name} ===")

            tracks = client.fetch_playlist_tracks(source_uri)
            print(f"  Source tracks: {len(tracks)}")
            if not tracks:
                print("  [warning: no tracks found — skipping]")
                continue

            for period in (month_year, year):
                archive_name = f"{name} Archive {period}"
                archive_uri = existing.get(archive_name)
                if archive_uri:
                    print(f"  Playlist already exists: {archive_name}")
                else:
                    archive_uri = client.create_playlist(archive_name)
                    existing[archive_name] = archive_uri
                    print(f"  Created new playlist: {archive_name}")

                current = set(client.fetch_playlist_tracks(archive_uri))
                missing = [t for t in tracks if t not in current]
                if missing:
                    client.add_tracks(archive_uri, missing)
                    print(f"  Added {len(missing)} tracks to: {archive_name}")
                else:
                    print(f"  No new tracks for: {archive_name}")

        print("\nScript executed successfully!")
    finally:
        client.close()


if __name__ == "__main__":
    main()
