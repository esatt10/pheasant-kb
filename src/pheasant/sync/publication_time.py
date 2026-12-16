"""Convert publication timestamps from connector records."""

from __future__ import annotations


def _published_timestamp(value: object) -> float | None:
    """A publication record's ISO-8601 instant as a unix timestamp, or None."""

    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
