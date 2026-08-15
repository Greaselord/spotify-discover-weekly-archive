import json
from playwright.sync_api import sync_playwright


def main():
    print("Opening browser for Spotify login...")
    print("Please log in to Spotify in the browser window that opens.")
    print("Waiting for login...")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto("https://open.spotify.com")

        # Wait for the user to log in by watching for a logged-in indicator.
        # The user-widget-link element appears once authenticated.
        print("Detecting login — look for the profile icon in the top-right...")
        try:
            page.wait_for_selector('[data-testid="user-widget-link"]', timeout=300_000)
            print("Login detected!")
        except Exception:
            print("Timed out waiting for login. Press Ctrl+C to abort.")
            # Fallback: wait indefinitely for the element
            page.wait_for_selector('[data-testid="user-widget-link"]', timeout=0)
            print("Login detected!")

        # Save auth state (cookies + localStorage)
        auth_state = context.storage_state()
        with open("auth_state.json", "w") as f:
            json.dump(auth_state, f, indent=2)

        print()
        print("=" * 60)
        print("Auth state saved to auth_state.json")
        print()
        print("To set up GitHub Actions, encode the file and add it as a secret:")
        print("  certutil -encode auth_state.json temp.b64 && type temp.b64")
        print("  Then copy the output to GitHub → Settings → Secrets → AUTH_STATE")
        print("=" * 60)

        browser.close()


if __name__ == "__main__":
    main()
