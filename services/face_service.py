import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Sampling cadence: check N evenly-spaced frames across the clip. More samples
# = steadier tracking for a stationary subject, more cost for fast-cut footage.
DEFAULT_SAMPLE_COUNT = 8
# Minimum face dimension (px) to accept — filters out background noise.
MIN_FACE_PX = 60
# EMA smoothing between the sample median and a neutral center. Pulls the
# result away from outliers when confidence is low.
CONFIDENCE_THRESHOLD = 0.5


def _import_cv2() -> Any:
    """Lazy import — OpenCV is optional; fall back to center crop if missing."""
    try:
        import cv2  # noqa: WPS433
        return cv2
    except ImportError:
        return None


def detect_face_center(
    video_path: str, samples: int = DEFAULT_SAMPLE_COUNT
) -> tuple[float, float] | None:
    """Sample frames across the clip, detect the largest face in each, and
    return the **median** normalized (x, y) center in source coordinates
    (0..1). Returns None if no face is detected in any sample.
    """
    cv2 = _import_cv2()
    if cv2 is None:
        logger.info("OpenCV not installed; skipping face detection")
        return None

    source = Path(video_path)
    if not source.is_file():
        return None

    cascade_file = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    if not cascade_file.is_file():
        logger.warning("Haar cascade not found at %s", cascade_file)
        return None

    classifier = cv2.CascadeClassifier(str(cascade_file))
    cap = cv2.VideoCapture(str(source))
    if not cap.isOpened():
        return None

    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if total <= 0 or width <= 0 or height <= 0:
            return None

        step = max(1, total // max(1, samples))
        centers: list[tuple[float, float]] = []
        for i in range(samples):
            frame_idx = min(total - 1, i * step)
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
            ok, frame = cap.read()
            if not ok:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = classifier.detectMultiScale(
                gray,
                scaleFactor=1.2,
                minNeighbors=5,
                minSize=(MIN_FACE_PX, MIN_FACE_PX),
            )
            if len(faces) == 0:
                continue
            x, y, w, h = max(faces, key=lambda f: int(f[2]) * int(f[3]))
            centers.append(((x + w / 2) / width, (y + h / 2) / height))
    finally:
        cap.release()

    if not centers:
        logger.info("No face detected across %d samples", samples)
        return None

    # Median is robust to occasional mis-detections (hands, logos, etc.).
    xs = sorted(c[0] for c in centers)
    ys = sorted(c[1] for c in centers)
    mid = len(centers) // 2
    if len(centers) % 2 == 0:
        cx = (xs[mid - 1] + xs[mid]) / 2
        cy = (ys[mid - 1] + ys[mid]) / 2
    else:
        cx, cy = xs[mid], ys[mid]

    # Low-confidence pull toward center if too few detections.
    confidence = len(centers) / samples
    if confidence < CONFIDENCE_THRESHOLD:
        cx = 0.5 * (1 - confidence) + cx * confidence
        cy = 0.5 * (1 - confidence) + cy * confidence

    logger.info(
        "Face center detected at (%.2f, %.2f) from %d/%d samples",
        cx, cy, len(centers), samples,
    )
    return (max(0.0, min(1.0, cx)), max(0.0, min(1.0, cy)))
