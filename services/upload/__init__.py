from .base import UploadError, Uploader
from .instagram import InstagramUploader
from .youtube import YouTubeUploader

UPLOADERS: dict[str, type[Uploader]] = {
    YouTubeUploader.platform: YouTubeUploader,
    InstagramUploader.platform: InstagramUploader,
}


def get_uploader(platform: str) -> type[Uploader]:
    uploader = UPLOADERS.get(platform)
    if uploader is None:
        raise UploadError(
            f"Unknown platform '{platform}'. Supported: {', '.join(UPLOADERS)}"
        )
    return uploader


__all__ = ["UPLOADERS", "UploadError", "Uploader", "get_uploader"]
