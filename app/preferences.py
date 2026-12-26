"""Settings the user changes in the web interface."""

import json
from pathlib import Path

from app.storage import atomic_write


class Preferences:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return self._clean(data if isinstance(data, dict) else {})

    def update(self, changes: dict) -> dict:
        data = self._clean(self.load() | changes)
        atomic_write(self.path, [json.dumps(data, indent=2)])
        return data

    @staticmethod
    def _clean(data: dict) -> dict:
        favorites, days = data.get("favorites"), data.get("media_days")
        return {
            "favorites": [f for f in favorites if isinstance(f, str)] if isinstance(favorites, list) else [],
            # After how many days the Matrix server deletes media, 0: not specified
            "media_days": days if type(days) is int and 0 <= days <= 36500 else 0,
        }
