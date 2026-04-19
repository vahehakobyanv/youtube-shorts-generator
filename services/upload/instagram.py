"""Instagram Reels uploader — scaffold.

Instagram's Graph API requires several things the rest of this app can't
provide out of the box:

  1. A Meta Business account + Instagram Professional (Business/Creator) account
     linked to a Facebook Page.
  2. The finished video must be reachable via a *public* HTTPS URL. The Graph
     API's /{ig-user-id}/media endpoint takes `video_url`, not a file upload,
     so the generated short has to be pushed to S3 / GCS / a CDN first.
  3. App review for the `instagram_content_publish` permission before it can
     post on behalf of real users.
  4. OAuth via Facebook Login (not Google).

Leave this class in place so the registry dispatch works end-to-end; each
method raises a clear UploadError until the above is wired up.
"""

from .base import UploadError, Uploader


class InstagramUploader(Uploader):
    platform = "instagram"

    _MSG = (
        "Instagram Reels upload is not yet enabled. Requires a Meta Business "
        "account, public video hosting, and Graph API app review."
    )

    @classmethod
    def authorize_url(cls, state: str) -> str:
        raise UploadError(cls._MSG)

    @classmethod
    def handle_callback(cls, code: str) -> dict:
        raise UploadError(cls._MSG)

    @classmethod
    def upload(
        cls,
        tokens: dict,
        video_path: str,
        *,
        title: str,
        description: str,
    ) -> dict:
        raise UploadError(cls._MSG)
