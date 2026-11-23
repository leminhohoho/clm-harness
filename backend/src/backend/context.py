"""CLM context file: render the editable message list to text and parse it back."""

import difflib
import re
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pathlib import Path

from . import images

ROLES = ("user", "assistant", "tool")  # assistant: code the agent ran; tool: that run's result
_HEADER = re.compile(r"^\[\[CTX_TURN \d+ role=(\w+)\]\][ \t]*$\n?", re.M)
_MARK = r"\[\[CTX_TURN"


class ParseError(ValueError):
    pass


@dataclass
class Msg:
    role: str
    content: str

    def __post_init__(self):
        self.content = self.content.strip("\n")


def _esc(s: str) -> str:
    return re.sub(rf"^(\\*{_MARK})", r"\\\1", s, flags=re.M)


def _unesc(s: str) -> str:
    return re.sub(rf"^\\(\\*{_MARK})", r"\1", s, flags=re.M)


def render(msgs: list[Msg]) -> str:
    return "\n".join(f"[[CTX_TURN {i} role={m.role}]]\n{_esc(m.content)}\n" for i, m in enumerate(msgs))


def parse(text: str) -> list[Msg]:
    parts = _HEADER.split(text)
    if parts[0].strip():
        raise ParseError("text before the first [[CTX_TURN i role=…]] header")
    msgs = []
    for role, body in zip(parts[1::2], parts[2::2]):
        if role not in ROLES:
            raise ParseError(f"unknown role {role!r} (expected user, assistant or tool)")
        body = body.strip("\n")
        if role != "tool" and not body.strip():
            raise ParseError(f"empty {role} turn (the model API rejects empty messages)")
        msgs.append(Msg(role, _unesc(body)))
    return msgs


def tokens(text: str, base: Path | None = None) -> int:
    """Cheap token estimate (~4 chars/token) plus image markers resolved against the agent folder `base`."""
    return len(text) // 4 + (images.estimate(text, base) if base else 0)


def diff_lines(before: str, after: str) -> list[dict]:
    """Line diff in file order; a replaced block lists its removed lines before its added ones."""
    a, b = before.splitlines(), after.splitlines()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            out += [{"op": " ", "text": t} for t in a[i1:i2]]
            continue
        out += [{"op": "-", "text": t} for t in a[i1:i2]] + [{"op": "+", "text": t} for t in b[j1:j2]]
    return out


def _parts(c: str | list[dict]) -> list[dict]:
    return [{"type": "text", "text": c}] if isinstance(c, str) else c


def to_langchain(system: str, msgs: list[Msg], base: Path | None = None) -> list[BaseMessage]:
    """User and tool turns are human messages, assistant turns AI messages; neighbours of one kind are merged
    (strict APIs reject consecutive same-role messages). `base` = agent folder: image markers in user/tool turns
    become image parts (None: left as text)."""
    expand = (lambda s: images.parts(s, base)) if base else (lambda s: s)
    out: list[BaseMessage] = [SystemMessage(system)]
    if not msgs or msgs[0].role == "assistant":
        out.append(HumanMessage("[context start]"))
    for m in msgs:
        msg = AIMessage(m.content) if m.role == "assistant" else HumanMessage(expand(m.content or "(no output)"))
        if type(out[-1]) is not type(msg):
            out.append(msg)
        elif isinstance(prev := out[-1].content, str) and isinstance(msg.content, str):
            out[-1] = type(msg)(f"{prev}\n\n{msg.content}")
        else:
            out[-1] = type(msg)(_parts(prev) + _parts(msg.content))
    return out
