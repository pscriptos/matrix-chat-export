import io
import json
import zipfile

import pytest

from app.media import media_map, media_name, media_ref
from app.storage import CorruptExport, InvalidName, Storage


@pytest.fixture
def storage(tmp_path):
    exports = tmp_path / "exports"
    exports.mkdir()
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "secret").write_text("x")
    return Storage(exports)


def make_export(storage, name="room_example_org"):
    d = storage.create(name)
    (d / "chat.html").write_text("<html></html>", encoding="utf-8")
    (d / "media" / "a.jpg").write_bytes(b"\xff" * 300_000)
    storage.save_events(d, [{"event_id": "$1", "origin_server_ts": 1}])
    storage.save_state(d, {"room_id": "!room:example.org", "room_name": "Testraum"})
    return d


@pytest.mark.parametrize("name", ["..", ".", "", "a/b", "a\\b", "../store", "/etc", "C:", "a\0b"])
def test_unsafe_names_are_rejected(storage, tmp_path, name):
    with pytest.raises(InvalidName):
        storage.room_dir(name)
    with pytest.raises(InvalidName):
        storage.delete(name)
    assert (tmp_path / "store" / "secret").exists()
    assert storage.root.exists()


def test_delete_removes_only_the_named_export(storage):
    a, b = make_export(storage, "a"), make_export(storage, "b")
    assert storage.delete("a") is True
    assert not a.exists() and b.exists()
    assert storage.delete("a") is False


def test_events_roundtrip_keeps_unicode_and_line_separators(storage):
    d = storage.create("a")
    events = [{"event_id": "$1", "content": {"body": "Grüße\u2028weiter\u0085 🎉"}}]
    storage.save_events(d, events)
    assert storage.load_events(d) == events


def test_corrupt_events_raise_and_leave_file_untouched(storage):
    d = storage.create("a")
    raw = '{"event_id": "$1"}\n{kaputt\n'
    (d / "events.jsonl").write_text(raw, encoding="utf-8")
    with pytest.raises(CorruptExport):
        storage.load_events(d)
    assert (d / "events.jsonl").read_text(encoding="utf-8") == raw


def test_failed_write_keeps_old_events(storage):
    d = storage.create("a")
    storage.save_events(d, [{"event_id": "$1"}])
    with pytest.raises(TypeError):
        storage.save_events(d, [{"event_id": "$2"}, {"bad": object()}])
    assert storage.load_events(d) == [{"event_id": "$1"}]
    assert [p.name for p in d.iterdir() if p.name.endswith(".tmp")] == []


def test_zip_contains_only_chat_and_media(storage):
    d = make_export(storage)
    (d / "export.zip").write_bytes(b"alt")
    data = b"".join(storage.zip_stream(d.name))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert sorted(zf.namelist()) == ["chat.html", "media/a.jpg"]
        assert zf.testzip() is None
        assert len(zf.read("media/a.jpg")) == 300_000


def test_list_exports_reports_state_and_size(storage):
    make_export(storage)
    [name] = storage.names()
    ex = storage.describe(name)
    assert ex["room_name"] == "Testraum"
    assert ex["dir_name"] == "room_example_org"
    assert storage.size(storage.room_dir(name)) >= 300_000


@pytest.mark.parametrize("mxc,expected", [
    ("mxc://example.org/AbC_-9", "AbC_-9.jpg"),
    ("https://example.org/x", None),
    ("mxc://example.org", None),
    ("mxc://example.org/", None),
    (None, None),
    (5, None),
])
def test_media_name(mxc, expected):
    assert media_name(mxc, "image/jpeg") == expected


@pytest.mark.parametrize("mid", ["../../store/x", "..", "a/b", 'x" onerror="alert(1)', "a" * 400])
def test_media_name_hashes_unsafe_ids(mid):
    name = media_name(f"mxc://example.org/{mid}", "image/png")
    assert name.endswith(".png") and name.removesuffix(".png").isalnum() and len(name) < 100


def test_media_ref_survives_malformed_content():
    for content in (None, [], {"file": None}, {"file": "x"}, {"url": 5}, {"info": None, "url": "mxc://a/b"}):
        media_ref({"type": "m.room.message", "content": content})


def test_media_map_only_lists_existing_files(tmp_path):
    (tmp_path / "one.png").write_bytes(b"x")
    def ev(i, m):
        return {"event_id": i, "type": "m.room.message",
                "content": {"url": f"mxc://example.org/{m}", "info": {"mimetype": "image/png"}}}
    assert media_map([ev("$1", "one"), ev("$2", "two")], tmp_path) == {"$1": "one.png"}
