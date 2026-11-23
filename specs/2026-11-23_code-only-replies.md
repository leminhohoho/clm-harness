# Code-only replies: the model's reply is the program — design

Status: approved · 2026-11-23

## 1. Intent

The agent runs Python through a `python` tool call, and the reply text next to the call is free prose. Two habits follow:

- **Mid-run:** the agent writes prose plus a tool call. The prose goes only to the trace (`llm_reasoning`); the user never sees it.
- **Final turn:** the agent ends with a text-only reply that reads like an answer to the user. Nobody receives it, because the user only gets what `h.send` delivers.

In clm-harness the agent reaches the user only through the harness (`h.send`), so prose replies are wasted at best and misleading at worst. The fix is to remove the prose channel: the model's whole reply **is** Python source, the harness runs it as is, and there is no tool call.

## 2. Goals / non-goals / anti-goals

Goals
- The model gets no tools. Its reply text, minus one optional outer code fence, is written to `.harness/runs/<n>.py` and run exactly like today's tool-call code.
- The run's result goes back as the next turn, with the same body as today: output, `[context]` readout, focus, notifications, edit receipt.
- A turn ends only when a run calls `h.idle()`. After that run finishes, the agent goes idle until a new notification arrives.
- `context.md` stores assistant turns as plain code, and existing contexts are migrated once.

Non-goals
- A cap on runs per turn (deferred by the user: "h.idle() only for now").
- Showing the provider's separate reasoning tokens. `ChatOpenAI` doesn't surface them today, and this change doesn't either.
- Frontend changes. Trace cards are already built from `code` and `run_result` events, and old `llm_reasoning` events keep rendering.
- A persistent REPL. Every run stays a fresh `uv run python` process.

Anti-goals
- Any reply that can end a turn without code saying so (text-only, empty, or `pass`).
- A shim that keeps parsing the old `[[CODE]]` format forever.
- A reply that silently runs nothing: every reply either runs or tells the agent why it didn't.

## 3. Constraints

- The `harness` lib talks to the backend only through files in `$HARNESS_DIR` plus process env.
- Gateway: deepseek models on `/chat/completions`. An empty message body gets a 400 "Request validation failed". [INFERENCE] DeepSeek reasoner models have rejected consecutive same-role messages, so adjacent same-role messages are merged before sending.
- `Agent.__init__` moves a `context.md` that fails to parse to `context.md.broken`. So migration must run before the new backend starts.
- Deploy backend changes only while every agent is idle.
- TDD, minimal code, no auto-commit, no subagents.

## 4. Approaches

How the code is carried

| Approach | Trade-off | Outcome |
|---|---|---|
| **A. Plain completion: the reply text is the code.** No tools bound. Strip one outer fence if present; anything else that isn't valid Python fails with a `SyntaxError`, and that error is fed back. | Removes the prose channel entirely. Comments become the only visible reasoning. | **Chosen (user)** |
| B. Keep the tool, force it (`tool_choice="required"`), ignore `content` | Prose can still be generated next to the call, and the provider decides the format. The final text-only turn just becomes a forced dummy call. | Rejected |
| C. RLM-style: prose with ```` ```repl ```` blocks extracted by regex ([alexzhang13/rlm](https://github.com/alexzhang13/rlm) `rlm/utils/parsing.py`) | Keeps prose, which is exactly the habit being removed. | Rejected |

How a turn ends

| Approach | Trade-off | Outcome |
|---|---|---|
| **`h.idle()` from code** (like prime-agent's `rlm.end_turn()`, which sets a terminate flag on the tool result) | Explicit and visible in the trace. If the agent forgets, it keeps looping (no cap for now). | **Chosen (user)** |
| `h.again()` to continue, otherwise stop | Multi-step work has to opt in on every step, so turns end too early. | Rejected |
| Empty reply or `pass` means idle | Fragile: a degenerate reply puts the agent to sleep (prime-agent forbids no-op cells as an idle signal). | Rejected |
| Run cap per turn (RLM `max_iterations=30`, prime-agent `--autonomous-max-turns`) | Guards against runaway loops, but could cut off real long work. | Deferred |

## 5. File tree (overview of changes)

```
clm-harness/
├── specs/
│   └── 2026-11-23_code-only-replies.md   # this document
├── lib/
│   ├── src/harness/__init__.py           # + idle(): touch runs/$HARNESS_RUN.idle; raises outside a run
│   └── tests/test_harness.py             # + idle writes flag / raises without HARNESS_RUN
└── backend/
    ├── src/backend/
    │   ├── app.py                        # − TOOL, − bind_tools: plain ChatOpenAI
    │   ├── context.py                    # Msg loses .code; − [[CODE]] markers, − pairing/folding;
    │   │                                 #   ParseError on empty assistant turn; to_langchain: tool → HumanMessage,
    │   │                                 #   adjacent same-role messages merged
    │   ├── executor.py                   # run(code) → (output, idle); per-run env HARNESS_RUN=<n>
    │   ├── loop.py                       # reply → strip fence → run; idle flag ends work();
    │   │                                 #   empty reply → note, nothing run; − llm_reasoning, − invalid-call branch
    │   └── prompts/system.md             # "How you act" rewritten; h.idle row; context format; wording
    └── tests/
        ├── test_app.py                   # default_model sends no tools
        ├── test_context.py               # new render/parse/to_langchain contract
        ├── test_executor.py              # HARNESS_RUN env; idle flag reported
        └── test_loop.py                  # code-only replies, h.idle ends turn, fence, empty reply
```

The one-off migration script runs on the remote during deploy and is not committed (§6.7).

## 6. Design

### 6.1 Model (`app.py`)
`default_model` returns `ChatOpenAI(...)` without `.bind_tools([TOOL])`, and `TOOL` is deleted. `PATCH /api/profiles/{name}` builds models through the same factory, so model swaps need no other change.

### 6.2 `h.idle()` (lib)
```python
def idle() -> None:
    """End the turn after this run: no further model call until a new notification."""
    run = os.environ.get("HARNESS_RUN")
    if not run:
        raise RuntimeError("h.idle() only works inside an agent run")
    (_dir() / "runs" / f"{run}.idle").touch()
```
- Added to `__all__`.
- Calling it twice is harmless.
- Jobs started with `h.spawn` from a run inherit `HARNESS_RUN`. If one calls `idle()` after that run returned, the flag is never read again, which is harmless.

### 6.3 Executor (`executor.py`)
`run(code) -> tuple[str, bool]`:
- It writes `runs/<n>.py` as today and starts the job with `env=self.env | {"HARNESS_RUN": str(n)}`.
- `idle` is `(runs/<n>.idle).exists()`, checked when `run` returns, on finish **or** detach. A run that detaches before calling `h.idle()` doesn't end the turn; the prompt says so.
- On cancel (user stop), it detaches and re-raises as today; the turn ends anyway.

### 6.4 Loop (`loop.py`, `Agent.work`)
```
resp  = await model.ainvoke(to_langchain(...))
code  = unfence(_text(resp.content))
if not code:
    append Msg("tool", "[empty reply] nothing was run; reply with Python code only, call h.idle() to end the turn")
    continue                                        # no assistant turn stored (empty body → gateway 400)
emit code; state executing
out, idle = await executor.run(code)               # CancelledError: append call + STOPPED, re-raise (as today)
emit run_result; receipt = _sync_edit()
append Msg("assistant", code); append Msg("tool", body)   # body exactly as today
if idle: return
```
- `unfence`: if the stripped reply is exactly one fenced block (```` ```python ````, ```` ```py ```` or a bare ```` ``` ````), return its inner text. Otherwise return the reply unchanged, so prose plus a fence becomes a `SyntaxError` from the run itself.
- `llm_reasoning` is no longer emitted, and the `invalid_tool_calls` branch is removed.
- Usage and metrics stay as they are.
- The `[context]` token count stays as it is (assistant and tool counted apart).

### 6.5 Context (`context.py`)
- `Msg(role, content)`: the `code` field is removed.
- `ROLES` stays `("user", "assistant", "tool")`. In this file, "tool" now means "a run's result".
- `render`: `[[CTX_TURN i role=r]]\n<escaped body>\n`. Only `[[CTX_TURN` is a marker, so `_MARK` shrinks to it. Escaping and unescaping keep their current backslash rule.
- `parse`: splits on headers, checks roles, and raises `ParseError` on an empty user **or assistant** turn.
  - The pairing and folding pass and `_fold` are deleted. Without tool-call ids, an unanswered call or an orphan result is valid.
- `to_langchain`:
  - user and tool → `HumanMessage(expand(content))`, where an empty tool body becomes `(no output)`;
  - assistant → `AIMessage(content)`;
  - then adjacent messages of the same type are merged into one: string contents joined with a blank line, and if either side is an image-part list, both become part lists and are concatenated;
  - the `[context start]` prefix rule stays.

### 6.6 System prompt (`prompts/system.md`)
- **"How you act"** (lines 5–13) is replaced:
  - every reply is Python source and nothing else, with no prose and no fences;
  - it is written to `.harness/runs/<n>.py` and run as a fresh `uv run python` process in the agent folder, and its result arrives as the next message;
  - use `#` comments for reasoning, which only the trace shows;
  - the user sees only what `h.send` delivers;
  - a reply that isn't valid Python fails with a `SyntaxError`.
  - The bullets about no REPL, uv deps, result shape, foreground limit and `h.spawn` stay, with "call" changed to "run".
- **Ending a turn:** you keep working run after run until a run calls `h.idle()`; then you go idle until a new notification. Call it from a run that finishes quickly, because a run that detaches first doesn't end the turn.
- **API table:** add the row `h.idle()`: end the turn after this run.
- **Line 43:** "delivered after your next tool call" becomes "delivered with your next run's result".
- **Context format paragraph (line 102):** an assistant turn is your code verbatim, and a `tool` turn is a run's result. Drop the `[[CODE]]` and pairing sentences.
- **Working style, last bullet:** "When … nothing left to do, call `h.idle()`."

### 6.7 Migration (one-off, during deploy, not committed)
With the backend stopped, a throwaway script rewrites every `DATA_DIR/*/.harness/context.md`, keeping a `.pre-code-only` copy. It uses the old parse rules:
- assistant with `[[CODE]]`: prose becomes `# `-prefixed comment lines, then the code;
- assistant with prose only: comment lines, then `import harness as h\nh.idle()`;
- old marker escapes (`\[[CODE]]`, `\[[/CODE]]`) are unescaped, and `\[[CTX_TURN` is kept;
- user and tool turns are kept unchanged.

The script then checks that every result passes the new `parse` before the backend starts, following the existing deploy recipe: `compose stop backend` → `compose run --rm --no-deps -T backend …` → `compose up -d backend`.

## 7. Tests (TDD)

- **lib:** `idle()` touches `runs/<n>.idle` under `HARNESS_DIR`; it raises `RuntimeError` without `HARNESS_RUN`.
- **executor:**
  - the run sees `HARNESS_RUN=<n>`;
  - `(out, True)` when the code calls `h.idle()`, `(out, False)` otherwise;
  - a detached run that hasn't called it returns `False`.
- **context:**
  - render/parse round-trip with marker-like lines in bodies;
  - empty assistant turn → `ParseError`;
  - an orphan tool turn survives parse;
  - `to_langchain` has no `ToolMessage`/`tool_calls`, and adjacent human messages (tool result + new user message, including image parts) are merged.
- **loop:**
  - a reply is run as code and the result comes back as a human turn;
  - the loop continues until a run calls `h.idle()`, then goes idle;
  - a fenced reply runs its inner code;
  - prose produces a `SyntaxError` result and the loop continues;
  - an empty reply runs nothing, appends the note, and calls the model again;
  - stop during a run behaves as today.
  - Existing tests that pin tool-call or `llm_reasoning` behaviour are rewritten to this contract.
- **app:** the `default_model` payload contains no `tools`.

## 8. Left to the builder

- Exact wording of the prompt paragraphs, within §6.6.
- Helper names (`unfence`, the merge helper) and where they live.
- The migration script's code.

## 9. Calls made in this draft (not discussed)

- No run cap, per the user's decision. A forgetful agent loops until its context budget runs out.
- An empty reply is not stored as an assistant turn (an empty body gets a gateway 400). Instead a note turn is appended and the loop continues.
- The idle flag is checked when `run` returns, so `h.idle()` inside a run that detaches doesn't end the turn.
- `h.idle()` raises outside a run instead of doing nothing.
- The `tool` role name stays in `context.md` and now means "run result". Renaming it would add migration churn for no gain.
- Adjacent same-role messages are merged before each model call (gateway safety).
- One-off migration of live contexts that turns prose into comments, rather than a permanent old-format parser.
