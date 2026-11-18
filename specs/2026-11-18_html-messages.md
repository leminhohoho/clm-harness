# HTML messages: forms, choices and diagrams in chat, styled by the harness — design

Status: draft for approval · 2026-11-18 · fourth of five planned features (after focus mode, triggers, images). The agent web server (ports 9000–9009 over Tailscale HTTPS) is a separate spec.

## 1. Intent

Agent messages today are markdown plus files. The user wants the agent to send messages that are **interactive or visual**:
1. a multiple-choice question during an interview with the user;
2. a diagram that makes the agent's point;
3. a form that gathers several pieces of information at once;
4. (dropped) a live status view. Making a past message change later complicates things more than it is worth.

The agent writes only the structure (HTML). The **harness owns the look**, so every message matches the app whatever the agent writes. When the user answers, the answer goes back to the agent as an ordinary message.

## 2. Goals / non-goals / anti-goals

Goals
- `h.send(text, files, html=…)`. HTML is rendered **directly in the chat bubble** (no iframe), after cleaning, as native React elements with the app's CSS.
- Supported: headings, text, lists, tables, `<details>`/`<summary>`, images from the message's own attachments, links, inline SVG (colors via harness classes, hover tooltips via `<title>`), and form controls (radio, checkbox, text, number, date, range, select, textarea).
- If the message has any controls, the harness wraps it in one form with a harness **Submit** button. Native validation (`required`, `min`/`max`, `pattern`) applies.
- On submit, the answer becomes a user message (`reply to send #12`) that the agent is notified of (inlined under focus mode, like any message). The agent reads it as `h.inbox[i].data` (a dict) and `.reply_to`.
- After submitting, the form **locks**: controls are disabled and show the submitted values, on every device and after a reload. A message can be answered once.

Non-goals
- JavaScript in messages, iframes, and agent-defined CSS (`<style>`, `style=`, `class` outside the harness list).
- Updating a message after it is sent (no live status).
- Loading remote images or other resources. Images come only from the message's attachments or `data:` URIs.
- The agent web server / port range (separate spec).
- Interactive diagrams beyond what SVG `<title>` tooltips and `<details>` give (picked B: no JS).

Anti-goals
- Agent HTML that can run script, restyle the app, read app state or call the API (the HTML renders in the app's own page).
- A form that looks or behaves unlike the rest of the app.
- An answer the agent can miss, or that can be submitted twice.

## 3. Constraints

- Rendering happens in the app's own page, so cleaning is the security boundary and must use an allowlist: only listed elements and attributes survive, everything else is dropped.
- Chat rows are virtualized (react-virtuoso). A row scrolled far away unmounts, so half-filled inputs may be lost. Submitted answers come from the server and survive.
- The lib talks to the backend only through files. Answers enter through the backend's API and the inbox, the same way user messages do today.
- TDD, minimal code, no auto-commit.

## 4. Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| A. Sandboxed iframe running agent HTML + JS, harness CSS and bridge injected | Covers interactive diagrams and live data, but brings back the frame sizing that was painful with marimo, rows reload when scrolled away, and agent JS can override the look. | Rejected |
| **B. Cleaned HTML rendered natively in the bubble, no JS** | Fully native look and behavior, no frames, no sizing work, one renderer. Diagrams are static SVG with tooltips and collapsible parts. | **Chosen** |
| C. Both: native when there is no script, iframe when there is | Two renderers and two styling paths, and the agent must know which one it gets. | Rejected |

## 5. File tree (overview of changes)

```
clm-harness/
├── specs/
│   └── 2026-11-18_html-messages.md     # this document
├── lib/
│   ├── src/harness/__init__.py         # send(…, html=None): outbox row gains "html"; Message gains reply_to, data
│   └── tests/test_harness.py           # + html in row, size cap, inbox data/reply_to
├── backend/
│   ├── src/backend/
│   │   ├── outbox.py                   # agent_message gains html
│   │   ├── app.py                      # + POST /api/p/{name}/replies/{sid}
│   │   ├── events.py                   # page(): agent_message rows annotated with reply
│   │   ├── notify.py                   # msg_stub / inline: "reply to send #12 · N fields"
│   │   └── prompts/system.md           # + html section; h.send row; reply message format
│   └── tests/
│       ├── test_app.py                 # + reply route: inbox row, events, 409 on second reply, 404 unknown sid
│       ├── test_outbox.py              # + html passes through
│       └── test_events_notify.py       # + reply annotation, reply stub/inline text
└── frontend/
    ├── package.json                    # + rehype-parse, rehype-sanitize (unified/hast already present)
    └── src/
        ├── html.tsx                    # NEW: sanitize schema, HtmlMessage (render, wrap form, submit, lock)
        ├── derive.ts                   # AgentMsg.html/reply; UserMsg.reply_to/data; formData(); chatItems merge reply
        ├── derive.test.ts              # + formData mapping, reply merge
        ├── ChatView.tsx                # agent bubble: <HtmlMessage>; user reply bubble: field list
        ├── ws.ts                       # notifyBody fallback for html-only messages
        └── theme.css                   # .hm: form controls, tables, details, svg palette classes
```

## 6. Design

### Sending (lib)

`h.send(text="", files=None, html=None)`:
- `html` is a string, capped at 100 KB (`ValueError` above that).
- The outbox row is `{id, ts, text, files, html}`. Markdown `text` renders above the HTML.
- At least one of `text`, `files` or `html` must be present.

The outbox emits `agent_message {…, html}`.

### Cleaning and rendering (`html.tsx`)

Pipeline: `rehype-parse` (fragment) → `rehype-sanitize` (schema below) → link and image rewrite → `hast-util-to-jsx-runtime` → React elements. No `dangerouslySetInnerHTML`.

Schema (allowlist; everything else is removed, keeping the text inside):
- **Text and structure:** `p h1–h4 ul ol li dl dt dd blockquote pre code strong em b i u s sub sup br hr span div section table thead tbody tr th td caption details summary figure figcaption`.
- **Links:** `a[href]`, http(s) only, rendered with `target=_blank rel=noopener noreferrer`.
- **Images:** `img[src alt width height]`. `src` must be an attachment name of this message (rewritten to its raw URL) or a `data:image/…` URI; otherwise the image is dropped.
- **Form:** `form fieldset legend label input select option optgroup textarea`.
  - `input[type]` limited to `radio checkbox text number date time email url range`.
  - Attributes: `name value checked selected required placeholder min max step pattern multiple rows`.
  - `button` and `input[type=submit|button|hidden|file|password]` are dropped.
  - Nested `form` tags are unwrapped (the harness owns the single form).
- **SVG:** `svg g path rect circle ellipse line polyline polygon text tspan title defs marker`.
  - Attributes: geometry and layout attributes (`viewBox width height x y cx cy r rx ry x1 y1 x2 y2 points d transform text-anchor dominant-baseline font-size font-weight stroke-width stroke-dasharray opacity marker-end marker-start refX refY markerWidth markerHeight orient`).
  - `fill`/`stroke` are allowed only as `none` or `currentColor`.
  - `marker-*` are allowed only as `url(#id)`; `id` is allowed on `marker` only and is prefixed per message to avoid collisions.
- **`class`:** only values from the harness list. Palette: `c1…c6 muted accent ok warn err` (color SVG shapes and text, highlight text). Layout: `cols` (children side by side, stacked on narrow screens).
- No `style`, no `on*` attributes, no `id` except marker ids, no `script`, `style`, `iframe`, `object`, `embed`, `link` or `meta`.

**Form wrapping.** If the cleaned tree has any control, the whole message renders inside one `<form className="hm">` with a harness Submit button at the end. Native validation runs. On submit:
1. read the values with `formData()`, plus a readable `text` built from the form: one line per question, `<legend or label text> → <chosen option label(s) or typed value>`;
2. `POST /api/p/{name}/replies/{sid}` with `{data, text}`;
3. optimistically lock the form.

`formData(form)` mapping, matching the agent API:
- radio group or single select → the string value;
- checkbox group sharing a name, or `select[multiple]` → an array;
- lone checkbox → `true`/omitted;
- `type=number|range` → a number;
- anything else → its string.

**Locked state.** If the message carries `reply`, the form renders with every control disabled and showing the submitted values, and the Submit button becomes `answered · 14:02`.

### Replies (backend)

`POST /api/p/{name}/replies/{sid}` with body `{data: object, text: string}`:
- Returns 404 if send `sid` does not exist, and 409 if `.harness/outbox/<sid>/reply.json` already exists.
- Otherwise:
  1. write `outbox/<sid>/reply.json` = `{msg, data, ts}`;
  2. create inbox message `i` with `message.json` = `{id, text, ts, attachments: [], reply_to: sid, data}`, where `text` is the readable form sent by the client (falling back to `name: value` lines when empty);
  3. emit `user_message {id, text, attachments, reply_to, data}` and `message_replied {id: sid, msg: i}`;
  4. notify the agent: stub `[notify] msg #31 from user · reply to send #12 · 3 fields`. Inlined under focus mode, the header becomes `[msg #31 from user · reply to send #12]` followed by the readable lines.
- Returns `{id: i}`.

`Events.page` annotates `agent_message` rows with `reply` (`{msg, data, ts}`) from `message_replied` events, the same way `user_message` rows get `opened`. The live WS delivers `message_replied`, and `chatItems` merges it into the agent row.

### Agent side

`h.inbox[i]` gains `.reply_to: int | None` and `.data: dict | None`.

### Chat

- An agent bubble with `html` renders `Md(text)`, then `HtmlMessage`, then attachments that the HTML does not reference.
- A user bubble with `reply_to` shows `↩ answer` and the readable lines (question → answer) instead of raw field names.
- A push notification for an HTML-only message uses its text, or "sent a form" / "sent a message".

### Styling (`theme.css`, scope `.hm`)

Styling keys off **structure**, not agent classes:
- a `label` wrapping a radio or checkbox becomes an option card (highlighted when checked; faded when unchecked in a locked form);
- several option labels with checkboxes in one fieldset wrap as chips;
- a `label` wrapping a text-like input, `select` or `textarea` becomes a field: label text small and muted above a filled control;
- `fieldset` has no border and its `legend` is bold;
- tables match markdown tables;
- `details` gets a filled, rounded disclosure row.

SVG: `currentColor` text, and `c1…c6` on shapes give a tinted fill plus a solid stroke in the theme's series colors (dark and light). Reference look: the approved mockup `.superpowers/brainstorm/25375-1794987909/content/html-messages.html` (gitignored; light and dark). The mockup uses helper classes for brevity; the real CSS uses the structural selectors above.

### Prompt

A new section, "Rich messages":
- use `html=` for choices, forms that collect several answers, and diagrams;
- semantic HTML only: no CSS, no scripts, no buttons (the harness adds Submit);
- SVG colors via the classes;
- `<title>` for hover detail, `<details>` for step-by-step;
- images by attachment name;
- answers arrive as a message with `.data`; one answer per message.

Add the `h.send` row with `html=`.

## 7. Left to the builder

- Exact visual styling within the palette.
- Which hast utilities to import and where the `formData` helper lives.
- Whether locking is optimistic (suggested) or waits for the server response.

## 8. Assumptions (my calls; check these)

- One form per message, harness-wrapped. Agent `<form>` tags are unwrapped and every control in the message belongs to that one form.
- A message can be answered once, and the answer cannot be edited. To ask again, the agent sends a new message.
- `fill`/`stroke` are limited to `none`/`currentColor` plus palette classes, so diagrams always follow the theme. The agent cannot choose arbitrary colors.
- No remote images (privacy and look), only attachments and `data:` URIs.
- HTML size cap of 100 KB.
- Half-filled inputs are lost if the row scrolls far out of view (virtualization). Answers already submitted are not affected.
