"""Agent-side harness library. Talks to the backend only through files in $HARNESS_DIR."""

import fcntl
import json
import os
import signal
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

__all__ = ["inbox", "send", "focus", "idle", "spawn", "jobs", "kill", "llm", "start_job",
           "at", "every", "when", "triggers", "cancel", "look", "port", "ports", "release"]


def _dir() -> Path:
    return Path(os.environ.get("HARNESS_DIR", ".harness"))


def _read_json(p: Path):
    return json.loads(p.read_text())


def write_json(p: Path, data) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, p)


def append_jsonl(p: Path, row: dict) -> None:
    with open(p, "a") as f:
        f.write(json.dumps(row) + "\n")


# --- inbox -----------------------------------------------------------------

@dataclass
class Message:
    id: int
    text: str
    attachments: list[Path]
    ts: float
    reply_to: int | None = None  # send id this message answers (form reply)
    data: dict | None = None  # submitted form values of a reply


class Inbox:
    def __getitem__(self, i: int) -> Message:
        d = _dir() / "inbox" / str(i)
        if not (d / "message.json").exists():
            raise KeyError(i)
        m = _read_json(d / "message.json")
        (d / "opened").touch()
        return Message(i, m["text"], [d / "files" / n for n in m["attachments"]], m["ts"],
                       m.get("reply_to"), m.get("data"))

    def unopened(self) -> list[int]:
        root = _dir() / "inbox"
        if not root.exists():
            return []
        return sorted(int(d.name) for d in root.iterdir() if (d / "message.json").exists() and not (d / "opened").exists())


inbox = Inbox()


# --- outbox ----------------------------------------------------------------

HTML_CAP = 100 * 1024


def send(text: str = "", files: list[str | Path] | None = None, html: str | None = None) -> int:
    """Send a markdown message to the user, optionally with files (copied now; later edits don't change it)
    and `html` (semantic HTML rendered below the text; controls become a form whose answer arrives as a message)."""
    if html is not None and len(html.encode()) > HTML_CAP:
        raise ValueError(f"html is {len(html.encode())} bytes; the cap is {HTML_CAP}")
    if not (text or files or html):
        raise ValueError("send needs text, files or html")
    paths = [Path(p) for p in files or []]
    for p in paths:
        if p.is_dir():
            raise IsADirectoryError(str(p))
        if not p.is_file():
            raise FileNotFoundError(str(p))
    names = [p.name for p in paths]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate file names in {names}")
    with open(_dir() / "outbox.jsonl", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        sid = sum(1 for _ in f) + 1
        if paths:  # copy before the row exists, so the backend never sees a row with missing files
            d = _dir() / "outbox" / str(sid)
            d.mkdir(parents=True, exist_ok=True)
            for p in paths:
                shutil.copy2(p, d / p.name)
        meta = [{"name": p.name, "size": (d / p.name).stat().st_size} for p in paths]
        row = {"id": sid, "ts": time.time(), "text": str(text), "files": meta}
        if html:
            row["html"] = html
        f.write(json.dumps(row) + "\n")
    return sid


# --- focus -----------------------------------------------------------------

def focus(minutes: float) -> float | None:
    """Focus for `minutes`: user messages arrive as stubs until then (or until you go idle). 0 ends focus now.
    Returns the end time (unix ts), or None when ending."""
    p = _dir() / "focus.json"
    if minutes <= 0:
        p.unlink(missing_ok=True)
        return None
    until = time.time() + minutes * 60
    write_json(p, {"until": until})
    return until


def idle() -> None:
    """End the turn after this run: no further model call until a new notification arrives."""
    run = os.environ.get("HARNESS_RUN")
    if not run:
        raise RuntimeError("h.idle() only works inside an agent run")
    (_dir() / "runs" / f"{run}.idle").touch()


# --- images ----------------------------------------------------------------

_MAGIC = [(b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif")]


def image_ext(head: bytes) -> str | None:
    """'png' | 'jpg' | 'gif' | 'webp' from the first bytes, else None."""
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return next((e for m, e in _MAGIC if head.startswith(m)), None)


def add_image(src: str | Path, hdir: Path | None = None) -> str:
    """Copy an image into .harness/images/<n>.<ext> and return its marker line."""
    src = Path(src)
    with open(src, "rb") as f:
        ext = image_ext(f.read(16))
    if ext is None:
        raise ValueError(f"{src} is not a PNG, JPEG, WebP or GIF image; render it to PNG first")
    root = (hdir or _dir()) / "images"
    root.mkdir(parents=True, exist_ok=True)
    n = sum(1 for p in root.iterdir() if p.name[0].isdigit()) + 1
    while True:
        try:
            with open(root / f"{n}.{ext}", "xb") as out, open(src, "rb") as f:
                shutil.copyfileobj(f, out)
            return f"[[IMAGE .harness/images/{n}.{ext}]]"
        except FileExistsError:
            n += 1


def look(paths: str | Path | list[str | Path]) -> None:
    """Show image(s) to the model: it sees them in this run's result."""
    for p in [paths] if isinstance(paths, (str, Path)) else paths:
        print(add_image(p), flush=True)


# --- triggers --------------------------------------------------------------

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(s: str) -> int:
    """'90s', '30m', '6h', '1h30m', '2d' -> seconds."""
    if not re.fullmatch(r"(\d+[smhd])+", s) or not (n := sum(int(v) * _UNITS[u] for v, u in re.findall(r"(\d+)([smhd])", s))):
        raise ValueError(f"bad duration {s!r}: use e.g. 90s, 30m, 6h, 1h30m, 2d")
    return n


def _parse_time(s: str) -> float:
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError(f"datetime {s!r} has no UTC offset, e.g. 2026-11-19T09:00+07:00")
    return t.timestamp()


def new_dir(root: Path) -> int:
    """Allocate the next numeric folder under `root` (mkdir is the lock)."""
    root.mkdir(parents=True, exist_ok=True)
    i = max((int(p.name) for p in root.iterdir() if p.name.isdigit()), default=0) + 1
    while True:
        try:
            (root / str(i)).mkdir()
            return i
        except FileExistsError:
            i += 1


def _trigger(kind: str, note: str, **spec) -> int:
    root = _dir() / "triggers"
    tid = new_dir(root)
    write_json(root / str(tid) / "spec.json", {"id": tid, "kind": kind, "note": str(note), "created": time.time(), **spec})
    return tid


def at(when: str, note: str) -> int:
    """Wake once: `when` is a duration ('6h') or an ISO datetime with offset. Returns the trigger id."""
    ts = time.time() + parse_duration(when) if re.fullmatch(r"[\dsmhd]+", when) else _parse_time(when)
    if ts <= time.time():
        raise ValueError(f"{when!r} is in the past")
    return _trigger("at", note, at=ts)


def every(interval: str, note: str, start: str | None = None) -> int:
    """Wake every `interval`; first at `start` (ISO with offset) or one interval from now."""
    n = parse_duration(interval)
    return _trigger("every", note, interval=n, start=_parse_time(start) if start else time.time() + n)


def when(cmd: str, note: str, every: str = "5m", timeout: str | None = None) -> int:
    """Run shell `cmd` every `every`; wake once the first time it exits 0 (or with 'gave up' after `timeout`)."""
    n = parse_duration(every)
    deadline = time.time() + parse_duration(timeout) if timeout else None
    return _trigger("when", note, cmd=str(cmd), interval=n, deadline=deadline)


def trigger_list(hdir: Path | None = None) -> list[dict]:
    """Every readable trigger: spec + backend status. Unreadable folders are skipped."""
    root = (hdir or _dir()) / "triggers"
    out = []
    for d in root.iterdir() if root.is_dir() else []:
        try:
            spec = _read_json(d / "spec.json")
            st = _read_json(d / "status.json") if (d / "status.json").exists() else {}
            row = {"next": None, "last": None, "fires": 0, "status": "active", "last_exit": None, **spec, **st,
                   "id": int(d.name)}
            if row["status"] == "active" and (d / "cancelled").exists():
                row["status"] = "cancelled"
            out.append(row)
        except (OSError, ValueError, TypeError):
            continue
    return sorted(out, key=lambda t: t["id"])


def cancel(tid: int) -> None:
    """Cancel a trigger."""
    d = _dir() / "triggers" / str(tid)
    if not (d / "spec.json").exists():
        raise KeyError(tid)
    (d / "cancelled").touch()


# --- jobs ------------------------------------------------------------------

_WRAP = 'sh -c "$0" >"$1/out.log" 2>&1; echo $? >"$1/exit.tmp"; mv "$1/exit.tmp" "$1/exit"'


def start_job(cmd: str, kind: str = "spawn", cwd=None, env: dict | None = None, hdir: Path | None = None, **extra):
    """Start `cmd` as a job in its own session. Returns (id, Popen)."""
    root = (hdir or _dir()) / "jobs"
    jid = new_dir(root)
    jd = (root / str(jid)).resolve()
    p = subprocess.Popen(["sh", "-c", _WRAP, cmd, str(jd)], cwd=cwd, env=env, start_new_session=True,
                         stdin=subprocess.DEVNULL)
    threading.Thread(target=p.wait, daemon=True).start()  # reap
    write_json(jd / "meta.json", {"id": jid, "cmd": cmd, "kind": kind, "pid": p.pid, "status": "running",
                                  "start": time.time(), **extra})
    return jid, p


def spawn(cmd: str) -> int:
    """Run a shell command as a background job (cwd = agent folder). Returns job id."""
    return start_job(cmd)[0]


def _jobs() -> list[dict]:
    root = _dir() / "jobs"
    if not root.exists():
        return []
    metas = [_read_json(p / "meta.json") for p in root.iterdir() if (p / "meta.json").exists()]
    return sorted(metas, key=lambda m: m["id"])


def kill(jid: int) -> None:
    p = _dir() / "jobs" / str(jid) / "meta.json"
    meta = _read_json(p)
    write_json(p, {**meta, "status": "killed", "end": time.time()})
    try:
        os.killpg(meta["pid"], signal.SIGTERM)
    except ProcessLookupError:
        pass


# --- ports -----------------------------------------------------------------

def _data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or _dir().resolve().parent.parent)


def _profile() -> str:
    return _dir().resolve().parent.name


def update_leases(fn, data_dir: Path | None = None):
    """Run fn(leases) under an exclusive lock on DATA_DIR/.ports.json; fn mutates the dict in place."""
    root = Path(data_dir) if data_dir else _data_dir()
    with open(root / ".ports.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        f = root / ".ports.json"
        leases = _read_json(f) if f.exists() else {}
        out = fn(leases)
        write_json(f, leases)
        return out


def port(name: str) -> tuple[int, str]:
    """Lease a port for this profile under `name` (same name → same port); returns (port, url)."""
    host = os.environ.get("PUBLIC_HOST")
    if not host:
        raise RuntimeError("PUBLIC_HOST is not set; ask the user to configure it")
    lo, hi = map(int, os.environ.get("PORTS", "9000-9009").split("-"))
    me = _profile()

    def lease(leases):
        for p, l in leases.items():
            if (l["profile"], l["name"]) == (me, name):
                return int(p)
        for p in range(lo, hi + 1):
            if str(p) not in leases:
                leases[str(p)] = {"profile": me, "name": name, "ts": time.time()}
                return p
        held = ", ".join(f"{p}: {l['profile']}/{l['name']}" for p, l in sorted(leases.items()))
        raise RuntimeError(f"all ports {lo}-{hi} are leased ({held}); h.release one of yours")
    p = update_leases(lease)
    return p, f"https://{host}:{p}/"


def release(name: str) -> None:
    me = _profile()
    update_leases(lambda ls: [ls.pop(p) for p, l in list(ls.items()) if (l["profile"], l["name"]) == (me, name)])


def drop_leases(profile: str, data_dir: Path) -> None:
    update_leases(lambda ls: [ls.pop(p) for p, l in list(ls.items()) if l["profile"] == profile], data_dir)


def _ports() -> list[dict]:
    f, me = _data_dir() / ".ports.json", _profile()
    leases = _read_json(f) if f.exists() else {}
    return sorted(({"port": int(p), **l} for p, l in leases.items() if l["profile"] == me), key=lambda l: l["port"])


def __getattr__(name):
    if name == "ports":
        return _ports()
    if name == "jobs":
        return _jobs()
    if name == "triggers":
        return trigger_list()
    raise AttributeError(name)


# --- llm -------------------------------------------------------------------

def _complete(prompt: str) -> str:
    model = os.environ["SUB_MODEL"]
    req = urllib.request.Request(
        os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
        data=json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                 "User-Agent": "clm-harness/0.1"},  # default Python-urllib UA is blocked by some gateways
    )
    t = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        res = json.load(r)
    u = res.get("usage") or {}
    append_jsonl(_dir() / "usage.jsonl", {
        "ts": time.time(), "model": model, "latency": time.time() - t,
        "in": u.get("prompt_tokens", 0), "out": u.get("completion_tokens", 0),
        "cached": (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0,
    })
    return res["choices"][0]["message"]["content"] or ""


def llm(prompt: str | list[str]) -> str | list[str]:
    """Sub-call a plain LM (SUB_MODEL). A list of prompts runs concurrently and returns a list."""
    if isinstance(prompt, str):
        return _complete(prompt)
    with ThreadPoolExecutor(max_workers=min(16, len(prompt)) or 1) as ex:
        return list(ex.map(_complete, prompt))
