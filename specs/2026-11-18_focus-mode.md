# Focus mode: messages arrive inline unless the agent is focused — design

Status: draft for approval · 2026-11-18 · first of five planned features (focus mode → triggers → images → HTML messages → context graph)

## 1. Intent

Unless it has been tuned for it, the agent tends to work silently. Every user message reaches it as a one-line stub (`[notify] msg #12 from user · 3.4k chars · 1 attachment`), and a busy agent leaves stubs unopened, so the user hears nothing back. How a message is delivered should depend on how busy the agent is:

- **Normal (default):** a message arrives with its content inlined, so the agent cannot miss it.
- **Focus mode:** the agent opts in, with a timeout, while doing heavy work. While focus is on, messages arrive as today's stubs.

## 2. Goals / non-goals / anti-goals

Goals
- Out of focus, a message is delivered with its text inlined (capped) and its attachments listed by path and size. Delivering it this way marks it opened.
- The agent enters focus with `h.focus(minutes)` and leaves early with `h.focus(0)`. Focus ends on its own when the timeout expires or when the agent goes idle.
- When focus ends, each message that was delivered as a stub during focus and is still unopened is delivered again, inlined. This happens once per message.
- The agent sees how much focus time is left in the `[context]` readout. The UI status bar shows it as well.

Non-goals
- Showing images to the model. Attachments stay paths here; that is the images project.
- Changing how job notifications look, or the inbox/attachment storage.
- Any user-side control over focus.

Anti-goals
- A pasted 50k-char log landing in context whole.
- A message sent during focus that is never seen in full.
- A second model tool (the agent keeps exactly one tool, `python`).

## 3. Constraints

- The `harness` lib talks to the backend only through files in `$HARNESS_DIR`.
- Whether a message is inlined is decided at **delivery** time, not arrival, because focus can start or end in between.
- `system.md` and other backend files have uncommitted edits made by someone else (the `.harness/` read-only paragraph and others). Edit around them and never stage them.
- TDD, minimal code, no auto-commit.

## 4. Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| **A. Focus file, rendered at delivery.** `h.focus()` writes or deletes `.harness/focus.json`. `Notifier.deliver()` renders each `msg=<id>` row as inline or stub depending on focus. | Small, fits the file-only lib contract, testable in pytest. The agent could edit the file by hand, which is harmless. | **Chosen** |
| B. Second model tool `focus(minutes)` | Breaks the one-tool design that `to_langchain`, the context format and the prompt assume. | Rejected |
| C. Store stub and inline text at arrival, pick one at delivery | Stored text goes stale, and "mark opened" happens in the wrong place. | Rejected |

## 5. File tree (overview of changes)

```
clm-harness/
├── specs/
│   └── 2026-11-18_focus-mode.md        # this document
├── lib/
│   ├── src/harness/__init__.py         # + focus(minutes): write/remove .harness/focus.json {until}
│   └── tests/test_harness.py           # + focus file written / removed
├── backend/
│   ├── src/backend/
│   │   ├── notify.py                   # deliver() renders msg rows inline|stub; focus_until(); end_focus() re-queues
│   │   ├── loop.py                     # idle → end_focus(); [context] readout gains "· focus Nm left"
│   │   ├── profiles.py                 # poll(): expire focus, push focus into metrics
│   │   ├── metrics.py                  # live focus → snapshot agent.focus
│   │   └── prompts/system.md           # notifications section: inline by default, focus mode
│   └── tests/
│       ├── test_events_notify.py       # inline/stub/cap/opened/re-queue cases
│       └── test_loop.py                # idle ends focus and wakes with re-queued messages
└── frontend/src/
    ├── derive.ts                       # metrics type: agent.focus
    └── App.tsx                         # status: "focus · 23m" next to the state
```

## 6. Design

**Focus state.** `.harness/focus.json` = `{"until": <unix ts>}`. Focus is on while the file exists and `until` is still in the future. `h.focus(m)` with `m > 0` writes it atomically (`write_json`); `h.focus(0)` removes it.

**Delivery** (`Notifier.deliver`). Notification rows keep their stored stub `text`. Rows carrying `msg=<id>`:
- *in focus:* deliver the stored stub and record the id under `state.data["stubbed"]`.
- *out of focus:* read `inbox/<id>/message.json`, touch `inbox/<id>/opened`, and deliver:

  ```
  [msg #12 from user · 2 attachments]
  here's the quarterly data, can you check the spike in March?
  attachments: .harness/inbox/12/files/q1.csv (48 KB), .harness/inbox/12/files/chart.png (210 KB)
  ```

  Text over 4000 chars is cut to its first 4000, followed by `… 9.4k more chars · h.inbox[12].text`. If a message has no text, the body line is left out.

Job notifications are unchanged.

**Ending focus** (`Notifier.end_focus`). Runs when:
- `h.focus(0)` removed the file, or the timeout passed, as seen by the watcher `poll()` or by `deliver()`;
- the agent goes idle (`run_forever`'s `finally`, after `_set("idle")`). If a focus file is still present at that point, it is removed.

It re-adds one notification row (`msg=<id>`) for each id in `stubbed` that is still unopened, then clears `stubbed`. The new rows are pending, so they are delivered inline after the next tool call. If the agent has just gone idle, they wake it for one more turn. Inlining marks a message opened, so it is never re-queued twice.

**Readout.** While focused, the tool result's `[context] …` line gets `· focus 23m left` appended.

**UI.** `poll()` sets `metrics.live["focus"]` to `until` or `None`. `snapshot()` exposes it as `agent.focus`. The App status line shows `focus · 23m` next to the state while it is set.

**Prompt.** Replace "User messages are never inlined…" with: messages arrive inlined (capped) by default. Call `h.focus(minutes)` before long, heavy work to get stubs instead. Focus ends when the time is up or when you go idle, and anything you skipped during focus is then delivered in full.

## 7. Left to the builder

- Exact wording of the prompt paragraph and of the truncation tail.
- Whether `h.focus` returns anything (suggest: the `until` ts).
- Test layout within the existing test files.

## 8. Assumptions (my calls; check these)

- Cap of 4000 chars per inlined message.
- Going idle ends focus. Rationale: an idle agent is not busy, and this makes sure skipped messages get read.
- A message already opened via `h.inbox[i]` during focus is not re-sent.
- Focus can be extended by calling `h.focus(m)` again, which overwrites `until`.
- Messages that were unopened before this feature ships are left as they are (not re-sent).
