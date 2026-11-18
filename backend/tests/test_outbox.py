from backend.events import State, tail
from backend.outbox import Outbox


def test_tail_consumes_only_complete_lines(tmp_path):
    p, st = tmp_path / "x.jsonl", State(tmp_path / "s.json")
    assert tail(p, st, "pos") == []
    p.write_text('{"ts": 1}\n{"ts": 2}\n{"ts"')
    assert tail(p, st, "pos") == [{"ts": 1}, {"ts": 2}]
    assert tail(p, st, "pos") == []
    with open(p, "a") as f:
        f.write(': 3}\n')
    assert tail(p, State(tmp_path / "s.json"), "pos") == [{"ts": 3}]


def test_tail_survives_rewritten_file(tmp_path):
    p, st = tmp_path / "x.jsonl", State(tmp_path / "s.json")
    p.write_text('{"ts": 1, "t": "long original"}\n{"ts": 2, "t": "long original"}\n')
    assert len(tail(p, st, "x")) == 2
    p.write_text('{"ts": 1, "t": "cut"}\n{"ts": 2, "t": "cut"}\n{"ts": 3, "t": "new"}\n')  # shorter
    assert tail(p, st, "x") == [{"ts": 3, "t": "new"}]
    with open(p, "a") as f:
        f.write('{"ts": 4, "t": "next"}\n')
    assert tail(p, st, "x") == [{"ts": 4, "t": "next"}]


def ob(parts):
    return Outbox(parts.hdir, parts.state, parts.events)


def test_send_emits_agent_message_with_files_once(parts, monkeypatch):
    import harness
    monkeypatch.chdir(parts.agent)
    (parts.agent / "plot.png").write_bytes(b"png")
    harness.send("**hi**")
    harness.send("chart", files=["plot.png"])
    ob(parts).poll()
    ob(parts).poll()
    msgs = [{k: m[k] for k in ("id", "text", "files")} for m in parts.of("agent_message")]
    assert msgs == [{"id": 1, "text": "**hi**", "files": []},
                    {"id": 2, "text": "chart", "files": [{"name": "plot.png", "size": 3}]}]


def test_html_passes_through(parts, monkeypatch):
    import harness
    monkeypatch.chdir(parts.agent)
    harness.send(html="<p>hi</p>")
    harness.send("plain")
    ob(parts).poll()
    assert [m.get("html") for m in parts.of("agent_message")] == ["<p>hi</p>", None]
