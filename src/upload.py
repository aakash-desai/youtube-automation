"""Upload to YouTube with a stored OAuth refresh token."""

import time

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


def statuses(youtube, video_ids):
    """Upload/processing status for videos, 50 per request.

    Note this reports *rejections* only. The Data API does not expose
    Content ID claims against a live video -- that needs the partner-only
    Content ID API, or YouTube Studio by hand.
    """
    found = {}
    for i in range(0, len(video_ids), 50):
        response = youtube.videos().list(
            part="status", id=",".join(video_ids[i:i + 50]), maxResults=50
        ).execute()
        for item in response.get("items", []):
            status = item.get("status", {})
            found[item["id"]] = {
                "upload": status.get("uploadStatus"),
                "privacy": status.get("privacyStatus"),
                "rejection": status.get("rejectionReason"),
                "failure": status.get("failureReason"),
            }
    return found


def wait_processed(youtube, video_id, minutes=15):
    """Block until YouTube has finished processing an upload.

    A Short's custom thumbnail is silently dropped if it is set before
    processing finishes -- thumbnails.set still returns 200.
    """
    for _ in range(minutes * 4):
        if statuses(youtube, [video_id]).get(video_id, {}).get("upload") == "processed":
            return True
        time.sleep(15)
    return False


def set_thumbnail(youtube, video_id, path):
    """Attach a custom thumbnail.

    Covered by the youtube.upload scope already held, so this needs no
    re-authorisation. It does need a phone-verified channel: on an
    unverified one Google returns 403 and the auto-picked frame stays.
    """
    youtube.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(str(path), mimetype="image/jpeg"),
    ).execute()


def upload(youtube, path, title, description, tags, privacy, category_id="28",
           publish_at=None, synthetic=False):
    """Upload one video, resuming through transient network errors.

    publish_at is an RFC 3339 UTC timestamp, e.g. "2026-12-08T00:00:00Z".
    YouTube honours it only on a private video and flips that video
    public itself at the time given, so passing it overrides `privacy`.
    A time in the past publishes immediately rather than erroring.
    """
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
    # YouTube requires disclosure of realistic AI-generated content, and
    # this is the field for it -- it shows viewers an "altered or
    # synthetic" label rather than adding anything to the description.
    # Set for the generated-video Shorts: the first one was a photo-real
    # kitten. Stylised still illustration is not what the rule targets.
    if synthetic:
        status["containsSyntheticMedia"] = True
    if publish_at:
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at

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
            "status": status,
        },
        media_body=MediaFileUpload(str(path), chunksize=8 << 20, resumable=True),
    )

    response = None
    while response is None:
        _, response = request.next_chunk()

    return response["id"]
