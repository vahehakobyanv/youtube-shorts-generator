import logging
import os

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .base import UploadError, Uploader

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.environ.get(
    "GOOGLE_REDIRECT_URI",
    "http://localhost:8000/oauth/youtube/callback",
)

YT_TITLE_MAX = 100
YT_DESCRIPTION_MAX = 5000


class YouTubeUploader(Uploader):
    platform = "youtube"

    @classmethod
    def _flow(cls) -> Flow:
        if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
            raise UploadError(
                "Google OAuth not configured. Set GOOGLE_CLIENT_ID and "
                "GOOGLE_CLIENT_SECRET (enable YouTube Data API v3)."
            )
        client_config = {
            "web": {
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [GOOGLE_REDIRECT_URI],
            }
        }
        flow = Flow.from_client_config(client_config, scopes=SCOPES)
        flow.redirect_uri = GOOGLE_REDIRECT_URI
        return flow

    @classmethod
    def authorize_url(cls, state: str) -> str:
        flow = cls._flow()
        url, _ = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
            state=state,
        )
        return url

    @classmethod
    def handle_callback(cls, code: str) -> dict:
        flow = cls._flow()
        try:
            flow.fetch_token(code=code)
        except Exception as exc:
            raise UploadError(f"YouTube OAuth token exchange failed: {exc}") from exc

        creds = flow.credentials
        return {
            "access_token": creds.token,
            "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri,
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "scopes": list(creds.scopes or SCOPES),
            "expiry": creds.expiry.isoformat() if creds.expiry else None,
        }

    @classmethod
    def upload(
        cls,
        tokens: dict,
        video_path: str,
        *,
        title: str,
        description: str,
    ) -> dict:
        creds = Credentials(
            token=tokens.get("access_token"),
            refresh_token=tokens.get("refresh_token"),
            token_uri=tokens.get("token_uri"),
            client_id=tokens.get("client_id"),
            client_secret=tokens.get("client_secret"),
            scopes=tokens.get("scopes") or SCOPES,
        )

        body = {
            "snippet": {
                "title": (title or "Untitled Short")[:YT_TITLE_MAX],
                "description": (description or "")[:YT_DESCRIPTION_MAX],
                "categoryId": "22",  # People & Blogs
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": False,
            },
        }
        media = MediaFileUpload(
            video_path, chunksize=-1, resumable=True, mimetype="video/mp4"
        )

        logger.info("Uploading %s to YouTube", video_path)
        try:
            youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
            request = youtube.videos().insert(
                part="snippet,status", body=body, media_body=media
            )
            response = None
            while response is None:
                _, response = request.next_chunk()
        except HttpError as exc:
            raise UploadError(f"YouTube upload failed: {exc}") from exc
        except Exception as exc:
            raise UploadError(f"Unexpected YouTube upload error: {exc}") from exc

        video_id = response.get("id")
        if not video_id:
            raise UploadError("YouTube did not return a video id")
        return {
            "platform": cls.platform,
            "video_id": video_id,
            "url": f"https://www.youtube.com/shorts/{video_id}",
        }
