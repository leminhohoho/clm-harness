"""Agent-scheduled wake-ups: .harness/triggers/<id>/ spec.json (lib), status.json (here), `cancelled` marker."""

import asyncio
import json
import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from harness import trigger_list, write_json

from .events import Events
from .executor import agent_env
from .notify import Notifier

log = logging.getLogger("backend")
LATE = 60  # seconds past due before a firing says "late by"


def fmt_span(s: float) -> str:
    """Largest two units: 6h, 1h30m, 2d, 1d22h, 45s."""
    s, parts = round(s), []
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if s >= n or (parts and len(parts) < 2):
            parts.append((s // n, unit))
            s %= n
        if len(parts) == 2:
            break
    return "".join(f"{v}{u}" for v, u in parts if v) or "0s"


class Triggers:
    def __init__(self, hdir: Path, agent_dir: Path, notifier: Notifier, events: Events,
                 now: Callable[[], float] = time.time, check_timeout: float = 30):
        self.root, self.agent, self.notifier, self.events = Path(hdir) / "triggers", Path(agent_dir), notifier, events
        self.now, self.check_timeout = now, check_timeout
        self.env = agent_env(Path(hdir))
        self.tasks: dict[int, asyncio.Task] = {}
        self.procs: dict[int, asyncio.subprocess.Process] = {}
        self.results: dict[int, int] = {}
        self.bad: set[int] = set()  # ids whose last step raised (logged once)
        self.finished: set[int] = set()  # done/expired/cancelled: never re-read

    def list(self) -> list[dict]:
        return trigger_list(self.root.parent)

    def cancel(self, tid: int, by_user: bool = True) -> bool:
        d = self.root / str(tid)
        if not (d / "spec.json").is_file():
            return False
        (d / "cancelled").write_text("user" if by_user else "")
        return True

    def poll(self) -> None:
        ids = set()
        for d in self.root.iterdir() if self.root.is_dir() else []:
            if not d.name.isdigit():
                continue
            tid = int(d.name)
            ids.add(tid)
            if tid in self.finished:
                continue
            try:
                self._step(tid, d)
                self.bad.discard(tid)
            except Exception:
                if tid not in self.bad:  # log a broken trigger once, not every poll
                    self.bad.add(tid)
                    log.exception("trigger %s", d)
        for tid in set(self.tasks) - ids:  # folder deleted
            self._drop(tid)
        for tid in set(self.results) - ids:
            self.results.pop(tid)
        self.bad &= ids
        self.finished &= ids

    # --- one trigger -------------------------------------------------------
    def _step(self, tid: int, d: Path) -> None:
        if not (d / "spec.json").is_file():
            return
        spec = json.loads((d / "spec.json").read_text())
        try:
            st = json.loads((d / "status.json").read_text())
            st["status"]
        except (OSError, ValueError, KeyError, TypeError):  # unseen, or the file was clobbered
            st = self._save(tid, d, {"next": self._first(spec), "last": None, "fires": 0, "status": "active",
                                     "last_exit": None})
        if st["status"] != "active":
            self.finished.add(tid)
            return
        now, kind, label = self.now(), spec["kind"], f'[notify] trigger #{tid} · "{spec["note"]}"'
        if (d / "cancelled").exists():
            self._drop(tid)
            if (d / "cancelled").read_text().strip() == "user":
                self.notifier.add(f"{label} · cancelled by user", trigger=tid)
            self._save(tid, d, st | {"status": "cancelled"})
        elif kind in ("at", "every"):
            if now < st["next"]:
                return
            late = now - st["next"]
            st = st | {"last": now, "fires": st["fires"] + 1}
            if kind == "at":
                text, st["status"] = f"{label} · set {fmt_span(now - spec['created'])} ago", "done"
            else:
                text = f"{label} · every {fmt_span(spec['interval'])} · fire #{st['fires']}"
                k = int((now - spec["start"]) // spec["interval"]) + 1
                st["next"] = spec["start"] + k * spec["interval"]
            if late >= LATE:
                text += f" · late by {fmt_span(late)} (backend was down)"
            self.notifier.add(text, trigger=tid)
            self._save(tid, d, st)
        elif kind == "when":
            if tid in self.results:
                code = self.results.pop(tid)
                if code == 0:
                    self.notifier.add(f"{label} · condition met ({spec['cmd']})", trigger=tid)
                    self._save(tid, d, st | {"status": "done", "last": now, "fires": 1, "last_exit": 0})
                    return
                if code != st["last_exit"]:
                    st = self._save(tid, d, st | {"last_exit": code})
            if spec["deadline"] is not None and now >= spec["deadline"]:
                self._drop(tid)
                self.notifier.add(f"{label} · gave up after {fmt_span(spec['deadline'] - spec['created'])}, "
                                  "condition never met", trigger=tid)
                self._save(tid, d, st | {"status": "expired"})
            elif now >= st["next"] and tid not in self.tasks:
                self.tasks[tid] = asyncio.get_running_loop().create_task(self._check(tid, spec["cmd"]))
                write_json(d / "status.json", st | {"next": now + spec["interval"]})

    def _first(self, spec: dict) -> float:
        if spec["kind"] == "at":
            return spec["at"]
        if spec["kind"] == "when":
            return spec["created"]
        start, n = spec["start"], spec["interval"]
        if start >= spec["created"]:
            return start
        return start + (int((spec["created"] - start) // n) + 1) * n

    def _save(self, tid: int, d: Path, st: dict) -> dict:
        write_json(d / "status.json", st)
        if st["status"] != "active":
            self.finished.add(tid)
        self.events.emit("trigger_update", id=tid, status=st["status"], fires=st["fires"])
        return st

    # --- when checks -------------------------------------------------------
    async def _check(self, tid: int, cmd: str) -> None:
        try:
            p = self.procs[tid] = await asyncio.create_subprocess_exec(
                "sh", "-c", cmd, cwd=self.agent, env=self.env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                code = await asyncio.wait_for(p.wait(), self.check_timeout)
            except TimeoutError:
                self._kill(p)
                code = await p.wait()
            self.results[tid] = code
        except OSError as e:
            log.warning("trigger %s check: %s", tid, e)
            self.results[tid] = 127
        finally:
            self.procs.pop(tid, None)
            self.tasks.pop(tid, None)

    @staticmethod
    def _kill(p: asyncio.subprocess.Process) -> None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def close(self) -> None:
        """Kill every in-flight check (runtime stopping)."""
        for tid in list(self.tasks):
            self._drop(tid)

    def _drop(self, tid: int) -> None:
        """Forget an in-flight check: kill it and discard its result."""
        if p := self.procs.pop(tid, None):
            self._kill(p)
        if t := self.tasks.pop(tid, None):
            t.cancel()
        self.results.pop(tid, None)
