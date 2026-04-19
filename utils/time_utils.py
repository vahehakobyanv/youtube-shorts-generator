from datetime import datetime


def parse_hhmmss(value: str) -> int:
    """Parse an HH:MM:SS string into total seconds."""
    t = datetime.strptime(value, "%H:%M:%S")
    return t.hour * 3600 + t.minute * 60 + t.second


def format_hhmmss(seconds: int) -> str:
    """Format a non-negative integer number of seconds as HH:MM:SS."""
    if seconds < 0:
        raise ValueError("seconds must be non-negative")
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
