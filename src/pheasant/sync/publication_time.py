from __future__ import annotations


def _published_timestamp(value: object) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
