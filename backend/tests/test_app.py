import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import harness
from backend.app import create_app
from test_loop import IDLE, FakeModel, say


def wait(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEFAULT_MODEL", "m")
    monkeypatch.setenv("PRICES", '{"m": {"in": 1, "out": 1, "cached": 1}}')
    monkeypatch.setenv("CONTEXT_BUDGET", "5000")
    return tmp_path / "data"


def client(data, *script):
    return TestClient(create_app(data, lambda model_id, effort: FakeModel(*script)))


def events(agent, type=None):
    p = agent / ".harness/events.jsonl"
    rows = [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []
    return [r for r in rows if type is None or r["type"] == type]


def test_message_flow_and_ws_backlog(data):
    with client(data, say(IDLE)) as c:
        assert c.post("/api/profiles", json={"name": "a"}).json() == {"name": "a", "model": "m", "effort": None, "state": "idle"}
        a = data / "a"
        assert (a / "pyproject.toml").exists()  # agent folder initialised as uv project
        r = c.post("/api/p/a/messages", data={"text": "see attached"}, files=[("files", ("a.csv", b"1,2"))])
        assert r.status_code == 200 and r.json()["id"] == 1
        msg = json.loads((a / ".harness/inbox/1/message.json").read_text())
        assert msg["text"] == "see attached" and msg["attachments"] == ["a.csv"]
        assert wait(lambda: events(a, "run_result"))
        assert wait(lambda: events(a, "state") and events(a, "state")[-1]["state"] == "idle")
        assert events(a, "notification")[0]["text"] == "[notify] msg #1 from user · 12 chars · 1 attachment"
        assert c.get("/api/p/a/raw/.harness/inbox/1/files/a.csv").content == b"1,2"
        assert c.get("/api/p/a/metrics").json()["calls"]["main"] == 1
        with c.websocket_connect("/ws/a?after=0") as ws:
            assert ws.receive_json()["type"] == "metrics"
            got = [ws.receive_json() for _ in range(len(events(a)))]
            assert [g["seq"] for g in got] == [e["seq"] for e in events(a)]
            assert got[0]["type"] == "user_message" and got[0]["text"] == "see attached"
        with c.websocket_connect(f"/ws/a?after={events(a)[-1]['seq'] - 1}") as ws:
            ws.receive_json()
            assert ws.receive_json()["seq"] == events(a)[-1]["seq"]


def test_profiles_crud_and_validation(data):
    (data / "stray").mkdir(parents=True)  # folders without profile.json are not profiles
    (data / "old").mkdir()
    (data / "old/profile.json").write_text('{"model": "x/old", "created": 1}')
    with client(data) as c:
        assert c.get("/api/profiles").json() == [{"name": "old", "model": "x/old", "effort": None, "state": "idle"}]
        for bad in ["Bad", "-x", "a" * 33, "a/b", "", ".."]:
            assert c.post("/api/profiles", json={"name": bad}).status_code == 422, bad
        assert c.post("/api/profiles", json={"name": "b_2", "model": "x/y", "effort": "low"}).status_code == 200
        assert c.post("/api/profiles", json={"name": "c", "effort": "bogus"}).status_code == 422
        assert c.post("/api/profiles", json={"name": "b_2"}).status_code == 409
        assert c.post("/api/profiles", json={"name": "stray"}).status_code == 409
        assert [p["name"] for p in c.get("/api/profiles").json()] == ["b_2", "old"]
        assert json.loads((data / "b_2/profile.json").read_text())["model"] == "x/y"
        assert json.loads((data / "b_2/profile.json").read_text())["effort"] == "low"
        assert c.delete("/api/profiles/old").status_code == 200
        assert not (data / "old").exists()
        assert [p["name"] for p in c.get("/api/profiles").json()] == ["b_2"]
        assert c.get("/api/p/old/metrics").status_code == 404
        assert c.delete("/api/profiles/old").status_code == 404


def test_profiles_are_isolated(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        c.post("/api/profiles", json={"name": "b"})
        c.post("/api/p/a/messages", data={"text": "only a"})
        assert wait(lambda: events(data / "a", "user_message"))
        assert not events(data / "b", "user_message")
        assert c.get("/api/p/b/metrics").json()["calls"]["main"] == 0


def test_delete_kills_profile_jobs(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        jid, _ = harness.start_job("sleep 30", hdir=data / "a/.harness")
        meta = data / f"a/.harness/jobs/{jid}/meta.json"
        pid = json.loads(meta.read_text())["pid"]
        assert wait(lambda: events(data / "a", "job_update"))  # watcher adopted it
        assert c.delete("/api/profiles/a").status_code == 200

        def gone():
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return True
            return False
        assert wait(gone) and not (data / "a").exists()


def test_delete_drops_profile_port_leases(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        c.post("/api/profiles", json={"name": "b"})
        (data / ".ports.json").write_text(json.dumps({
            "9000": {"profile": "a", "name": "x", "ts": 1}, "9001": {"profile": "b", "name": "y", "ts": 1}}))
        assert c.delete("/api/profiles/a").status_code == 200
        assert list(json.loads((data / ".ports.json").read_text())) == ["9001"]


def test_raw_and_tree_routes(data, tmp_path):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        a = data / "a"
        (a / "sub").mkdir()
        (a / "sub/x.html").write_text("<script>alert(1)</script>")
        (a / "B.txt").write_text("hi")
        (a / ".hidden").write_text("h")
        (tmp_path / "secret").write_text("s")
        (a / "link").symlink_to(tmp_path / "secret")
        (a / "outdir").symlink_to(tmp_path)
        tree = c.get("/api/p/a/tree").json()
        names = [e["name"] for e in tree]
        dirs = [e["name"] for e in tree if e["dir"]]
        assert names[:len(dirs)] == dirs and {".harness", "sub"} <= set(dirs) and ".hidden" in names
        assert names.index("B.txt") < names.index("link")  # case-insensitive order
        b = next(e for e in tree if e["name"] == "B.txt")
        assert b["size"] == 2 and b["mtime"] > 0 and b["dir"] is False
        assert [e["name"] for e in c.get("/api/p/a/tree?path=sub").json()] == ["x.html"]
        r = c.get("/api/p/a/raw/sub/x.html")
        assert r.text == "<script>alert(1)</script>"
        assert r.headers["content-security-policy"] == "sandbox allow-scripts" and r.headers["x-content-type-options"] == "nosniff"
        assert c.get("/api/p/a/raw/B.txt").headers["content-security-policy"] == "sandbox"
        assert "content-disposition" not in r.headers
        assert c.get("/api/p/a/raw/B.txt?download=1").headers["content-disposition"].startswith("attachment")
        for bad in ["raw/..%2F..%2Fsecret", "raw/link", "raw/outdir/secret", "raw/sub", "raw/nope",
                    "tree?path=..", "tree?path=outdir", "tree?path=B.txt"]:
            assert c.get(f"/api/p/a/{bad}").status_code == 404, bad


def test_ws_unknown_profile_closes_4404(data):
    with client(data) as c, c.websocket_connect("/ws/nope") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4404


CHAT = ["/chat/completions"]
MODELS = [{"id": "deepseek/a", "name": "A", "context_length": 1000, "supported_endpoints": CHAT, "object": "model"},
          {"id": "claude-x", "name": "X", "context_length": 9, "supported_endpoints": ["/messages"]},
          {"id": "z/b", "name": "B", "context_length": 5, "supported_endpoints": ["/messages", *CHAT]}]


class Gateway(BaseHTTPRequestHandler):
    posts: list[dict] = []

    def reply(self, code, body):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        ok = self.path == "/v1/models" and self.headers["User-Agent"].startswith("clm-harness")
        self.reply(200 if ok else 403, {"data": MODELS})

    def do_POST(self):
        """/chat/completions: deepseek/a reasons, z/quiet never does, z/refuse can't turn thinking off, z/boom is down."""
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Gateway.posts.append(req)
        m, e = req["model"], req.get("reasoning_effort")
        if self.path != "/v1/chat/completions" or not self.headers["User-Agent"].startswith("clm-harness"):
            return self.reply(403, {})
        if m == "z/boom":
            return self.reply(500, {"error": {"message": "upstream down"}})
        if m == "z/refuse" and e == "off":
            return self.reply(400, {"error": {"message": f'Model "{m}" does not support reasoning_effort "off".',
                                              "type": "invalid_request_error", "param": "reasoning_effort"}})
        rt = 0 if m == "z/quiet" or e == "off" else 1
        self.reply(200, {"choices": [{"message": {"content": "h"}}],
                         "usage": {"completion_tokens": 1, "completion_tokens_details": {"reasoning_tokens": rt}}})

    def log_message(self, *a):
        pass


@pytest.fixture
def gateway(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    Gateway.posts = []
    yield srv
    srv.shutdown()
    srv.server_close()


def test_models_route_lists_chat_models_and_caches(data, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")  # nothing listens: gateway down
    with client(data) as c:
        assert c.get("/api/models").json() == []
        srv = HTTPServer(("127.0.0.1", 0), Gateway)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
        want = [{"id": "deepseek/a", "name": "A", "context_length": 1000}, {"id": "z/b", "name": "B", "context_length": 5}]
        assert c.get("/api/models").json() == want  # /messages-only models dropped
        srv.shutdown()
        srv.server_close()
        assert c.get("/api/models").json() == want  # cached after first success


def test_check_effort_route(data, gateway):
    with client(data) as c:
        chk = lambda m, e: c.post("/api/models/check", json={"model": m, "effort": e})
        assert chk("deepseek/a", "high").json() == {"ok": True, "reasoning": True}
        assert Gateway.posts[-1]["max_tokens"] == 1 and Gateway.posts[-1]["reasoning_effort"] == "high"
        assert chk("z/quiet", "low").json() == {"ok": True, "reasoning": False}
        assert chk("z/refuse", "off").json() == {"ok": False, "error": 'Model "z/refuse" does not support reasoning_effort "off".'}
        r = chk("z/boom", "high").json()
        assert r["ok"] is None and "500" in r["error"]
        assert chk("deepseek/a", None).status_code == 422 and chk("deepseek/a", "bogus").status_code == 422
        n = len(Gateway.posts)
        assert chk("deepseek/a", "high").json() == {"ok": True, "reasoning": True}
        assert chk("z/refuse", "off").json()["ok"] is False
        assert len(Gateway.posts) == n  # definitive answers are cached
        chk("z/boom", "high")
        assert len(Gateway.posts) == n + 1  # "couldn't check" is not


def test_check_effort_gateway_down(data, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    with client(data) as c:
        r = c.post("/api/models/check", json={"model": "deepseek/a", "effort": "low"}).json()
        assert r["ok"] is None and r["error"]


def test_watcher_reports_opened_and_sub_usage(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        a = data / "a"
        c.post("/api/p/a/messages", data={"text": "x"})
        (a / ".harness/inbox/1/opened").touch()
        with open(a / ".harness/usage.jsonl", "a") as f:
            f.write(json.dumps({"ts": 0, "model": "m", "in": 10, "out": 5, "cached": 0, "latency": 0.1}) + "\n")
        assert wait(lambda: events(a, "message_opened"))
        assert events(a, "message_opened")[0]["id"] == 1
        assert wait(lambda: events(a, "usage"))
        u = events(a, "usage")[0]
        assert u["scope"] == "sub" and u["cost"] == pytest.approx(15 / 1e6)
        assert c.get("/api/p/a/metrics").json()["calls"]["sub"] == 1


def outbox(agent, sid, text, files=()):
    with open(agent / ".harness/outbox.jsonl", "a") as f:
        f.write(json.dumps({"id": sid, "ts": 0, "text": text, "files": list(files)}) + "\n")


def test_ws_streams_agent_messages_from_every_agent(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        c.post("/api/profiles", json={"name": "b"})
        with c.websocket_connect("/ws") as ws:
            c.post("/api/p/a/messages", data={"text": "user text is not streamed"})
            outbox(data / "b", 1, "hi from b", [{"name": "x.csv", "size": 3}])
            m = ws.receive_json()
            seq = events(data / "b", "agent_message")[0]["seq"]
            assert m == {"agent": "b", "seq": seq, "ts": m["ts"], "text": "hi from b", "files": [{"name": "x.csv", "size": 3}]}
            c.post("/api/profiles", json={"name": "c"})  # created after connect
            outbox(data / "c", 1, "hi from c")
            assert ws.receive_json()["agent"] == "c"
            with open(data / "c/.harness/outbox.jsonl", "a") as f:
                f.write(json.dumps({"id": 2, "ts": 0, "text": "", "files": [], "html": "<input name=a>"}) + "\n")
            assert ws.receive_json()["html"] == "<input name=a>"


def test_context_edit_diff_and_stop_routes(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        d = data / "a/.harness/context-edits"
        d.mkdir()
        (d / "2.before.md").write_text("a\nb\n")
        (d / "2.after.md").write_text("a\nc\n")
        assert c.get("/api/p/a/context-edits/2").json() == {
            "n": 2, "lines": [{"op": " ", "text": "a"}, {"op": "-", "text": "b"}, {"op": "+", "text": "c"}]}
        assert c.get("/api/p/a/context-edits/3").status_code == 404
        assert c.post("/api/p/a/agent/stop").json() == {"ok": True}


def test_events_page_route(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        a = data / "a/.harness/events.jsonl"
        a.write_text("".join(json.dumps({"seq": i, "ts": 0, "type": "user_message" if i % 2 else "state", "id": i})
                             + "\n" for i in range(1, 1201)))
        page = lambda q: c.get(f"/api/p/a/events?{q}").json()
        p = page("")
        assert len(p["events"]) == 200 and p["events"][-1]["seq"] == 1200 and p["more"]
        assert len(page("limit=5000")["events"]) == 1000 and page("limit=0")["events"][0]["seq"] == 1200
        p = page("before=6&types=user_message,job_update&limit=10")
        assert [e["seq"] for e in p["events"]] == [1, 3, 5] and not p["more"]
        assert c.get("/api/p/nope/events").status_code == 404


def test_patch_profile_model_and_effort(data):
    used = []

    def factory(model_id, effort):
        used.append((model_id, effort))
        return FakeModel(say(IDLE))
    with TestClient(create_app(data, factory)) as c:
        c.post("/api/profiles", json={"name": "a", "model": "x/old"})
        created = json.loads((data / "a/profile.json").read_text())["created"]
        assert c.patch("/api/profiles/a", json={"model": ""}).status_code == 422
        assert c.patch("/api/profiles/a", json={"model": "x/new", "effort": "bogus"}).status_code == 422
        assert c.patch("/api/profiles/nope", json={"model": "x/new"}).status_code == 404
        assert c.patch("/api/profiles/a", json={"model": "x/new", "effort": "high"}).json() == \
            {"name": "a", "model": "x/new", "effort": "high", "state": "idle"}
        assert json.loads((data / "a/profile.json").read_text()) == {"model": "x/new", "created": created, "effort": "high"}
        assert used == [("x/old", None), ("x/new", "high")] and c.get("/api/profiles").json()[0]["effort"] == "high"
        assert c.patch("/api/profiles/a", json={"model": "x/new"}).json()["effort"] is None  # omitted = back to default
        assert used[-1] == ("x/new", None)
        c.post("/api/p/a/messages", data={"text": "x"})
        assert wait(lambda: events(data / "a", "usage"))
        assert events(data / "a", "usage")[0]["model"] == "x/new"


def test_effort_survives_restart(data):
    used = []

    def factory(model_id, effort):
        used.append(effort)
        return FakeModel()
    with TestClient(create_app(data, factory)) as c:
        c.post("/api/profiles", json={"name": "a", "model": "x/m", "effort": "max"})
    with TestClient(create_app(data, factory)) as c:
        assert c.get("/api/profiles").json()[0]["effort"] == "max"
    assert used == ["max", "max"]


def test_default_model_sends_effort_only_when_set_and_no_tools(monkeypatch):
    from langchain_core.messages import HumanMessage
    from backend.app import default_model
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    payload = lambda m: m._get_request_payload([HumanMessage("hi")], **getattr(m, "kwargs", {}))  # noqa: E731
    plain = payload(default_model("x/m", None))
    assert "reasoning_effort" not in plain and "tools" not in plain
    assert payload(default_model("x/m", "off"))["reasoning_effort"] == "off"


def test_trigger_routes(data, monkeypatch):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        a = data / "a"
        monkeypatch.setenv("HARNESS_DIR", str(a / ".harness"))
        i = harness.at("1h", "check loss")
        assert wait(lambda: (a / f".harness/triggers/{i}/status.json").exists())
        [t] = c.get("/api/p/a/triggers").json()
        assert t["id"] == i and t["note"] == "check loss" and t["status"] == "active" and t["next"] > time.time()
        assert c.delete("/api/p/a/triggers/99").status_code == 404
        assert c.delete(f"/api/p/a/triggers/{i}").status_code == 204
        assert wait(lambda: c.get("/api/p/a/triggers").json()[0]["status"] == "cancelled")
        assert wait(lambda: any("cancelled by user" in e["text"] for e in events(a, "notification")))


def test_reply_route(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        a = data / "a"
        outbox(a, 1, "pick")
        assert wait(lambda: events(a, "agent_message"))
        assert c.post("/api/p/a/replies/9", json={"data": {}, "text": ""}).status_code == 404
        r = c.post("/api/p/a/replies/1", json={"data": {"size": "M", "tags": ["a", "b"]}, "text": "Size → M"})
        assert r.status_code == 200 and r.json() == {"id": 1}
        m = json.loads((a / ".harness/inbox/1/message.json").read_text())
        assert (m["text"], m["attachments"], m["reply_to"], m["data"]) == ("Size → M", [], 1, {"size": "M", "tags": ["a", "b"]})
        rep = json.loads((a / ".harness/outbox/1/reply.json").read_text())
        assert (rep["msg"], rep["data"]) == (1, {"size": "M", "tags": ["a", "b"]})
        u = events(a, "user_message")[0]
        assert (u["reply_to"], u["data"], u["text"]) == (1, m["data"], "Size → M")
        assert events(a, "message_replied")[0]["id"] == 1 and events(a, "message_replied")[0]["msg"] == 1
        assert events(a, "notification")[0]["text"] == "[notify] msg #1 from user · reply to send #1 · 2 fields"
        assert c.post("/api/p/a/replies/1", json={"data": {"size": "S"}, "text": ""}).status_code == 409
        assert len(events(a, "user_message")) == 1
        page = c.get("/api/p/a/events?types=agent_message").json()["events"]
        assert page[0]["reply"]["msg"] == 1


def test_reply_text_falls_back_to_fields(data):
    with client(data) as c:
        c.post("/api/profiles", json={"name": "a"})
        outbox(data / "a", 1, "pick")
        c.post("/api/p/a/replies/1", json={"data": {"size": "M", "ok": True}, "text": ""})
        assert json.loads((data / "a/.harness/inbox/1/message.json").read_text())["text"] == "size: M\nok: True"
