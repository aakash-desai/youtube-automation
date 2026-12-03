"""Upload to YouTube with a stored OAuth refresh token."""

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
TOKEN_URI = "https://oauth2.googleapis.com/token"


def client(client_id, client_secret, refresh_token):
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        client_id=client_id,
        client_secret=client_secret,
        token_uri=TOKEN_URI,
        scopes=SCOPES,
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload(youtube, path, title, description, tags, privacy, category_id="28"):
    """Upload one video, resuming through transient network errors."""
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {
                # YouTube rejects titles over 100 chars outright.
                "title": title[:100],
                "description": description[:4900],
                "tags": tags[:15],
                "categoryId": category_id,
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        },
        media_body=MediaFileUpload(str(path), chunksize=8 << 20, resumable=True),
    )

    response = None
    while response is None:
        _, response = request.next_chunk()

    return response["id"]
