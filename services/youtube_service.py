import logging
import uuid
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

logger = logging.getLogger(__name__)

DOWNLOAD_DIR = Path("temp")


class YouTubeDownloadError(Exception):
    """Raised when a YouTube video cannot be downloaded."""


def download_video(url: str) -> str:
    if not url or not url.strip():
        raise YouTubeDownloadError("YouTube URL must not be empty")

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    file_id = uuid.uuid4().hex
    output_template = str(DOWNLOAD_DIR / f"{file_id}.%(ext)s")

    ydl_opts = {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "outtmpl": output_template,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "restrictfilenames": True,
    }

    logger.info("Downloading video from %s", url)
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            file_path = Path(ydl.prepare_filename(info)).with_suffix(".mp4")
    except DownloadError as exc:
        logger.exception("yt-dlp failed to download %s", url)
        raise YouTubeDownloadError(f"Failed to download video: {exc}") from exc
    except Exception as exc:
        logger.exception("Unexpected error while downloading %s", url)
        raise YouTubeDownloadError(f"Unexpected download error: {exc}") from exc

    if not file_path.exists():
        raise YouTubeDownloadError(
            f"Download finished but output file was not found: {file_path}"
        )

    logger.info("Downloaded to %s", file_path.name)
    return str(file_path.resolve())
