"""Notification log with a persisted delivery cursor (state.json `delivered`)."""

import json
import time
from collections.abc import Callable
from pathlib import Path

from harness import add_image, append_jsonl

from .events import Events, State, read_jsonl


def fmt_chars(n: int) -> str:
    return f"{n / 1000:.1f}k chars" if n >= 1000 else f"{n} chars"


def fmt_dur(s: float) -> str:
    s = int(s)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def msg_stub(i: int, chars: int, n_att: int) -> str:
    return f"[notify] msg #{i} from user · {fmt_chars(chars)} · {n_att} attachment{'' if n_att == 1 else 's'}"


def reply_stub(i: int, sid: int, fields: int) -> str:
    return f"[notify] msg #{i} from user · reply to send #{sid} · {fields} field{'' if fields == 1 else 's'}"


def stub_for(i: int, m: dict) -> str:
    """The stub for inbox message `i` given its message.json."""
    if m.get("reply_to") is not None:
        return reply_stub(i, m["reply_to"], len(m.get("data") or {}))
    return msg_stub(i, len(m["text"]), len(m["attachments"]))


def job_stub(i: int, code: int, dur: float) -> str:
    return f"[notify] job #{i} finished · exit {code} · {fmt_dur(dur)} · log .harness/jobs/{i}/out.log"


CAP = 4000


def fmt_size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{round(n / 1024)} KB" if n >= 1024 else f"{n} B"


def lost_stub(i: int) -> str:
    return f"[notify] job #{i} lost (backend restarted)"


class Notifier:
    def __init__(self, path: Path, state: State, events: Events, on_new: Callable[[], None] = lambda: None):
        self.path, self.state, self.events, self.on_new = path, state, events, on_new
        rows = read_jsonl(path)
        self.seq = rows[-1]["seq"] if rows else 0
        delivered = state.data.get("delivered", 0)
        self.pending = [r for r in rows if r["seq"] > delivered]

    def add(self, text: str, **data) -> int:
        self.seq += 1
        row = {"seq": self.seq, "ts": time.time(), "text": text, **data}
        append_jsonl(self.path, row)
        self.pending.append(row)
        self.events.emit("notification", nseq=self.seq, text=text)
        self.on_new()
        return self.seq

    def has_pending(self) -> bool:
        return bool(self.pending)

    def focus_until(self) -> float | None:
        """End time while focused. Seeing focus over (expired or removed) with stubbed messages ends it."""
        try:
            until = json.loads((self.path.parent / "focus.json").read_text())["until"]
        except (OSError, ValueError, KeyError, TypeError):
            until = None
        if until is not None and until > time.time():
            return until
        if until is not None or self.state.data.get("stubbed"):
            self.end_focus()
        return None

    def end_focus(self) -> None:
        """Drop the focus file and re-queue (once) each message stubbed during focus that is still unopened."""
        (self.path.parent / "focus.json").unlink(missing_ok=True)
        ids = self.state.data.pop("stubbed", [])
        self.state.save()
        for i in ids:
            d = self.path.parent / "inbox" / str(i)
            try:
                if not (d / "opened").exists():
                    m = json.loads((d / "message.json").read_text())
                    self.add(stub_for(i, m), msg=i)
            except (OSError, ValueError, KeyError, TypeError):
                continue  # message removed or corrupted: nothing to re-send

    def _inline(self, i: int) -> str:
        d = self.path.parent / "inbox" / str(i)
        m = json.loads((d / "message.json").read_text())
        names = m["attachments"]
        about = (f"reply to send #{m['reply_to']}" if m.get("reply_to") is not None
                 else f"{len(names)} attachment{'' if len(names) == 1 else 's'}")
        lines = [f"[msg #{i} from user · {about}]"]
        if text := m["text"]:
            more = f"… {fmt_chars(len(text) - CAP).replace(' chars', ' more chars')} · h.inbox[{i}].text"
            lines.append(text if len(text) <= CAP else text[:CAP] + more)
        if names:
            lines.append("attachments: " + ", ".join(
                f".harness/inbox/{i}/files/{n} ({fmt_size((d / 'files' / n).stat().st_size)})" for n in names))
        for n in names:  # image attachments are shown directly (normalized when first sent)
            try:
                lines.append(add_image(d / "files" / n, self.path.parent))
            except ValueError:
                continue  # not an image: path only
        (d / "opened").touch()
        return "\n".join(lines)

    def deliver(self) -> list[str]:
        focused = self.focus_until() is not None
        rows, self.pending = self.pending, []
        if not rows:
            return []
        out = []
        for r in rows:
            i = r.get("msg")
            if i is None:
                out.append(r["text"])
            elif focused:
                self.state.data.setdefault("stubbed", []).append(i)
                out.append(r["text"])
            else:
                try:
                    out.append(self._inline(i))
                except (OSError, ValueError, KeyError, TypeError):
                    out.append(r["text"])  # inbox files gone or corrupted: fall back to the stub
        self.state.data["delivered"] = rows[-1]["seq"]
        self.state.save()
        return out
