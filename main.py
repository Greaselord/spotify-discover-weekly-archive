import os
from datetime import datetime

import requests
from bs4 import BeautifulSoup
import spotipy
from spotipy.oauth2 import SpotifyOAuth
from dotenv import load_dotenv

load_dotenv()

CLIENT_ID = os.getenv("client_id")
CLIENT_SECRET = os.getenv("client_secret")
REDIRECT_URI = os.getenv("redirect_uri")
DISCOVER_WEEKLY_URL = os.getenv("discover_weekly_url")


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


def get_spotify_client():
    scope = "playlist-read-private playlist-modify-private"
    auth_manager = SpotifyOAuth(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        scope=scope,
        cache_path=".cache"
    )
    return spotipy.Spotify(auth_manager=auth_manager)


def main():
    print("Script started")

    tracks = get_discover_weekly_tracks()
    if not tracks:
        raise RuntimeError("No tracks were scraped from Discover Weekly.")

    sp = get_spotify_client()
    user_id = sp.current_user()["id"]

    now = datetime.now()
    month_year = now.strftime("%B %Y")
    year = now.strftime("%Y")

    monthly_name = f"Discover Weekly Archive {month_year}"
    yearly_name = f"Discover Weekly Archive {year}"

    playlists = []
    offset = 0
    while True:
        batch = sp.current_user_playlists(limit=50, offset=offset)["items"]
        if not batch:
            break
        playlists.extend(batch)
        offset += 50

    monthly_id = next((p["id"] for p in playlists if p["name"] == monthly_name), None)
    if not monthly_id:
        new_playlist = sp.current_user_playlist_create(
            name=monthly_name,
            public=False,
            description=f"Auto-generated archive of Discover Weekly tracks for {month_year}",
        )
        monthly_id = new_playlist["id"]
        print(f"Created new playlist: {monthly_name}")
    else:
        print(f"Playlist already exists: {monthly_name}")

    yearly_id = next((p["id"] for p in playlists if p["name"] == yearly_name), None)
    if not yearly_id:
        new_playlist = sp.current_user_playlist_create(
            name=yearly_name,
            public=False,
            description=f"Auto-generated archive of Discover Weekly tracks for {year}",
        )
        yearly_id = new_playlist["id"]
        print(f"Created new playlist: {yearly_name}")
    else:
        print(f"Playlist already exists: {yearly_name}")

    sp.playlist_add_items(playlist_id=monthly_id, items=tracks)
    print(f"Added {len(tracks)} tracks to playlist: {monthly_name}")

    sp.playlist_add_items(playlist_id=yearly_id, items=tracks)
    print(f"Added {len(tracks)} tracks to playlist: {yearly_name}")

    print("Script executed successfully!")


if __name__ == "__main__":
    main()
