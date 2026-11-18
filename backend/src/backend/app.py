"""HTTP routes + WebSocket over a registry of profiles (one agent runtime each)."""

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from harness import write_json

from .context import diff_lines
from .notify import msg_stub, reply_stub
from .profiles import Profiles, Runtime

TOOL = {"type": "function", "function": {
    "name": "python",
    "description": "Run Python code as a fresh `uv run` process in the agent folder (`import harness as h`). "
                   "Returns exit code, duration and output, or a job id if it detaches after the foreground limit.",
    "parameters": {"type": "object", "properties": {"code": {"type": "string", "description": "Python source"}},
                   "required": ["code"]},
}}
FALLBACK_MODEL = "deepseek/deepseek-v4.1-flash"
Level = Literal["off", "low", "medium", "high", "xhigh", "max"]  # what the gateway accepts as reasoning_effort
Effort = Level | None  # None: send nothing, the model's own default


def default_model(model_id: str, effort: str | None):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=model_id, base_url=os.environ.get("OPENAI_BASE_URL"), reasoning_effort=effort,
                      api_key=os.environ.get("OPENAI_API_KEY"), timeout=600, max_retries=2).bind_tools([TOOL])


def gateway(path: str, body: dict | None = None, timeout: float = 10):
    """JSON from the gateway (GET, or POST with `body`); urllib's own User-Agent gets a Cloudflare 403."""
    req = urllib.request.Request(os.environ.get("OPENAI_BASE_URL", "").rstrip("/") + path,
                                 data=body and json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {os.environ.get('OPENAI_API_KEY', '')}", "User-Agent": "clm-harness/1.0",
        "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def gateway_models() -> list[dict]:
    """The gateway's models usable over /chat/completions."""
    return [{k: m.get(k) for k in ("id", "name", "context_length")} for m in gateway("/models")["data"]
            if "/chat/completions" in m.get("supported_endpoints", ["/chat/completions"])]


def check_effort(model: str, effort: str) -> dict:
    """1-token call: ok True (+ whether it reasoned), False (gateway refuses the level), None (couldn't tell)."""
    try:
        r = gateway("/chat/completions", {"model": model, "messages": [{"role": "user", "content": "hi"}],
                                          "max_tokens": 1, "reasoning_effort": effort}, timeout=30)
        return {"ok": True, "reasoning": ((r.get("usage") or {}).get("completion_tokens_details") or {})
                .get("reasoning_tokens", 0) > 0}
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error") or {}
        except ValueError:
            err = {}
        if e.code == 400 and (err.get("param") == "reasoning_effort" or "reasoning_effort" in err.get("message", "")):
            return {"ok": False, "error": err["message"]}
        return {"ok": None, "error": f"gateway {e.code}: {err.get('message') or e.reason}"}
    except Exception as e:
        return {"ok": None, "error": str(e)}


def inside(r: Runtime, path: str) -> Path:
    """`path` resolved within the profile folder (symlinks followed), else 404."""
    p = (r.dir / path).resolve()
    if not p.is_relative_to(r.dir):
        raise HTTPException(404)
    return p


class NewProfile(BaseModel):
    name: str
    model: str | None = None
    effort: Effort = None


class Reply(BaseModel):
    data: dict
    text: str = ""


class ModelChange(BaseModel):
    model: str = Field(min_length=1)
    effort: Effort = None


class EffortCheck(BaseModel):
    model: str = Field(min_length=1)
    effort: Level


def create_app(data_dir: Path | None = None, model_factory=None) -> FastAPI:
    profiles = Profiles(Path(data_dir or os.environ.get("DATA_DIR", "/data")), model_factory or default_model)
    models: list[dict] = []
    checks: dict[tuple[str, str], dict] = {}  # definitive (model, effort) answers; the gateway's rules rarely change

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        profiles.load()
        yield
        await profiles.stop_all()

    app = FastAPI(lifespan=lifespan)

    @app.get("/api/profiles")
    async def list_profiles():
        return profiles.list()

    @app.post("/api/profiles")
    async def create_profile(p: NewProfile):
        return profiles.create(p.name, p.model or os.environ.get("DEFAULT_MODEL", FALLBACK_MODEL), p.effort).info()

    @app.delete("/api/profiles/{name}")
    async def delete_profile(name: str):
        await profiles.delete(name)
        return {"ok": True}

    @app.patch("/api/profiles/{name}")
    async def patch_profile(name: str, p: ModelChange):
        return profiles.set_model(name, p.model, p.effort).info()

    @app.get("/api/models")
    async def list_models():
        if not models:
            try:
                models.extend(await asyncio.to_thread(gateway_models))
            except Exception:
                return []
        return models

    @app.post("/api/models/check")
    async def check_model_effort(p: EffortCheck):
        if (p.model, p.effort) not in checks:
            r = await asyncio.to_thread(check_effort, p.model, p.effort)
            if r["ok"] is None:
                return r
            checks[p.model, p.effort] = r
        return checks[p.model, p.effort]

    @app.post("/api/p/{name}/messages")
    async def post_message(name: str, text: str = Form(""), files: list[UploadFile] = []):
        r = profiles.get(name)
        root = r.hdir / "inbox"
        root.mkdir(exist_ok=True)
        i = max((int(p.name) for p in root.iterdir()), default=0) + 1
        d = root / str(i)
        (d / "files").mkdir(parents=True)
        names = []
        for f in files:
            fname = Path(f.filename or "").name
            if fname:
                (d / "files" / fname).write_bytes(await f.read())
                names.append(fname)
        write_json(d / "message.json", {"id": i, "text": text, "ts": time.time(), "attachments": names})
        r.events.emit("user_message", id=i, text=text, attachments=names)
        r.notifier.add(msg_stub(i, len(text), len(names)), msg=i)
        return {"id": i}

    @app.post("/api/p/{name}/replies/{sid}")
    async def post_reply(name: str, sid: int, body: Reply):
        """Answer to the form in agent send `sid`: stored once, delivered to the agent as an inbox message."""
        r = profiles.get(name)
        ob = r.hdir / "outbox.jsonl"
        if not ob.exists() or not any(json.loads(l)["id"] == sid for l in ob.read_text().splitlines() if l.strip()):
            raise HTTPException(404)
        d = r.hdir / "outbox" / str(sid)
        d.mkdir(parents=True, exist_ok=True)
        root = r.hdir / "inbox"
        root.mkdir(exist_ok=True)
        i = max((int(p.name) for p in root.iterdir()), default=0) + 1
        try:
            with open(d / "reply.json", "x") as f:  # exclusive create: one answer per message
                json.dump({"msg": i, "data": body.data, "ts": time.time()}, f)
        except FileExistsError:
            raise HTTPException(409)
        text = body.text or "\n".join(f"{k}: {v}" for k, v in body.data.items())
        (root / str(i) / "files").mkdir(parents=True)
        write_json(root / str(i) / "message.json",
                   {"id": i, "text": text, "ts": time.time(), "attachments": [], "reply_to": sid, "data": body.data})
        r.events.emit("user_message", id=i, text=text, attachments=[], reply_to=sid, data=body.data)
        r.events.emit("message_replied", id=sid, msg=i, data=body.data)
        r.notifier.add(reply_stub(i, sid, len(body.data)), msg=i)
        return {"id": i}

    @app.get("/api/p/{name}/context-edits/{n}")
    async def context_edit(name: str, n: int):
        hdir = profiles.get(name).hdir
        b, a = (hdir / "context-edits" / f"{n}.{k}.md" for k in ("before", "after"))
        if not (b.is_file() and a.is_file()):
            raise HTTPException(404)
        return {"n": n, "lines": diff_lines(b.read_text(), a.read_text())}

    @app.get("/api/p/{name}/events")
    async def events_page(name: str, before: int | None = None, limit: int = 200, types: str = ""):
        return profiles.get(name).events.page(before, min(max(limit, 1), 1000), set(types.split(",")) if types else None)

    @app.get("/api/p/{name}/metrics")
    async def get_metrics(name: str):
        return profiles.get(name).metrics.snapshot()

    @app.get("/api/p/{name}/triggers")
    async def list_triggers(name: str):
        return profiles.get(name).triggers.list()

    @app.delete("/api/p/{name}/triggers/{tid}", status_code=204)
    async def cancel_trigger(name: str, tid: int):
        if not profiles.get(name).triggers.cancel(tid):
            raise HTTPException(404, f"no trigger {tid}")

    @app.post("/api/p/{name}/agent/stop")
    async def stop(name: str):
        profiles.get(name).agent.stop()
        return {"ok": True}

    @app.get("/api/p/{name}/tree")
    async def tree(name: str, path: str = ""):
        d = inside(profiles.get(name), path)
        if not d.is_dir():
            raise HTTPException(404)
        out = []
        for e in d.iterdir():
            try:
                st, isdir = e.stat(), e.is_dir()
            except OSError:  # dangling symlink
                continue
            out.append({"name": e.name, "dir": isdir, "size": 0 if isdir else st.st_size, "mtime": st.st_mtime})
        return sorted(out, key=lambda e: (not e["dir"], e["name"].lower()))

    @app.get("/api/p/{name}/raw/{path:path}")
    async def raw(name: str, path: str, download: bool = False):
        p = inside(profiles.get(name), path)
        if not p.is_file():
            raise HTTPException(404)
        csp = "sandbox allow-scripts" if p.suffix.lower() in (".html", ".htm") else "sandbox"
        headers = {"Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff"}
        return FileResponse(p, headers=headers, filename=p.name if download else None)

    @app.websocket("/ws")
    async def ws_messages(sock: WebSocket):
        """Live agent_message rows from every agent (no replay); the client sends nothing."""
        await sock.accept()
        q: asyncio.Queue = asyncio.Queue()
        profiles.listeners.add(q)

        async def pump():
            while True:
                await sock.send_json(await q.get())

        sender = asyncio.create_task(pump())
        try:
            while True:
                await sock.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            profiles.listeners.discard(q)

    @app.websocket("/ws/{name}")
    async def ws(sock: WebSocket, name: str, after: int = 0):
        await sock.accept()
        r = profiles.runtimes.get(name)
        if r is None:
            return await sock.close(code=4404)
        q = r.events.subscribe()

        async def pump():
            await sock.send_json(r.metrics.snapshot())
            last = after
            for e in r.events.since(after):
                await sock.send_json(e)
                last = e["seq"]
            while True:
                m = await q.get()
                if "seq" in m:
                    if m["seq"] <= last:
                        continue
                    last = m["seq"]
                await sock.send_json(m)

        sender = asyncio.create_task(pump())
        try:
            while True:
                await sock.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            r.events.unsubscribe(q)

    return app
