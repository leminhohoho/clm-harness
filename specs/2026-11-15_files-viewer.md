# Files tab: in-place viewers — design

Status: draft for approval · 2026-11-15 · builds on `2026-11-10_telegram-files-profiles.md`

## 1. Intent

The user wants to see the agent's files directly in the Files tab instead of downloading them to look at them.

Today (`frontend/src/FilesView.tsx`):
- Images are previewed.
- Text files ≤ 1 MB are shown as plain numbered lines, with no highlighting.
- Everything else is labelled "binary file" (files > 1 MB included). The only way to see it is the Download link in the bar.

## 2. Goals / non-goals / anti-goals

Goals
- **Syntax highlighting** for code and config files, chosen by file name/extension (Python, `.env`, JSON, YAML, TOML, shell, Dockerfile, …). Line numbers stay.
- **CSV/TSV as a table.**
- **HTML rendered** as a page, with its scripts running (charts work).
- **PDF rendered in the pane**, all pages, on desktop and on iPhone Safari alike.
- **Markdown rendered.**
- The Download link stays on every file.

Non-goals
- Chat attachments keep their download chips; only the Files tab changes.
- Editing files. The Files tab stays read-only.
- Audio/video, notebooks (`.ipynb`), spreadsheets (`.xlsx`), archives.
- PDF text selection, search and zoom controls.

Anti-goals
- A rendered HTML file must not be able to touch the app (its storage, its DOM, top-level navigation).
- Opening a non-PDF file must not load the PDF library.

## 3. Constraints

- Existing stack: React 19 + Vite + TS. `highlight.js`, `react-markdown` (+ `remark-gfm`, `rehype-highlight`) and `react-virtuoso` are already installed and must be reused.
- The raw route `GET /api/p/{name}/raw/{path}` (`backend/src/backend/app.py:155`) sends `Content-Security-Policy: sandbox` and `X-Content-Type-Options: nosniff` on every file. CSP `sandbox` blocks scripts even inside an iframe whose `sandbox` attribute allows them.
- iOS Safari shows only the first page of a PDF embedded in an iframe, which is why PDFs go through pdf.js.
- The phone layout (< 600px) gives the file pane the bottom 65% of the screen (`theme.css:285`).
- Repo rules: TDD, minimal code, no commits unless asked.

## 4. Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| A. Browser-native everything, PDF in an iframe | No new dependency. iPhone shows page 1 only. | Rejected |
| A+. A, plus an "Open" button that opens the PDF in a Safari tab | Almost free. The phone leaves the app to read a PDF. | Rejected |
| **B. Browser-native for everything else, pdf.js for PDF** | ~1 MB dependency (lazy-loaded) and more code. PDFs look the same everywhere, inside the app. | **Picked by the user** |
| Convert on the backend (to HTML or images) | More moving parts, no visible gain | Dropped |

## 5. File tree (overview of changes)

```
clm-harness/
├── backend/
│   ├── src/backend/app.py          # raw route: HTML gets CSP "sandbox allow-scripts"
│   └── tests/test_app.py           # + header test for .html vs other files
├── frontend/
│   ├── package.json                # + pdfjs-dist
│   └── src/
│       ├── FilesView.tsx           # FilePane picks a viewer by kind; preview/source toggle
│       ├── viewers.tsx             # NEW: Code, Table, HtmlView, PdfView (lazy pdf.js), Markdown via Md
│       ├── derive.ts               # + fileKind, langOf, parseDelimited, highlightLines
│       ├── derive.test.ts          # + tests for the above
│       └── theme.css               # table, iframe, pdf page, toggle styles
└── specs/2026-11-15_files-viewer.md
```

## 6. Design

### 6.1 Choosing a viewer (`derive.ts`)

`fileKind(path)` returns one of `image | pdf | html | csv | tsv | markdown | text`, by extension, case-insensitive:
- `image`: the existing `isImage` list.
- `pdf`: `.pdf`. `html`: `.html`, `.htm`. `csv`: `.csv`. `tsv`: `.tsv`. `markdown`: `.md`, `.markdown`.
- Everything else is `text`. The existing NUL-byte sniff (first 8 KB) still decides whether a `text` file is actually binary.

`langOf(path)` maps a file name to a highlight.js language, or `null` for plain:
- By extension: `py`→python, `js/mjs/cjs/jsx`→javascript, `ts/tsx`→typescript, `json/jsonl`→json, `yml/yaml`→yaml, `toml/ini/cfg/conf`→ini, `sh/bash/zsh`→bash, `sql`, `css`, `xml/svg/html`→xml, `md`→markdown, `diff/patch`→diff, `go`, `rs`→rust, `rb`→ruby, `java`, `c/h`, `cpp/hpp`, `r`, `lua`, `php`, `kt`→kotlin, `swift`.
- By name: `.env` and `.env.*`→bash; `Dockerfile`→dockerfile; `Makefile`→makefile.
- No auto-detection (slow and often wrong). Unknown files render plain, as today.

`highlight.js/lib/common` is already bundled by `TraceView`; `dockerfile` is registered on top of it.

### 6.2 Code (`text` kind)

- Highlighted with `langOf`, keeping one numbered `.ln` row per line (the existing `pre.numbered` look).
- highlight.js output can span lines (multi-line strings, docstrings, block comments). `highlightLines(html)` splits the highlighted HTML into per-line HTML strings, closing open `<span>`s at each line end and reopening them on the next line.
- Limit stays 1 MB. Files over it show "too large to preview · <size>" instead of today's misleading "binary file".

### 6.3 CSV / TSV

- `parseDelimited(text, sep)`: RFC 4180 (quoted fields, `""` escapes, newlines inside quotes, CRLF). Hand-written; no CSV library.
- The first row is the header, sticky at the top. Rows render through `react-virtuoso`'s `TableVirtuoso`, so only visible rows exist in the DOM.
- Ragged rows are padded or extended to the widest row.
- Size limit for tables: 20 MB. Above it, the file falls back to "too large to preview".
- A **table | source** toggle in the bar. Source is the highlighted text view (subject to the 1 MB text limit).

### 6.4 HTML

- Shown in `<iframe sandbox="allow-scripts" src={rawUrl(...)}>`, filling the pane. Relative assets (images, CSS next to the file) resolve through the raw route.
- Backend: the raw route sends `Content-Security-Policy: sandbox allow-scripts` for `.html`/`.htm` and keeps `sandbox` for everything else. The page runs in an opaque origin: no access to the app's storage or DOM, no top-level navigation, no popups. Requests it sends to `/api` are cross-origin without CORS headers, so it can't read responses, and JSON endpoints reject non-JSON content types.
- A **preview | source** toggle; source is highlighted as xml.
- The pane's refresh (↻) reloads the iframe.

### 6.5 PDF

- `pdfjs-dist`, imported dynamically inside `PdfView`, with its worker loaded via Vite's `?url` import. Neither is fetched until a PDF is opened.
- Every page renders to a canvas fitted to the pane width, at device-pixel-ratio resolution, stacked vertically and scrolled with the pane.
- Pages render lazily as they come near the viewport (IntersectionObserver or Virtuoso). Off-screen pages are placeholders of the right height.
- The width is re-fitted when the pane resizes (phone rotation, window resize).
- The bar shows the page count. A load or parse failure shows "can't render this PDF" and keeps the Download link.
- No size limit; pdf.js streams the file.

### 6.6 Markdown

- Rendered with the existing `Md` component from `ChatView` (GFM + code highlighting).
- A **preview | source** toggle.
- Relative image links inside the markdown are not rewritten (they may not load).

### 6.7 Bar

`path · size · [preview | source toggle, if the kind has one] · Download`. The toggle resets to preview when a different file is selected.

## 7. Decided by the user

- Scope: highlighting, CSV as tables, HTML and PDF rendered in place, "instead of having to download them".
- PDF via a bundled viewer (B), so PDFs work fully in the pane on iPhone too.

## 8. Builder's calls (correctable)

- **Markdown rendered** with a source toggle. It wasn't asked for, but `react-markdown` is already there and a `.md` file is the most common agent output after code.
- **HTML scripts allowed** (sandboxed, opaque origin) so charts like plotly work. The agent can already run arbitrary code in its own container, so this adds little exposure.
- **Preview/source toggle** on CSV, HTML and Markdown.
- **Limits:** text/highlighting 1 MB (unchanged), tables 20 MB, PDF unlimited.
- **No PDF text layer:** no text selection or Ctrl+F inside PDFs. Download covers that.
- **Chat attachments unchanged**, since the request was about the Files tab.
- **No language auto-detection**; unknown extensions stay plain.

## 9. Left to the builder

- Exact styling of the table, toggle and PDF page gaps, within the existing theme.
- IntersectionObserver vs Virtuoso for lazy PDF pages.
- The exact extension list in `langOf`, within "common agent outputs".
