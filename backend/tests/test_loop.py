import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from backend.context import Msg, parse
from backend.executor import Executor
from backend.loop import Agent
from conftest import until


def say(text=""):
    return AIMessage(text, usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110,
                                           "input_token_details": {"cache_read": 40}})


IDLE = "import harness as h\nh.idle()"


class FakeModel:
    def __init__(self, *script):
        self.script, self.inputs = list(script), []

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        r = self.script.pop(0)
        if callable(r):
            r = await r()
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def mk(parts):
    agents = []

    def make(*script, timeout=30.0):
        ex = Executor(parts.agent, parts.notifier, parts.events, parts.metrics, timeout=timeout)
        a = Agent(parts.hdir, "SYSTEM", FakeModel(*script), "m", ex, parts.notifier, parts.events, parts.metrics, 1000)
        parts.notifier.on_new = a.poke
        a.runner = asyncio.create_task(a.run_forever())
        agents.append(a)
        return a

    yield make
    for a in agents:
        a.runner.cancel()


async def idle_after(a, n_calls):
    assert await until(lambda: len(a.model.inputs) >= n_calls and a.state == "idle" and not a.notifier.has_pending())


async def test_idle_until_notified_then_stops_after_h_idle(parts, mk):
    a = mk(say(IDLE))
    await asyncio.sleep(0.2)
    assert a.model.inputs == []
    parts.notifier.add("[notify] msg #1")
    await idle_after(a, 1)
    sent = a.model.inputs[0]
    assert sent[0].content == "SYSTEM" and isinstance(sent[1], HumanMessage) and sent[1].content == "[notify] msg #1"
    assert a.messages[:2] == [Msg("user", "[notify] msg #1"), Msg("assistant", IDLE)]
    assert a.messages[2].role == "tool" and a.messages[2].content.startswith("exit 0")
    assert parse((parts.hdir / "context.md").read_text()) == a.messages
    assert [e["state"] for e in parts.of("state")] == ["thinking", "executing", "idle"]
    assert parts.of("code")[0]["code"] == IDLE and not parts.of("llm_reasoning")
    assert parts.metrics.snapshot()["calls"]["main"] == 1 and parts.metrics.snapshot()["tokens"]["cached"] == 40


async def test_reply_runs_as_code_and_result_returns_as_user_turn_with_readout(parts, mk):
    a = mk(say("print(6*7)"), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    sent = a.model.inputs[1]
    assert isinstance(sent[2], AIMessage) and sent[2].content == "print(6*7)" and not sent[2].tool_calls
    res = sent[-1]
    assert isinstance(res, HumanMessage) and res.content.startswith("exit 0")
    assert "42" in res.content and "[context] " in res.content and "/ 1.0k tokens" in res.content
    assert [m.role for m in a.messages] == ["user", "assistant", "tool", "assistant", "tool"]
    assert a.messages[1] == Msg("assistant", "print(6*7)")
    assert parts.of("code")[0]["code"] == "print(6*7)" and "42" in parts.of("run_result")[0]["output"]
    assert [e["state"] for e in parts.of("state")] == ["thinking", "executing", "thinking", "executing", "idle"]


async def test_fenced_reply_runs_its_inner_code(parts, mk):
    a = mk(say("```python\nprint(6*7)\n```"), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    assert a.messages[1] == Msg("assistant", "print(6*7)") and "42" in a.messages[2].content


async def test_prose_reply_fails_as_syntax_error_and_the_loop_continues(parts, mk):
    a = mk(say("Sure, I will check the data."), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    assert "SyntaxError" in a.messages[2].content and a.messages[3] == Msg("assistant", IDLE)


async def test_empty_reply_runs_nothing_and_asks_again(parts, mk):
    a = mk(say(""), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    assert [m.role for m in a.messages] == ["user", "tool", "assistant", "tool"]
    assert a.messages[1].content.startswith("[empty reply] nothing was run")
    assert a.model.inputs[1][-1].content.startswith("[notify] go\n\n[empty reply]")  # merged into one user turn
    assert [p.name for p in (parts.hdir / "runs").glob("*.py")] == ["1.py"]


async def test_notification_during_run_is_delivered_in_tool_result(parts, mk):
    a = mk(say("import time; time.sleep(1)"), say(IDLE))
    parts.notifier.add("[notify] first")
    assert await until(lambda: a.state == "executing")
    parts.notifier.add("[notify] second")
    await idle_after(a, 2)
    assert "[notify] second" in a.messages[2].content
    assert [m.role for m in a.messages].count("user") == 1


async def test_notification_during_idle_turn_stays_pending_and_wakes_agent_again(parts, mk):
    async def slow():
        parts.notifier.add("[notify] late")
        return say(IDLE)
    a = mk(slow, say(IDLE))
    parts.notifier.add("[notify] early")
    await idle_after(a, 2)
    assert [m.content for m in a.messages if m.role == "user"] == ["[notify] early", "[notify] late"]
    assert "[notify] late" not in a.messages[2].content


async def test_context_edit_replaces_messages_with_receipt(parts, mk):
    edit = ("from pathlib import Path\n"
            "Path('.harness/context.md').write_text('[[CTX_TURN 0 role=user]]\\nsummary: user wants X\\n')")
    a = mk(say("print('x' * 4000)"), say(edit), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 3)
    assert a.messages[0] == Msg("user", "summary: user wants X")
    assert [m.role for m in a.messages] == ["user", "assistant", "tool", "assistant", "tool"]
    assert "[context edited] 3 → 1 turns" in a.messages[2].content
    ce = parts.of("context_edit")[0]
    assert ce["ok"] and ce["before"] > ce["after"] and ce["n"] == 1
    snaps = parts.hdir / "context-edits"
    assert (snaps / "1.after.md").read_text() == "[[CTX_TURN 0 role=user]]\nsummary: user wants X\n"  # raw, not re-rendered
    before = (snaps / "1.before.md").read_text()
    assert before.startswith("[[CTX_TURN 0 role=user]]\n[notify] go") and "x" * 4000 in before
    assert parts.metrics.snapshot()["context"]["edits"] == 1 and parts.metrics.snapshot()["context"]["freed"] > 900


async def test_broken_context_edit_is_discarded(parts, mk):
    (parts.hdir / "context-edits").mkdir(parents=True)
    (parts.hdir / "context-edits/1.after.md").write_text("from a previous process")
    a = mk(say("open('.harness/context.md', 'w').write('garbage')"), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    assert a.messages[0] == Msg("user", "[notify] go")
    assert "[context edit rejected:" in a.messages[2].content
    assert parse((parts.hdir / "context.md").read_text()) == a.messages
    ce = parts.of("context_edit")[0]
    assert not ce["ok"] and ce["n"] == 2  # numbering survives restarts, counts rejected edits too
    assert (parts.hdir / "context-edits/2.after.md").read_text() == "garbage"
    assert parse((parts.hdir / "context-edits/2.before.md").read_text()) == [Msg("user", "[notify] go")]


async def test_stop_cancels_run_and_goes_idle(parts, mk):
    a = mk(say("import time; time.sleep(2)"))
    parts.notifier.add("[notify] go")
    assert await until(lambda: a.state == "executing")
    a.stop()
    assert await until(lambda: a.state == "idle")
    assert [m.role for m in a.messages] == ["user", "assistant", "tool"]
    assert a.messages[2].content.startswith("[stopped by user]")
    assert await until(parts.notifier.has_pending, tick=a.executor.poll)  # run continued as a job


async def test_model_error_emits_error_and_goes_idle(parts, mk):
    a = mk(RuntimeError("context length exceeded"), say(IDLE))
    parts.notifier.add("[notify] go")
    assert await until(lambda: parts.of("error"))
    assert "context length exceeded" in parts.of("error")[0]["text"]
    assert await until(lambda: a.state == "idle")
    parts.notifier.add("[notify] again")
    await idle_after(a, 2)
    assert a.messages[-2] == Msg("assistant", IDLE)


async def test_restart_restores_context_and_delivers_pending(parts, mk):
    (parts.hdir / "context.md").write_text("[[CTX_TURN 0 role=user]]\nold\n\n[[CTX_TURN 1 role=assistant]]\nok\n")
    parts.notifier.add("[notify] while down")
    a = mk(say(IDLE))
    await idle_after(a, 1)
    assert [m.content for m in a.messages[:4]] == ["old", "ok", "[notify] while down", IDLE]


async def test_focus_stubs_readout_and_idle_requeues_inline(parts, mk):
    import time
    from harness import write_json
    from backend.notify import msg_stub
    d = parts.hdir / "inbox" / "1"
    (d / "files").mkdir(parents=True)
    write_json(d / "message.json", {"id": 1, "text": "march spike?", "ts": 0, "attachments": []})
    write_json(parts.hdir / "focus.json", {"until": time.time() + 23 * 60 + 30})
    a = mk(say(IDLE), say(IDLE))
    parts.notifier.add(msg_stub(1, 12, 0), msg=1)
    await idle_after(a, 2)
    assert a.model.inputs[0][1].content == msg_stub(1, 12, 0)
    assert a.model.inputs[1][-1].content.endswith("\n\n[msg #1 from user · 0 attachments]\nmarch spike?")
    assert not (parts.hdir / "focus.json").exists() and (d / "opened").exists()


async def test_readout_shows_focus_left(parts, mk):
    import time
    from harness import write_json
    write_json(parts.hdir / "focus.json", {"until": time.time() + 23 * 60 + 30})
    a = mk(say("print(1)"), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    assert "%) · focus 23m left" in a.model.inputs[1][-1].content


async def test_deleted_inbox_message_does_not_kill_loop(parts, mk):
    from backend.notify import msg_stub
    a = mk(say(IDLE), say(IDLE))
    parts.notifier.add(msg_stub(9, 3, 0), msg=9)  # no inbox/9 on disk
    await idle_after(a, 1)
    assert a.model.inputs[0][1].content == msg_stub(9, 3, 0)
    parts.notifier.add("[notify] next")
    await idle_after(a, 2)


async def test_loop_survives_bomb_and_garbage_images(parts, mk, monkeypatch):
    from PIL import Image
    from harness import write_json
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # 2× over → DecompressionBombError
    d = parts.hdir / "inbox/1/files"
    d.mkdir(parents=True)
    Image.new("RGB", (20, 20)).save(d / "bomb.png")
    (d / "junk.png").write_bytes(b"\x89PNG\r\n\x1a\n garbage")
    write_json(d.parent / "message.json", {"id": 1, "text": "see", "ts": 0, "attachments": ["bomb.png", "junk.png"]})
    a = mk(say("import harness as h\nh.look('.harness/inbox/1/files/bomb.png')"), say(IDLE))
    parts.notifier.add("[notify] msg #1", msg=1)
    await idle_after(a, 2)
    text = lambda c: c if isinstance(c, str) else "\n".join(p.get("text", "") for p in c)  # noqa: E731
    user, tool = text(a.model.inputs[1][1].content), text(a.model.inputs[1][-1].content)
    assert "[image unreadable: .harness/images/1.png]" in user and "[image unreadable: .harness/images/2.png]" in user
    assert "[image unreadable: .harness/images/3.png]" in tool
    assert a.messages[-2] == Msg("assistant", IDLE)


async def test_readout_after_look_counts_the_image(parts, mk):
    from PIL import Image
    from backend.context import render, tokens
    Image.new("RGB", (300, 100)).save(parts.agent / "a.png")  # 40 image tokens
    a = mk(say("import harness as h\nh.look('a.png')"), say(IDLE))
    parts.notifier.add("[notify] go")
    await idle_after(a, 2)
    body = a.messages[2].content
    out, readout = body.split("\n\n[context] ")
    want = len("SYSTEM" + render(a.messages[:2])) // 4 + len(out) // 4 + 40
    assert readout.startswith(f"{want} / ") and tokens(out, parts.agent) == len(out) // 4 + 40
