# Custom pickers + per-agent reasoning effort — design

Status: approved and implemented · 2026-11-19 · branch `feat/pickers-reasoning-effort` · mockups: `.superpowers/brainstorm/9683-1795035446/content/pickers-v3.html`

## 1. Intent

Two changes to the agent dialogs (New agent, Agent settings):

1. **Pickers match the app.** The only native dropdown in the app chrome is the "all models (104)" `<select>` beside the model text box (`Dialogs.tsx` `ModelInput`). On macOS it opens the system menu, which looks nothing like the Telegram-style UI. Replace it with an in-app picker.
2. **Reasoning effort per agent.** Today `default_model()` sends no reasoning parameter, so every model runs at its own default and nobody can tell which level an agent uses. The user wants this **for clarity**: pick a level explicitly and see what the agent runs at.

What the gateway does (measured 2026-11-19 against `api.commandcode.ai/provider/v1`):
- `/chat/completions` accepts `reasoning_effort` ∈ `off | low | medium | high | xhigh | max`. Any other value gets a 400.
- `/models` has no per-model reasoning metadata. It lists only `id, name, context_length, supported_endpoints, …`.
- Per model, the result can be:
  - honored (deepseek-v4.1-flash: `off` → 0 reasoning tokens);
  - refused with a 400 (`Model "moonshotai/Kimi-K2.5" does not support reasoning_effort "off". Only models that can turn thinking off accept it.`, also seen for gemini-3.5-flash and GLM-5.3);
  - accepted but apparently ignored (Kimi-K2.5 reports 0 reasoning tokens at every level).
- A `max_tokens: 1` request answers in 0.2–2 s, so a 1-token test is a cheap way to find out.

## 2. Goals / non-goals / anti-goals

Goals
- **One custom `Picker` component** in the app's look, used for both model and reasoning, in both dialogs.
  - Keyboard: ↑↓ / Enter / Esc. Esc closes only the picker, not the dialog.
  - Click outside closes it.
  - It opens below the field, or above when there's no room.
  - The model picker is a filterable combobox. Typing filters. Rows are grouped by provider and show context length, and long names end in "…". The list scrolls after about 6 rows and has a footer "N of M models · ↑↓ move · Enter pick · Esc close". A typed id that isn't in the list can still be saved.
- **Reasoning picker:** `default` (sends nothing), then `off, low, medium, high, xhigh, max`. No descriptor on `default`.
- **Every change of model or level is checked** with the gateway before it can be saved.
  - **Refused → instant rollback (option A):** the picker snaps back to the agent's saved level, or to `default` if the saved level is also refused for the selected model. In New agent it always falls back to `default`. A warning shows: `⚠ <model> doesn't support "<level>", so it went back to "<level>".`
  - **Accepted, 0 reasoning tokens, level ≠ off/default →** a soft note: `ⓘ Accepted, but <model> returned no reasoning tokens. It may ignore this level.` Save is still allowed.
  - **While checking:** `checking "<level>" with <model>…` with a spinner, and Save is disabled.
- The saved level persists per agent, applies from the next main-model call (like model changes today), and survives restarts.

Non-goals
- Restyling `<select>` in agent-sent HTML forms (`html.tsx`). Agents write that markup, and it keeps its current CSS.
- The level for sub-model calls the agent makes from its code. Only the agent's main model gets it.
- Guessing per-model support without a check, or keeping a static support table.

Anti-goals
- Saving a level that makes every call of the agent 400. That would leave the agent broken until someone changes it back.
- A new UI dependency (Radix / Headless UI) for two pickers.

## 3. Approaches

| Level-check approach | Trade-off | Outcome |
|---|---|---|
| **A. `POST /api/models/check` called by the dialog on every model/level change. The backend caches definitive answers per (model, level) for the process lifetime. Save trusts the dialog.** | One endpoint, instant feedback, and the cache makes toggling free. A direct API call could still save a refused level. | **Chosen** (user) |
| B. A plus a second check inside `PATCH`/`POST /api/profiles` | Guards stale dialogs and direct API calls, but costs an extra test per save and puts the check in two places. The user is the only API client. | Rejected |

| Picker approach | Trade-off | Outcome |
|---|---|---|
| **In-house `Picker.tsx`** | About 100 lines, styled with the existing `theme.css` tokens, no dependency. | **Chosen** (my call) |
| Radix Select / Headless UI Combobox | Accessibility built in, but adds a dependency plus style overrides to match the Telegram look. | Rejected |

## 4. File tree (overview of changes)

```
clm-harness/
├── specs/
│   └── 2026-11-19_pickers-reasoning-effort.md   # this document
├── backend/
│   ├── src/backend/
│   │   ├── app.py          # default_model(model, effort); gateway_models → [{id,name,context_length}] for /chat/completions only;
│   │   │                   # + POST /api/models/check {model, effort} with in-memory cache; NewProfile/ModelChange + effort
│   │   └── profiles.py     # Runtime.effort from profile.json; create(name, model, effort); set_model(name, model, effort); info() + effort
│   └── tests/test_app.py   # fake Gateway: /models with supported_endpoints, /chat/completions honoring/refusing effort;
│                           # models filter, check (ok / refused / no-reasoning / gateway-down, cache), PATCH/POST persist effort
└── frontend/src/
    ├── Picker.tsx          # NEW: generic popover picker (optional filter input, groups, meta, keyboard, flip, outside-click)
    ├── Dialogs.tsx         # ModelInput → ModelPicker (combobox) + Reasoning Picker; useModelEffort: check/rollback; both dialogs send effort
    ├── Sidebar.tsx         # agent row subtitle: "<level> · <model>" when a level is set
    ├── derive.ts           # Profile.effort; EFFORTS; modelOptions(list, q) → grouped rows; fmtCtx; rollback(saved, refused); agentSub
    ├── derive.test.ts      # + modelOptions grouping/matching, fmtCtx, rollback target, agentSub
    └── theme.css           # + .picker/.pk-* styles, .note/.spin; − .model-in select
```

## 5. Design

**Data.**
- `profile.json` gets `"effort": "<level>"`. A missing field or `null` means default (no parameter sent).
- `Runtime.effort` is loaded with `model`, and `info()` returns `{name, model, effort, state}`.
- `Profile` in `derive.ts` gains `effort: string | null`.

**Model factory.**
- `model_factory(model_id, effort)`. `default_model` passes `reasoning_effort=effort` to `ChatOpenAI` only when it is set.
- langchain-openai 1.7.4 sends `reasoning_effort` unchanged on `/chat/completions`. The test must assert the key is absent from the payload for `None`.
- `set_model(name, model, effort)` persists both fields and swaps `agent.model` / `agent.model_name` exactly as today. An in-flight call finishes on the old settings.

**Routes.**
- `POST /api/profiles {name, model?, effort?}`.
- `PATCH /api/profiles/{name} {model, effort}`. `effort` is `Literal["off","low","medium","high","xhigh","max"] | None`, and anything else gets a 422.
- `GET /api/models` → `[{id, name, context_length}]`, keeping only entries whose `supported_endpoints` contains `/chat/completions` (93 of 104 today). It is still cached after the first success, and still `[]` when the gateway is down.
- `POST /api/models/check {model, effort}` →
  - `{"ok": true, "reasoning": bool}` when the gateway returns 200 to the 1-token test. The test request is `messages:[{role:user,content:"hi"}], max_tokens:1, reasoning_effort`, sent with the `clm-harness/1.0` User-Agent, like `gateway_models`. `reasoning` = `usage.completion_tokens_details.reasoning_tokens > 0`.
  - `{"ok": false, "error": "<gateway message>"}` when the gateway returns 400 with `error.param == "reasoning_effort"` or a message mentioning `reasoning_effort`.
  - `{"ok": null, "error": "…"}` for anything else (network, 5xx, unknown model). It is **not cached**, and the dialog treats it as "couldn't check" (see §6).
  - Definitive answers (`ok` true/false) are cached in a dict keyed `(model, effort)` inside `create_app`, like `models`.
  - The dialog never calls it for `default`.

**Dialog logic** (`Dialogs.tsx`).
- State per dialog: `model`, `effort`, `saved = {model, effort}` (New agent: `{model: DEFAULT_MODEL, effort: null}`), `check: idle | checking | ok | soft | refused | unknown`.
- On a model or level change with `effort ≠ null`: set `checking`, call check, and ignore stale responses (only the latest request counts).
- Refused level `L`: `rollback(saved.effort, L)` returns `saved.effort`, or `null` when `saved.effort === L`. The model choice stays. The rolled-back value is a change like any other, so it is checked too. If the saved level is also refused for the new model, the second rollback lands on `null`, which always works, so the loop ends after at most two checks. The warning names the final level. `rollback()` lives in `derive.ts` as a pure function so it can be tested.
- Save is disabled while `checking`, and enabled when something changed and the state is `ok | soft | unknown`, or the level is `default`.

**Sidebar.** The agent row subtitle reads `high · deepseek/deepseek-v4.1-flash` when a level is set, and just the model when it is default. This is what makes the level visible, which is the "for clarity" goal. (Level first: see §7.)

**Picker.tsx.**
- Props: `value`, `onChange`, `options?: {value, label, meta?, group?}[]`, `filter?: (q) => Option[]` (combobox: the input is the trigger, free text is allowed), `foot?: (shown) => string`, `wide?`.
- The popover is portalled to `<body>` with `position: fixed`. It spans the nearest `.row` when `wide` (the model list), otherwise its field, and flips above when there's less than 240 px below and more room above (§7).
- Highlighted row is `surface-2`, the selected row is `accent-bg` with ✓, and matches in the filter are accent-bold.
- Esc handler calls `stopPropagation` so the app-level Esc doesn't close the dialog.

## 6. Assumptions (my calls; check these)

- "Couldn't check" (gateway down, 5xx, unknown model): keep the pick, show `ⓘ Couldn't check "<level>" with <model>: <error>`, and allow Save. Blocking would make the UI useless during a gateway blip.
- Accepted with 0 reasoning tokens counts as "possibly ignored" only for levels `low…max`. For `off` it is the expected result.
- The cache lives until the backend restarts. If the gateway changes its rules, a restart refreshes it.
- The model list hides `/messages`-only models (the Claude ones). A typed id is still accepted as before.
- Picker on phones: same popover inside the full-screen sheet. No separate bottom-sheet variant.
- The level is not shown in trace usage cards; only the sidebar subtitle and the settings dialog show it.

## 7. Builder's calls (made while implementing; check these)

- **Sidebar order:** the level comes first (`high · deepseek/…`), not `<model> · <level>`. With the full id in the 300 px sidebar, an ending level was always cut off, which defeated the point.
- **Popover placement:** the list is `position: fixed` and portalled to `<body>`. Inside the dialog it would have been clipped by the modal's `overflow-y: auto`, and inside a `<label>` clicks would re-trigger the label's control. Any outside scroll or resize closes it. Vertically it anchors to the field; horizontally it spans the `.row` (model) or the field (reasoning).
- **Combobox text:** focusing the model field selects the current id, so typing replaces it. Typed text is committed only on Enter or leaving the field, never on each keystroke, so a level check doesn't fire per character. Leaving with an empty field keeps the old model. Esc discards the typed text.
- **Context length:** `262144 → 262k`, `1000000 → 1M`, `1050000 → 1.1M` (decimal, `fmtCtx`).
- **No-slash ids** (`gpt-5.4`, …) are grouped under `other`.
- **Phones:** the Model field takes its own line; Reasoning and Save share the next one. Picker text is 16 px so iOS doesn't zoom.
- **Check results:** an unknown model comes back from the gateway as a 400 without `param: reasoning_effort`, so it counts as "couldn't check" (`gateway 400: Model … is not supported on this endpoint.`), not as a refusal.
- **Chromium quirk:** recent Chromes return a Promise from `scrollIntoView`, so an effect must not return its result (`void`). Otherwise React crashes on cleanup.
