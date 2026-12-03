"""One-time: mint the refresh token that GitHub Actions will reuse.

Run this on your own machine, once:

    pip install google-auth-oauthlib
    python tools/get_refresh_token.py client_secret.json

It opens a browser, you approve, and it prints the refresh token to paste
into the YT_REFRESH_TOKEN repository secret.

IMPORTANT: a refresh token issued while your OAuth consent screen is in
"Testing" status expires after 7 days, which will silently break the cron a
week after it starts working. Move the consent screen to "In production"
before you run this.
"""

import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: python tools/get_refresh_token.py <client_secret.json>")

    flow = InstalledAppFlow.from_client_secrets_file(sys.argv[1], SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")

    if not creds.refresh_token:
        sys.exit("No refresh token returned. Revoke the app's access at "
                 "https://myaccount.google.com/permissions and run again.")

    print("\nYT_CLIENT_ID     =", creds.client_id)
    print("YT_CLIENT_SECRET =", creds.client_secret)
    print("YT_REFRESH_TOKEN =", creds.refresh_token)


if __name__ == "__main__":
    main()
