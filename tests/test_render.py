import json
import re
from zoneinfo import ZoneInfo

from app.render import preprocess, render_html, script_hash

TZ = ZoneInfo("Europe/Berlin")
ME = "@ich:example.org"


def msg(body="Hallo", ts=1_751_412_600_000, sender="@anna:example.org", **content):
    return {"type": "m.room.message", "event_id": "$1", "sender": sender, "origin_server_ts": ts,
            "content": {"msgtype": "m.text", "body": body, **content}}


def member(uid, name, membership="join", ts=1):
    return {"type": "m.room.member", "state_key": uid, "sender": uid, "event_id": f"${uid}{ts}",
            "origin_server_ts": ts, "content": {"membership": membership, "displayname": name}}


def render(events, media=None):
    return render_html(events, media or {}, ME, "Testraum", TZ)


def test_local_time_and_german_date():
    # 2025-07-01 23:30 UTC is 01:30 on July 2nd in Berlin
    out = preprocess([msg()], {}, ME, TZ)
    assert out[0] == {"t": "date", "text": "Mittwoch, 2. Juli 2025"}
    assert out[1]["ts"] == "01:30"


def test_dangerous_html_is_removed_but_formatting_stays():
    fb = ('<b>fett</b><img src=x onerror=alert(1)><script>alert(2)</script>'
          '<a href="javascript:alert(3)">x</a><a href="https://example.org">ok</a>'
          '<span data-mx-spoiler>geheim</span><p style="position:fixed">p</p>')
    out = preprocess([msg(formatted_body=fb)], {}, ME, TZ)[1]["fb"]
    assert "<b>fett</b>" in out and 'href="https://example.org"' in out
    for bad in ("onerror", "<img", "<script", "alert(2)", "javascript:", "style="):
        assert bad not in out


def test_data_cannot_break_out_of_script_block():
    html = render([msg(body="</script><script>alert(1)</script><!--")])
    data = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S).group(1)
    assert "<" not in data
    assert json.loads(data)["messages"][1]["b"].startswith("</script>")


def test_no_inline_handlers_and_hash_matches():
    import base64, hashlib
    html = render([msg()])
    assert not re.search(r'\son\w+=', html)
    code = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert len(code) == 1
    assert script_hash() == base64.b64encode(hashlib.sha256(code[0].encode()).digest()).decode()


def test_names_of_departed_members_come_from_events():
    evs = [member("@anna:example.org", "Anna"), member("@anna:example.org", None, "leave", 2), msg()]
    assert preprocess(evs, {}, ME, TZ)[-1]["n"] == "Anna"


def test_malformed_events_do_not_crash():
    evs = [{"type": "m.room.message"}, {"type": "m.room.message", "content": None, "origin_server_ts": "x"},
           msg(body=None), msg(body={"a": 1}), msg(formatted_body=7), msg(info=None, msgtype="m.file"),
           {"type": "m.room.member", "content": {"membership": "join"}, "unsigned": None}]
    render(evs)


def test_empty_room():
    assert "Testraum" in render([])


def test_room_name_with_placeholder_text():
    assert "__DATA__" in render([msg(body="__DATA__")])


def test_render_version_follows_the_template():
    # Stored pages contain the script, the CSP hash is computed from the template.
    from app.render import RENDER_VERSION
    assert script_hash()[:8] in RENDER_VERSION


def test_captions_and_sizes_of_media():
    info = {"w": 800, "h": 600}
    plain = msg("IMG.jpg", msgtype="m.image", filename="IMG.jpg", info=info)
    caption = msg("Am See", msgtype="m.image", filename="IMG.jpg", info={"w": "8", "h": 0})
    a, b = preprocess([plain, caption], {}, ME, TZ)[1:]
    assert "cap" not in a and (a["w"], a["h"]) == (800, 600)
    assert b["cap"] and b["b"] == "Am See" and b["file"] == "IMG.jpg" and "w" not in b


def test_type_of_files_without_ending(tmp_path):
    from app.media import sniff_type
    f = tmp_path / "x"
    for data, kind in ((b"\xff\xd8\xff\xe0", "image/jpeg"), (b"OggS123", "audio/ogg"), (b"\0\0\0 ftypisom", "video/mp4"),
                       (b"<html><script>", None), (b"<svg onload=x>", None), (b"", None)):
        f.write_bytes(data)
        assert sniff_type(f) == kind
