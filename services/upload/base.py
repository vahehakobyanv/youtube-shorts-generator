from abc import ABC, abstractmethod


class UploadError(Exception):
    """Raised by platform uploaders on auth, upload, or config failure."""


class Uploader(ABC):
    """Common interface for every social-platform uploader.

    Each platform gets its own subclass in this package. The registry in
    `services.upload.__init__` maps the `platform` string to the class.
    """

    platform: str = ""

    @classmethod
    @abstractmethod
    def authorize_url(cls, state: str) -> str:
        """Return the URL the user must visit to grant OAuth consent."""

    @classmethod
    @abstractmethod
    def handle_callback(cls, code: str) -> dict:
        """Exchange an OAuth authorization code for tokens. Returns a dict
        that will be stored and later passed back to `upload`."""

    @classmethod
    @abstractmethod
    def upload(
        cls,
        tokens: dict,
        video_path: str,
        *,
        title: str,
        description: str,
    ) -> dict:
        """Upload the video file. Returns `{platform, video_id, url, ...}`."""
