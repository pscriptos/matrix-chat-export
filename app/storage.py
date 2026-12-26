"""Exports on disk. Every access by name goes through Storage.room_dir()."""

import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Iterator

_NAME = re.compile(r"[^/\\:\0]{1,255}")


class InvalidName(ValueError):
    pass


class CorruptExport(Exception):
    pass


def atomic_write(path: Path, chunks) -> None:
    """Write text so that the old file survives any error."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            for chunk in chunks:
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class _ZipBuffer:
    """Write-only, unseekable target so that zipfile can be streamed."""

    def __init__(self):
        self._chunks: list[bytes] = []

    def write(self, data) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def take(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


class Storage:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def room_dir(self, name: str) -> Path:
        if not _NAME.fullmatch(name) or name in (".", ".."):
            raise InvalidName(name)
        root = self.root.resolve()
        path = (root / name).resolve()
        if path.parent != root:
            raise InvalidName(name)
        return path

    @staticmethod
    def name_for_room(room_id: str) -> str:
        return re.sub(r"[/\\\0]", "_", room_id.replace("!", "").replace(":", "_").replace(".", "_"))

    def create(self, name: str) -> Path:
        path = self.room_dir(name)
        (path / "media").mkdir(parents=True, exist_ok=True)
        return path

    def delete(self, name: str) -> bool:
        path = self.room_dir(name)
        if not path.is_dir():
            return False
        shutil.rmtree(path)
        return True

    # --- events and state ---

    @staticmethod
    def load_events(room_dir: Path) -> list[dict]:
        path = room_dir / "events.jsonl"
        if not path.exists():
            return []
        events = []
        # Iterating the file splits on newlines only. str.splitlines() would also
        # split on U+2028 and similar characters inside of messages.
        with open(path, encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError as e:
                    raise CorruptExport(f"{path.name}, Zeile {number} ist beschädigt") from e
                if not isinstance(event, dict):
                    raise CorruptExport(f"{path.name}, Zeile {number} ist beschädigt")
                events.append(event)
        return events

    @staticmethod
    def save_events(room_dir: Path, events: list[dict]) -> None:
        atomic_write(room_dir / "events.jsonl",
                     (json.dumps(e, ensure_ascii=False) + "\n" for e in events))

    @staticmethod
    def load_state(room_dir: Path) -> dict:
        try:
            state = json.loads((room_dir / ".state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    @staticmethod
    def save_state(room_dir: Path, state: dict) -> None:
        atomic_write(room_dir / ".state.json", [json.dumps(state, indent=2, ensure_ascii=False)])

    # --- listing and download ---

    def list_exports(self) -> list[dict]:
        exports = []
        for d in sorted(self.root.iterdir()):
            if not d.is_dir() or not (d / "chat.html").exists():
                continue
            state = self.load_state(d)
            exports.append({
                "dir_name": d.name,
                "room_id": state.get("room_id", d.name),
                "room_name": state.get("room_name", d.name),
                "last_export": state.get("last_export"),
                "total_events": state.get("total_events", 0),
                "total_media": state.get("total_media", 0),
                "complete": state.get("history_complete"),
                "size": sum(p.stat().st_size for p in d.rglob("*") if p.is_file()),
            })
        return exports

    def zip_stream(self, name: str) -> Iterator[bytes]:
        path = self.room_dir(name)
        if not (path / "chat.html").exists():
            raise FileNotFoundError(name)
        return self._zip_chunks(path)

    @staticmethod
    def _zip_chunks(path: Path) -> Iterator[bytes]:
        files = [(path / "chat.html", "chat.html", zipfile.ZIP_DEFLATED)]
        media = path / "media"
        if media.is_dir():
            files += [(p, f"media/{p.name}", zipfile.ZIP_STORED)
                      for p in sorted(media.iterdir()) if p.is_file() and p.suffix != ".part"]
        buffer = _ZipBuffer()
        with zipfile.ZipFile(buffer, "w") as zf:
            for source, arcname, method in files:
                info = zipfile.ZipInfo.from_file(source, arcname)
                info.compress_type = method
                with open(source, "rb") as src, zf.open(info, "w", force_zip64=True) as dst:
                    while chunk := src.read(1 << 20):
                        dst.write(chunk)
                        yield buffer.take()
        yield buffer.take()
