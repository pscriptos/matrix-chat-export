"""Log of past exports, shown in the web interface."""

import json
from pathlib import Path
from typing import Callable

from app.storage import atomic_write

KEEP = 100  # exports


class ExportLog:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> list[dict]:
        """Newest first."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = []
        return [run for run in data if isinstance(run, dict)] if isinstance(data, list) else []

    def add(self, run: dict) -> None:
        self._save([run, *self.load()][:KEEP])

    def remove(self, unwanted: Callable[[dict], bool]) -> None:
        runs = self.load()
        kept = [run for run in runs if not unwanted(run)]
        if len(kept) < len(runs):
            self._save(kept)

    def _save(self, runs: list[dict]) -> None:
        atomic_write(self.path, [json.dumps(runs, ensure_ascii=False)])
