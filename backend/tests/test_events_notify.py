import asyncio

from backend.events import Events, State
from backend.notify import Notifier, fmt_chars, fmt_dur, job_stub, msg_stub


def test_state_persists(tmp_path):
    s = State(tmp_path / "state.json")
    s.data["x"] = 1
    s.save()
    assert State(tmp_path / "state.json").data == {"x": 1}


async def test_events_seq_persist_and_broadcast(tmp_path):
    ev = Events(tmp_path / "events.jsonl")
    q = ev.subscribe()
    a = ev.emit("state", state="idle")
    ev.publish({"type": "metrics", "x": 1})
    b = ev.emit("error", text="boom")
    assert (a["seq"], b["seq"]) == (1, 2) and a["type"] == "state" and a["ts"] > 0
    got = [q.get_nowait() for _ in range(3)]
    assert [g["type"] for g in got] == ["state", "metrics", "error"]
    ev.unsubscribe(q)
    ev2 = Events(tmp_path / "events.jsonl")
    assert [e["seq"] for e in ev2.since(0)] == [1, 2]  # metrics not persisted
    assert [e["seq"] for e in ev2.since(1)] == [2]
    assert ev2.emit("x")["seq"] == 3


def test_events_page_tail_before_types_and_opened(tmp_path):
    ev = Events(tmp_path / "events.jsonl")
    for i in range(1, 4):
        ev.emit("user_message", id=i, text=f"m{i}")
        ev.emit("state", state="idle")
    ev.emit("message_opened", id=2)
    size = ev.path.stat().st_size
    p = ev.page(None, 3, None)
    assert [e["seq"] for e in p["events"]] == [5, 6, 7] and p["more"]
    p = ev.page(5, 10, {"user_message"})
    assert [(e["id"], e["opened"]) for e in p["events"]] == [(1, False), (2, True)] and not p["more"]
    p = ev.page(6, 1, {"user_message", "state"})
    assert [e["seq"] for e in p["events"]] == [5] and p["more"] and p["events"][0]["opened"] is False
    assert ev.page(1, 5, None) == {"events": [], "more": False}
    assert ev.path.stat().st_size == size  # read-only


def test_notifier_delivers_once_across_restarts(tmp_path):
    st, ev = State(tmp_path / "s.json"), Events(tmp_path / "e.jsonl")
    pokes = []
    n = Notifier(tmp_path / "n.jsonl", st, ev, on_new=lambda: pokes.append(1))
    n.add("[notify] a")
    n.add("[notify] b")
    assert pokes == [1, 1]
    assert [e["text"] for e in ev.since(0) if e["type"] == "notification"] == ["[notify] a", "[notify] b"]
    assert n.has_pending()
    assert n.deliver() == ["[notify] a", "[notify] b"]
    assert n.deliver() == [] and not n.has_pending()
    n.add("[notify] c")
    n2 = Notifier(tmp_path / "n.jsonl", State(tmp_path / "s.json"), ev)
    assert n2.deliver() == ["[notify] c"]
    assert n2.add("[notify] d") == 4


def test_stub_formats():
    assert fmt_chars(34) == "34 chars" and fmt_chars(3400) == "3.4k chars"
    assert fmt_dur(45) == "45s" and fmt_dur(192) == "3m12s" and fmt_dur(7380) == "2h03m"
    assert msg_stub(12, 3400, 1) == "[notify] msg #12 from user · 3.4k chars · 1 attachment"
    assert msg_stub(1, 5, 2).endswith("· 2 attachments")
    assert job_stub(7, 0, 7380) == "[notify] job #7 finished · exit 0 · 2h03m · log .harness/jobs/7/out.log"


def _msg(root, i, text, files=()):
    from harness import write_json
    d = root / "inbox" / str(i)
    (d / "files").mkdir(parents=True)
    for name, size in files:
        (d / "files" / name).write_bytes(b"x" * size)
    write_json(d / "message.json", {"id": i, "text": text, "ts": 0, "attachments": [f[0] for f in files]})
    return d


def _focus(root, until):
    from harness import write_json
    write_json(root / "focus.json", {"until": until})


def _notifier(tmp_path):
    return Notifier(tmp_path / "notifications.jsonl", State(tmp_path / "s.json"), Events(tmp_path / "e.jsonl"))


def test_message_inlined_out_of_focus_and_marked_opened(tmp_path):
    import time
    d = _msg(tmp_path, 12, "check March", [("q1.csv", 48 * 1024), ("chart.png", 210 * 1024)])
    _msg(tmp_path, 13, "")
    n = _notifier(tmp_path)
    n.add(msg_stub(12, 11, 2), msg=12)
    n.add(job_stub(1, 0, 5))
    n.add(msg_stub(13, 0, 0), msg=13)
    out = n.deliver()
    assert out[0] == ("[msg #12 from user · 2 attachments]\ncheck March\nattachments: "
                      ".harness/inbox/12/files/q1.csv (48 KB), .harness/inbox/12/files/chart.png (210 KB)")
    assert out[1] == job_stub(1, 0, 5)
    assert out[2] == "[msg #13 from user · 0 attachments]"
    assert (d / "opened").exists()
    _focus(tmp_path, time.time() - 1)  # expired focus = normal
    _msg(tmp_path, 14, "hi")
    n.add(msg_stub(14, 2, 0), msg=14)
    assert n.deliver() == ["[msg #14 from user · 0 attachments]\nhi"]


def test_inline_text_capped(tmp_path):
    _msg(tmp_path, 1, "a" * 4000 + "b" * 9400)
    n = _notifier(tmp_path)
    n.add(msg_stub(1, 13400, 0), msg=1)
    body = n.deliver()[0].split("\n")
    assert body[1] == "a" * 4000 + "… 9.4k more chars · h.inbox[1].text"


def test_focus_stubs_then_end_requeues_unopened_once(tmp_path):
    import time
    for i in (1, 2):
        _msg(tmp_path, i, f"text {i}")
    _focus(tmp_path, time.time() + 600)
    n = _notifier(tmp_path)
    assert n.focus_until() > time.time()
    n.add(msg_stub(1, 6, 0), msg=1)
    n.add(msg_stub(2, 6, 0), msg=2)
    assert n.deliver() == [msg_stub(1, 6, 0), msg_stub(2, 6, 0)]
    assert not (tmp_path / "inbox" / "1" / "opened").exists()
    (tmp_path / "inbox" / "2" / "opened").touch()  # agent read #2 itself
    n.end_focus()
    assert not (tmp_path / "focus.json").exists()
    assert n.deliver() == ["[msg #1 from user · 0 attachments]\ntext 1"]
    n.end_focus()
    assert not n.has_pending()


def test_focus_expiry_seen_by_deliver_requeues(tmp_path):
    import time
    _msg(tmp_path, 1, "hello")
    _focus(tmp_path, time.time() + 600)
    n = _notifier(tmp_path)
    n.add(msg_stub(1, 5, 0), msg=1)
    assert n.deliver() == [msg_stub(1, 5, 0)]
    _focus(tmp_path, time.time() - 1)
    assert n.focus_until() is None and n.has_pending()  # expiry ends focus and re-queues
    assert n.deliver() == ["[msg #1 from user · 0 attachments]\nhello"]
    (tmp_path / "focus.json").unlink(missing_ok=True)
    _focus(tmp_path, time.time() + 600)
    n.add(msg_stub(1, 5, 0), msg=1)  # hypothetical second row, already opened
    n.deliver()
    (tmp_path / "focus.json").unlink()  # h.focus(0)
    assert n.focus_until() is None and not n.has_pending()


def test_missing_inbox_files_fall_back_to_stub(tmp_path):
    import time
    _msg(tmp_path, 1, "a", [("gone.csv", 10)])
    (tmp_path / "inbox" / "1" / "files" / "gone.csv").unlink()
    _msg(tmp_path, 2, "b")
    n = _notifier(tmp_path)
    n.add(msg_stub(1, 1, 1), msg=1)
    n.add(msg_stub(2, 1, 0), msg=2)
    assert n.deliver() == [msg_stub(1, 1, 1), "[msg #2 from user · 0 attachments]\nb"]
    assert not (tmp_path / "inbox" / "1" / "opened").exists()
    _focus(tmp_path, time.time() + 600)
    _msg(tmp_path, 3, "c")
    _msg(tmp_path, 4, "d")
    n.add(msg_stub(3, 1, 0), msg=3)
    n.add(msg_stub(4, 1, 0), msg=4)
    n.deliver()
    import shutil
    shutil.rmtree(tmp_path / "inbox" / "3")
    n.end_focus()
    assert n.deliver() == ["[msg #4 from user · 0 attachments]\nd"]


def test_inlined_message_shows_image_attachments(tmp_path):
    from PIL import Image
    hdir = tmp_path / ".harness"
    d = _msg(hdir, 3, "see", [("notes.txt", 5)])
    Image.new("RGB", (2000, 50)).save(d / "files/shot.png")
    m = (d / "message.json").read_text().replace('["notes.txt"]', '["notes.txt", "shot.png"]')
    (d / "message.json").write_text(m)
    n = _notifier(hdir)
    n.add(msg_stub(3, 3, 2), msg=3)
    lines = n.deliver()[0].split("\n")
    assert lines[2].startswith("attachments: .harness/inbox/3/files/notes.txt (5 B), .harness/inbox/3/files/shot.png")
    assert lines[3:] == ["[[IMAGE .harness/images/1.png]]"]


def test_events_page_annotates_agent_message_reply(tmp_path):
    ev = Events(tmp_path / "events.jsonl")
    ev.emit("agent_message", id=1, text="", files=[], html="<input name=a>")
    ev.emit("agent_message", id=2, text="", files=[], html="<input name=a>")
    ev.emit("user_message", id=5, text="a → x", attachments=[], reply_to=1, data={"a": "x"})
    r = ev.emit("message_replied", id=1, msg=5, data={"a": "x"})
    rows = ev.page(None, 10, {"agent_message"})["events"]
    assert rows[0]["reply"] == {"msg": 5, "data": {"a": "x"}, "ts": r["ts"]}
    assert "reply" not in rows[1]


def _reply(root, i, sid, text, data):
    from harness import write_json
    d = _msg(root, i, text)
    write_json(d / "message.json", {"id": i, "text": text, "ts": 0, "attachments": [], "reply_to": sid, "data": data})
    return d


def test_reply_stub_and_inline(tmp_path):
    import time
    from backend.notify import reply_stub
    assert reply_stub(31, 12, 3) == "[notify] msg #31 from user · reply to send #12 · 3 fields"
    assert reply_stub(31, 12, 1).endswith("· 1 field")
    _reply(tmp_path, 31, 12, "Size → M\nColor → red", {"size": "M", "color": "red"})
    n = _notifier(tmp_path)
    n.add(reply_stub(31, 12, 2), msg=31)
    assert n.deliver() == ["[msg #31 from user · reply to send #12]\nSize → M\nColor → red"]
    _reply(tmp_path, 32, 12, "x", {"a": 1})
    _focus(tmp_path, time.time() + 60)
    n.add(reply_stub(32, 12, 1), msg=32)
    assert n.deliver() == [reply_stub(32, 12, 1)]
    _focus(tmp_path, time.time() - 1)
    assert n.deliver() == ["[msg #32 from user · reply to send #12]\nx"]  # requeued with reply stub, then inlined
