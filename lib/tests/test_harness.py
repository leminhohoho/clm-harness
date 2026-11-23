import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import harness as h


@pytest.fixture
def hdir(tmp_path, monkeypatch):
    d = tmp_path / ".harness"
    d.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DIR", str(d))
    return d


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def make_msg(hdir, i, text, files=()):
    d = hdir / "inbox" / str(i)
    (d / "files").mkdir(parents=True)
    for name in files:
        (d / "files" / name).write_text("x")
    (d / "message.json").write_text(json.dumps({"id": i, "text": text, "ts": 1.0, "attachments": list(files)}))


def test_inbox_access_opens_message(hdir):
    make_msg(hdir, 1, "hello", ["a.csv"])
    make_msg(hdir, 2, "world")
    assert h.inbox.unopened() == [1, 2]
    m = h.inbox[1]
    assert (m.text, m.ts) == ("hello", 1.0)
    assert m.attachments == [hdir / "inbox/1/files/a.csv"]
    assert (hdir / "inbox/1/opened").exists()
    assert h.inbox.unopened() == [2]


def test_inbox_missing_message_raises(hdir):
    with pytest.raises(KeyError):
        h.inbox[9]


def test_send_appends_with_unique_ids(hdir):
    ids = []
    threads = [threading.Thread(target=lambda: ids.append(h.send("hi"))) for _ in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(ids) == list(range(1, 21))
    rows = [json.loads(l) for l in (hdir / "outbox.jsonl").read_text().splitlines()]
    assert rows[0]["text"] == "hi" and rows[0]["files"] == []


def test_send_copies_files_at_send_time(hdir, tmp_path):
    (tmp_path / "plot.png").write_bytes(b"png")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub/t.csv").write_text("1,2")
    sid = h.send("see", files=["plot.png", tmp_path / "sub/t.csv"])
    (tmp_path / "plot.png").write_bytes(b"changed")
    assert (hdir / f"outbox/{sid}/plot.png").read_bytes() == b"png"
    assert (hdir / f"outbox/{sid}/t.csv").read_text() == "1,2"
    row = json.loads((hdir / "outbox.jsonl").read_text())
    assert row["id"] == sid and row["text"] == "see"
    assert row["files"] == [{"name": "plot.png", "size": 3}, {"name": "t.csv", "size": 3}]


@pytest.mark.parametrize("files, err", [(["missing.png"], FileNotFoundError), (["sub"], IsADirectoryError),
                                        (["a.txt", "sub/a.txt"], ValueError)])
def test_send_rejects_bad_files_before_writing(hdir, tmp_path, files, err):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "sub/a.txt").write_text("y")
    with pytest.raises(err):
        h.send("x", files=files)
    assert not (hdir / "outbox.jsonl").exists() or not (hdir / "outbox.jsonl").read_text()
    assert not (hdir / "outbox").exists()


def test_spawn_runs_in_cwd_and_records_exit(hdir, tmp_path):
    jid = h.spawn("pwd; echo err >&2; exit 3")
    jd = hdir / "jobs" / str(jid)
    assert wait_for(lambda: (jd / "exit").exists())
    assert (jd / "exit").read_text().strip() == "3"
    out = (jd / "out.log").read_text()
    assert str(tmp_path.resolve()) in out and "err" in out
    meta = json.loads((jd / "meta.json").read_text())
    assert meta["cmd"].startswith("pwd") and meta["kind"] == "spawn" and meta["status"] == "running" and meta["pid"] > 0
    assert h.spawn("true") == jid + 1


def test_kill_stops_job_group(hdir):
    jid = h.spawn("sleep 30 & sleep 30")
    pid = h.jobs[-1]["pid"]
    h.kill(jid)
    assert wait_for(lambda: not _alive(pid))
    assert h.jobs[-1]["status"] == "killed"


def _alive(pid):
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # zombie counts as dead
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        import subprocess
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(st) and not st.startswith("Z")


class FakeLLM(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions"
        assert self.headers["Authorization"] == "Bearer k"
        assert not self.headers["User-Agent"].startswith("Python-urllib")  # blocked by Cloudflare (1010)
        prompt = body["messages"][0]["content"]
        out = {
            "choices": [{"message": {"role": "assistant", "content": f"{body['model']}:{prompt.upper()}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 4}},
        }
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def llm_env(hdir, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakeLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("SUB_MODEL", "sub")
    yield
    srv.shutdown()


def test_llm_single_and_list_log_usage(hdir, llm_env):
    assert h.llm("hi") == "sub:HI"
    assert h.llm(["a", "b", "c"]) == ["sub:A", "sub:B", "sub:C"]
    rows = [json.loads(l) for l in (hdir / "usage.jsonl").read_text().splitlines()]
    assert len(rows) == 4
    assert rows[0]["model"] == "sub" and (rows[0]["in"], rows[0]["out"], rows[0]["cached"]) == (10, 2, 4)
    assert rows[0]["latency"] >= 0


def test_focus_writes_and_removes_file(hdir):
    t = time.time()
    until = h.focus(25)
    assert abs(until - (t + 1500)) < 5
    assert json.loads((hdir / "focus.json").read_text()) == {"until": until}
    assert h.focus(30) > until  # extends
    assert h.focus(0) is None and not (hdir / "focus.json").exists()
    h.focus(0)  # no-op when not focused


def test_idle_flags_the_current_run(hdir, monkeypatch):
    (hdir / "runs").mkdir()
    monkeypatch.setenv("HARNESS_RUN", "7")
    h.idle()
    h.idle()  # repeat is harmless
    assert (hdir / "runs/7.idle").exists()


def test_idle_outside_a_run_raises(hdir, monkeypatch):
    monkeypatch.delenv("HARNESS_RUN", raising=False)
    with pytest.raises(RuntimeError):
        h.idle()


# --- triggers --------------------------------------------------------------

def _spec(hdir, i):
    return json.loads((hdir / "triggers" / str(i) / "spec.json").read_text())


def test_at_accepts_durations_and_iso(hdir):
    t = time.time()
    a = h.at("1h30m", "check loss")
    s = _spec(hdir, a)
    assert s["kind"] == "at" and s["note"] == "check loss" and abs(s["at"] - (t + 5400)) < 5
    b = h.at("2099-01-01T09:00+07:00", "later")
    assert b == a + 1 and _spec(hdir, b)["at"] == 4070916000


def test_trigger_parse_errors(hdir):
    for bad in ["", "5", "1x", "1h 30m", "-5m"]:
        with pytest.raises(ValueError):
            h.at(bad, "n")
    with pytest.raises(ValueError):
        h.at("2099-01-01T09:00", "naive")
    with pytest.raises(ValueError):
        h.at("2000-01-01T09:00+00:00", "past")
    with pytest.raises(ValueError):
        h.when("true", "n", every="0s")
    assert not (hdir / "triggers").exists() or not any((hdir / "triggers").iterdir())


def test_every_and_when_specs(hdir):
    t = time.time()
    e = h.every("1d", "daily", start="2099-01-01T09:00+00:00")
    assert {k: _spec(hdir, e)[k] for k in ("kind", "interval", "start")} == {"kind": "every", "interval": 86400, "start": 4070941200}
    e2 = h.every("5m", "poll")
    assert abs(_spec(hdir, e2)["start"] - (t + 300)) < 5
    w = h.when("test -f x", "ready", timeout="2d")
    s = _spec(hdir, w)
    assert s["cmd"] == "test -f x" and s["interval"] == 300 and abs(s["deadline"] - (t + 172800)) < 5
    assert _spec(hdir, h.when("true", "n", every="10s"))["deadline"] is None


def test_triggers_list_and_cancel(hdir):
    a = h.at("1h", "one")
    b = h.every("5m", "two")
    (hdir / "triggers" / "junk").mkdir()
    (hdir / "triggers" / "9").mkdir()
    (hdir / "triggers" / "9" / "spec.json").write_text("{broken")
    ts = h.triggers
    assert [t["id"] for t in ts] == [a, b] and ts[0]["status"] == "active" and ts[0]["fires"] == 0
    h.cancel(a)
    assert (hdir / "triggers" / str(a) / "cancelled").exists()
    assert h.triggers[0]["status"] == "cancelled"
    with pytest.raises(KeyError):
        h.cancel(99)


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
JPG = b"\xff\xd8\xff\xe0" + b"\0" * 20


def test_look_copies_numbers_and_prints_markers(hdir, tmp_path, capsys):
    (tmp_path / "a.png").write_bytes(PNG)
    (tmp_path / "b.jpeg").write_bytes(JPG)
    h.look("a.png")
    h.look(["b.jpeg", tmp_path / "a.png"])
    assert capsys.readouterr().out.splitlines() == [
        "[[IMAGE .harness/images/1.png]]", "[[IMAGE .harness/images/2.jpg]]", "[[IMAGE .harness/images/3.png]]"]
    (tmp_path / "a.png").write_bytes(JPG)  # editing the original changes nothing in context
    assert (hdir / "images/1.png").read_bytes() == PNG


def test_look_rejects_non_images(hdir, tmp_path):
    (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(ValueError, match="PNG"):
        h.look("doc.pdf")
    assert not list((hdir / "images").glob("*")) if (hdir / "images").exists() else True


def test_send_html_row_and_cap(hdir):
    sid = h.send(html="<p>pick</p>")
    row = json.loads((hdir / "outbox.jsonl").read_text().splitlines()[0])
    assert sid == 1 and row["html"] == "<p>pick</p>" and row["text"] == ""
    h.send("x")
    assert "html" not in json.loads((hdir / "outbox.jsonl").read_text().splitlines()[1])
    with pytest.raises(ValueError):
        h.send(html="x" * (100 * 1024 + 1))
    with pytest.raises(ValueError):
        h.send()
    assert len((hdir / "outbox.jsonl").read_text().splitlines()) == 2


def test_inbox_reply_data(hdir):
    make_msg(hdir, 1, "plain")
    make_msg(hdir, 2, "Size → M")
    p = hdir / "inbox/2/message.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "reply_to": 7, "data": {"size": "M", "n": 3}}))
    assert (h.inbox[1].reply_to, h.inbox[1].data) == (None, None)
    assert (h.inbox[2].reply_to, h.inbox[2].data) == (7, {"size": "M", "n": 3})


@pytest.fixture
def ports_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PUBLIC_HOST", "box.ts.net")
    monkeypatch.setenv("PORTS", "9000-9002")

    def as_profile(name):
        d = tmp_path / name / ".harness"
        d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("HARNESS_DIR", str(d))
    return as_profile


def test_port_leases_lowest_free_and_reuses_name(ports_env):
    ports_env("a")
    assert h.port("dash") == (9000, "https://box.ts.net:9000/")
    assert h.port("api") == (9001, "https://box.ts.net:9001/")
    assert h.port("dash")[0] == 9000
    assert {(p["port"], p["name"]) for p in h.ports} == {(9000, "dash"), (9001, "api")}
    h.release("dash")
    assert h.port("new")[0] == 9000


def test_ports_isolated_across_profiles_and_exhaustion_lists_holders(ports_env):
    ports_env("a")
    h.port("dash")
    ports_env("b")
    assert h.port("dash")[0] == 9001  # same name, other profile: different port
    h.port("x")
    assert [p["name"] for p in h.ports] == ["dash", "x"]
    h.release("nope")  # releasing an unknown name is harmless
    with pytest.raises(RuntimeError, match="9000.*a.*dash"):
        h.port("y")
    ports_env("a")
    h.release("dash")
    ports_env("b")
    assert h.port("y")[0] == 9000


def test_port_without_public_host_raises(ports_env, monkeypatch):
    ports_env("a")
    monkeypatch.delenv("PUBLIC_HOST")
    with pytest.raises(RuntimeError, match="PUBLIC_HOST"):
        h.port("dash")
