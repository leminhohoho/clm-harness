"""Append-only event log with live WebSocket fan-out, plus the state.json store."""

import asyncio
import json
import os
import time
import zlib
from pathlib import Path

from harness import append_jsonl, write_json


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


class State:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = json.loads(path.read_text()) if path.exists() else {}

    def save(self) -> None:
        write_json(self.path, self.data)


def tail(path: Path, state: State, key: str) -> list[dict]:
    """New complete JSONL rows since the byte offset in state[key].

    state[key + "_last"] = [length, crc32, max ts] of the consumed line ending at that offset. If it no longer matches,
    the agent rewrote the file: rescan it and keep only rows newer than every row already consumed."""
    if not path.exists():
        return []
    pos, (n, crc, hw) = state.data.get(key, 0), state.data.get(key + "_last", (0, 0, 0))
    with open(path, "rb") as f:
        f.seek(pos - n)
        data = f.read()
        moved = pos > os.fstat(f.fileno()).st_size or zlib.crc32(data[:n]) != crc
        if moved:
            f.seek(0)
            data, pos = f.read(), 0
        else:
            data = data[n:]
    end = data.rfind(b"\n") + 1
    if not end:
        return []
    chunk = data[:end]
    rows = [r for r in (json.loads(l) for l in chunk.splitlines() if l.strip()) if not moved or r["ts"] > hw]
    line = chunk[chunk.rfind(b"\n", 0, end - 1) + 1:]
    state.data[key], state.data[key + "_last"] = pos + end, [len(line), zlib.crc32(line), max([hw] + [r["ts"] for r in rows])]
    state.save()
    return rows


class Events:
    def __init__(self, path: Path):
        self.path = path
        rows = read_jsonl(path)
        self.seq = rows[-1]["seq"] if rows else 0
        self.subs: set[asyncio.Queue] = set()

    def emit(self, type: str, **data) -> dict:
        self.seq += 1
        ev = {"seq": self.seq, "ts": time.time(), "type": type, **data}
        append_jsonl(self.path, ev)
        self.publish(ev)
        return ev

    def publish(self, msg: dict) -> None:
        """Push to live subscribers without persisting (ephemeral, e.g. metrics)."""
        for q in self.subs:
            q.put_nowait(msg)

    def since(self, seq: int) -> list[dict]:
        return [e for e in read_jsonl(self.path) if e["seq"] > seq]

    def page(self, before: int | None, limit: int, types: set[str] | None) -> dict:
        """Last `limit` events with seq < before (matching `types`), ascending; user_message rows get `opened`,
        answered agent_message rows get `reply` {msg, data, ts}."""
        rows = read_jsonl(self.path)
        opened = {e["id"] for e in rows if e["type"] == "message_opened"}
        replies = {e["id"]: {"msg": e["msg"], "data": e["data"], "ts": e["ts"]} for e in rows if e["type"] == "message_replied"}
        hits = [e for e in rows if (before is None or e["seq"] < before) and (types is None or e["type"] in types)]
        out = hits[-limit:]
        for e in out:
            if e["type"] == "user_message":
                e["opened"] = e["id"] in opened
            elif e["type"] == "agent_message" and e["id"] in replies:
                e["reply"] = replies[e["id"]]
        return {"events": out, "more": len(hits) > len(out)}

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subs.discard(q)
