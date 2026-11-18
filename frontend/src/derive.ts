type Base = { seq: number; ts?: number };
export type UserMsg = Base & { type: "user_message"; id: number; text: string; attachments: string[]; opened?: boolean;
  reply_to?: number; data?: Record<string, unknown> };
export type FileRef = { name: string; size: number };
/** Answer to an agent message's form: the inbox message id it became, the values, when. */
export type Reply = { msg: number; data: Record<string, unknown>; ts: number };
export type AgentMsg = Base & { type: "agent_message"; id: number; text: string; files: FileRef[]; html?: string; reply?: Reply };
export type ContextEdit = Base & { type: "context_edit"; ok: boolean; receipt: string; before?: number; after?: number; n?: number };
export type Ev =
  | UserMsg
  | AgentMsg
  | (Base & { type: "llm_reasoning"; text: string })
  | (Base & { type: "code"; code: string })
  | (Base & { type: "run_result"; output: string })
  | (Base & { type: "notification"; nseq: number; text: string })
  | ContextEdit
  | (Base & { type: "job_update"; id: number; status: string; cmd?: string; exit?: number })
  | (Base & { type: "state"; state: string })
  | Usage
  | (Base & { type: "message_opened"; id: number })
  | (Base & { type: "message_replied"; id: number; msg: number; data: Record<string, unknown> })
  | (Base & { type: "trigger_update"; id: number; status: string; fires: number })
  | (Base & { type: "error"; text: string });

export type Trigger = {
  id: number; kind: "at" | "every" | "when"; note: string; created: number;
  at?: number; interval?: number; start?: number; cmd?: string; deadline?: number | null;
  next: number | null; last: number | null; fires: number; status: string; last_exit: number | null;
};

export type Usage = Base & {
  type: "usage"; scope: string; model: string; tin: number; tout: number; cached: number; cost: number | null; latency: number;
};

export const EFFORTS = ["off", "low", "medium", "high", "xhigh", "max"] as const;
/** Reasoning effort sent to the gateway; null = send nothing (the model's own default). */
export type Effort = (typeof EFFORTS)[number] | null;
export type Profile = { name: string; model: string; effort: Effort; state: string };
/** Sidebar subtitle: the model, led by the reasoning level when one is set (long ids get cut at the end). */
export const agentSub = (p: Profile) => (p.effort ? `${p.effort} · ${p.model}` : p.model);

export type GatewayModel = { id: string; name?: string | null; context_length?: number | null };
export type Option = { value: string; label: string; meta?: string; group?: string };

export const fmtCtx = (n?: number | null) =>
  !n ? "" : n >= 1e6 ? `${+(n / 1e6).toFixed(1)}M` : `${Math.round(n / 1000)}k`;

/** Picker rows for the models whose id contains `q` (any case), grouped by provider in first-seen order. */
export function modelOptions(list: GatewayModel[], q: string): Option[] {
  const groups = new Map<string, Option[]>();
  for (const m of list) {
    if (!m.id.toLowerCase().includes(q.toLowerCase())) continue;
    const i = m.id.indexOf("/"), group = i > 0 ? m.id.slice(0, i) : "other";
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group)!.push({ value: m.id, label: m.id.slice(i + 1), meta: fmtCtx(m.context_length), group });
  }
  return [...groups.values()].flat();
}

/** Level to fall back to when `refused` was refused: the saved one, or default when that is what got refused. */
export const rollback = (saved: Effort, refused: Effort): Effort => (saved === refused ? null : saved);

export type Metrics = {
  type: "metrics";
  context: { tokens: number; budget: number; pct: number; edits: number; freed: number };
  cost: { total: number; main: number; sub: number; unpriced_calls: number };
  tokens: { in: number; out: number; cached: number; cache_rate: number };
  calls: { main: number; sub: number; last_latency: number | null };
  runs: { total: number; detached: number; jobs_running: number };
  agent: { state: string; uptime: number; focus?: number | null };
};

export const fmtTok = (n: number) =>
  n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${n}`;

export const fmtCost = (x: number | null | undefined) =>
  x == null ? "—" : `$${x.toFixed(x < 0.1 && x > 0 ? 3 : 2)}`;

export function fmtDur(s: number) {
  if (s < 60) return `${s.toFixed(1)}s`;
  s = Math.floor(s);
  if (s < 3600) return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}

/** Focus minutes left ("23m") for a unix-seconds `until`, or null when off/expired. `now` is ms. */
export const focusLeft = (until: number | null | undefined, now: number) =>
  until != null && until * 1000 > now ? `${Math.floor((until * 1000 - now) / 60_000)}m` : null;

export const pct = (x: number) => `${Math.round(x * 100)}%`;

export function fmtSize(n: number) {
  const units = ["KB", "MB", "GB"];
  if (n < 1024) return `${n} B`;
  let i = -1;
  while (n >= 1024 && i < units.length - 1) (n /= 1024), i++;
  return `${n.toFixed(1)} ${units[i]}`;
}

export const timeOf = (ts?: number) => (ts ? new Date(ts * 1000).toTimeString().slice(0, 5) : "");

/** Two largest units: "45s", "1h 30m", "1d 22h". */
export function fmtSpan(s: number) {
  s = Math.max(0, Math.round(s));
  const out: string[] = [];
  let started = 0;
  for (const [u, n] of [["d", 86400], ["h", 3600], ["m", 60], ["s", 1]] as const) {
    const v = Math.floor(s / n);
    s %= n;
    if (v || started) started++;
    if (v && started <= 2) out.push(`${v}${u}`);
  }
  return out.join(" ") || "0s";
}

export const sortTriggers = (rows: Trigger[]) =>
  [...rows].sort((a, b) => Number(b.status === "active") - Number(a.status === "active") || (a.next ?? Infinity) - (b.next ?? Infinity) || a.id - b.id);

/** Triggers tab columns. `now` is unix seconds. */
export function triggerCols(t: Trigger, now: number): { schedule: string; state: string } {
  const iv = fmtSpan(t.interval ?? 0);
  const schedule = t.kind === "at" ? `at ${timeOf(t.at)}`
    : t.kind === "every" ? `every ${iv}${(t.interval ?? 0) >= 3600 ? ` from ${timeOf(t.start)}` : ""}`
    : `when ${t.cmd}`;
  let state: string;
  if (t.status === "cancelled") state = "cancelled";
  else if (t.status === "expired") state = "gave up";
  else if (t.status === "done") {
    const late = t.kind === "at" && t.last != null && t.at != null ? t.last - t.at : 0;
    state = `done · fired ${timeOf(t.last ?? undefined)}${late >= 60 ? ` (late ${fmtSpan(late)})` : ""}`;
  } else if (t.kind === "when")
    state = [`every ${iv}`, t.deadline != null && `gives up in ${fmtSpan(t.deadline - now)}`, t.last_exit != null && `last exit ${t.last_exit}`]
      .filter(Boolean).join(" · ");
  else state = [t.next != null && `next in ${fmtSpan(t.next - now)}`, t.fires > 0 && `fired ${t.fires}×`].filter(Boolean).join(" · ");
  return { schedule, state };
}

export const isImage = (name: string) => /\.(png|jpe?g|gif|webp|svg)$/i.test(name);

export type FileKind = "image" | "pdf" | "html" | "csv" | "tsv" | "markdown" | "text";
/** Lower-case extension of the last path segment ("" when it has none). */
const extOf = (path: string) => /\.([^./]+)$/.exec(path)?.[1].toLowerCase() ?? "";
const KINDS: Record<string, FileKind> = { pdf: "pdf", html: "html", htm: "html", csv: "csv", tsv: "tsv", md: "markdown", markdown: "markdown" };
export const fileKind = (path: string): FileKind => (isImage(path) ? "image" : KINDS[extOf(path)] ?? "text");

const LANGS: Record<string, string> = Object.fromEntries(
  ("python:py javascript:js,mjs,cjs,jsx typescript:ts,tsx json:json,jsonl yaml:yml,yaml ini:toml,ini,cfg,conf bash:sh,bash,zsh " +
    "sql:sql css:css xml:xml,svg,html,htm markdown:md,markdown diff:diff,patch go:go rust:rs ruby:rb java:java c:c,h cpp:cpp,hpp " +
    "r:r lua:lua php:php kotlin:kt swift:swift").split(" ").flatMap((s) => {
    const [lang, exts] = s.split(":");
    return exts.split(",").map((e) => [e, lang]);
  }));
/** highlight.js language for a file name; null = plain text (no auto-detection). */
export function langOf(path: string): string | null {
  const n = path.slice(path.lastIndexOf("/") + 1);
  if (/^\.env(\..+)?$/.test(n)) return "bash";
  if (n === "Dockerfile" || n === "Makefile") return n.toLowerCase();
  return LANGS[extOf(path)] ?? null;
}

/** Split highlight.js HTML into per-line HTML, closing open spans at each line end and reopening them on the next. */
export function highlightLines(html: string) {
  const open: string[] = [];
  return html.split("\n").map((line) => {
    const out = open.join("") + line;
    for (const [tag] of line.matchAll(/<span[^>]*>|<\/span>/g)) tag === "</span>" ? open.pop() : open.push(tag);
    return out + "</span>".repeat(open.length);
  });
}

/** RFC 4180 rows (quotes, "" escapes, newlines in quotes, CRLF), padded to the widest row. */
export function parseDelimited(text: string, sep: string) {
  const rows: string[][] = [];
  let row: string[] = [], f = "", q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) {
      if (c !== '"') f += c;
      else if (text[i + 1] === '"') (f += c), i++;
      else q = false;
    } else if (c === '"') q = true;
    else if (c === sep) row.push(f), (f = "");
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(f), rows.push(row), (row = []), (f = "");
    } else f += c;
  }
  if (f || row.length) row.push(f), rows.push(row);
  const w = rows.reduce((m, r) => Math.max(m, r.length), 0);
  return rows.map((r) => (r.length < w ? r.concat(Array(w - r.length).fill("")) : r));
}

export const api = (profile: string) => `/api/p/${encodeURIComponent(profile)}`;

export const rawUrl = (profile: string, path: string, download = false) =>
  `${api(profile)}/raw/${path.split("/").map(encodeURIComponent).join("/")}${download ? "?download=1" : ""}`;

export type Seg = { text: string } | { image: string };
const MARKER = /^\[\[IMAGE (\.harness\/images\/[^/\]\s]+)\]\]$/;

/** Split text at image marker lines (`[[IMAGE .harness/images/<file>]]`) into text and image segments, in order. */
export function splitImages(text: string): Seg[] {
  const out: Seg[] = [];
  let buf: string[] = [];
  const flush = () => {
    if (buf.length) out.push({ text: buf.join("\n") });
    buf = [];
  };
  for (const line of text.split("\n")) {
    const m = MARKER.exec(line);
    if (!m) buf.push(line);
    else {
      flush();
      out.push({ image: m[1] });
    }
  }
  flush();
  return out;
}

/** One row of the /ws stream: an agent_message from any agent. */
export type Push = { agent: string; seq: number; ts: number; text: string; files: FileRef[]; html?: string };
export type View = { visible: boolean; focused: boolean; agent: string | null; tab: string; pane: "list" | "agent" };

/** Notify unless the user is already looking at that agent's chat. */
export const shouldNotify = (msg: { agent: string }, v: View) =>
  !(v.visible && v.focused && v.agent === msg.agent && v.tab === "chat" && v.pane === "agent");

/** One-line preview: markdown punctuation stripped, whitespace collapsed, cut at 140 chars; files summarised.
 * HTML-only messages say "sent a form" (has controls) or "sent a message". */
export function notifyBody(text: string, files: FileRef[], html?: string) {
  const t = text.replace(/[*_`#>]/g, "").replace(/\s+/g, " ").trim();
  const body = t.length > 140 ? `${t.slice(0, 140).trimEnd()}…` : t;
  if (!body && !files.length && html) return /<(input|select|textarea)\b/i.test(html) ? "sent a form" : "sent a message";
  if (!files.length) return body;
  if (!body) return `📎 ${files.map((f) => f.name).join(", ")}`;
  return `${body} · 📎 ${files.length} file${files.length > 1 ? "s" : ""}`;
}

export type ChatItem = (UserMsg & { opened: boolean }) | AgentMsg;

/** Ids of messages the agent opened, from live message_opened events (paged rows carry their own `opened`). */
export const openedIds = (events: Ev[]) => new Set(events.flatMap((e) => (e.type === "message_opened" ? [e.id] : [])));

/** Form answers by agent send id, from live message_replied events (paged rows carry their own `reply`). */
export const liveReplies = (events: Ev[]) =>
  new Map(events.flatMap((e): [number, Reply][] => (e.type === "message_replied" ? [[e.id, { msg: e.msg, data: e.data, ts: e.ts ?? 0 }]] : [])));

export function chatItems(events: Ev[], opened: Set<number>, replies: Map<number, Reply> = new Map()): ChatItem[] {
  return events.flatMap((e): ChatItem[] =>
    e.type === "user_message" ? [{ ...e, opened: !!e.opened || opened.has(e.id) }]
      : e.type === "agent_message" ? [replies.has(e.id) && !e.reply ? { ...e, reply: replies.get(e.id) } : e] : []);
}

/** Trace boxes, keyed by the seq of their first event. */
export type Card =
  | { kind: "thinking"; seq: number; usage?: Usage; text?: string }
  | { kind: "exec"; seq: number; code?: string; output?: string }
  | { kind: "event"; seq: number; e: Ev };

export function traceCards(events: Ev[]): Card[] {
  const cards: Card[] = [];
  const open: (Card & { kind: "exec" })[] = [];
  let think: (Card & { kind: "thinking" }) | undefined;
  for (const e of events) {
    if (e.type === "state") continue;
    if (e.type === "usage" && e.scope === "main") cards.push((think = { kind: "thinking", seq: e.seq, usage: e }));
    else if (e.type === "llm_reasoning") {
      if (think && think.text == null) think.text = e.text;
      else cards.push((think = { kind: "thinking", seq: e.seq, text: e.text }));
    } else if (e.type === "code") {
      const c = { kind: "exec" as const, seq: e.seq, code: e.code };
      cards.push(c);
      open.push(c);
      think = undefined;
    } else if (e.type === "run_result") {
      const c = open.pop();
      if (c) c.output = e.output;
      else cards.push({ kind: "exec", seq: e.seq, output: e.output });
    } else cards.push({ kind: "event", seq: e.seq, e });
  }
  return cards;
}

const BASE = 10_000_000;

/** Virtuoso firstItemIndex: rows older than the first live seq count down from BASE, so prepends stay anchored. */
export function firstIndex(rows: { seq: number }[], pivot: number) {
  const i = rows.findIndex((r) => r.seq >= pivot);
  return BASE - (i < 0 ? rows.length : i);
}

export function runningJobs(events: Ev[]): number[] {
  const live = new Set<number>();
  for (const e of events) {
    if (e.type !== "job_update") continue;
    if (e.status === "running" || e.status === "detached") live.add(e.id);
    else live.delete(e.id);
  }
  return [...live].sort((a, b) => a - b);
}

export function mergeEvents(events: Ev[], batch: Ev[]): Ev[] {
  let last = events.length ? events[events.length - 1].seq : 0;
  const fresh = batch.filter((e) => e.seq > last && ((last = e.seq), true));
  return fresh.length ? events.concat(fresh) : events;
}

export const contextEdits = (events: Ev[]) =>
  events.filter((e): e is ContextEdit & { n: number } => e.type === "context_edit" && e.n != null).reverse();

export type DiffLine = { op: " " | "+" | "-"; text: string };
export type DiffRow = DiffLine | { fold: number; lines: DiffLine[] };

/** Collapse runs of more than `min` unchanged (head+tail `ctx` kept) or removed (head `ctx` kept) lines. */
export function foldDiff(lines: DiffLine[], ctx = 3, min = 8): DiffRow[] {
  const out: DiffRow[] = [];
  for (let i = 0; i < lines.length; ) {
    let j = i;
    while (j < lines.length && lines[j].op === lines[i].op) j++;
    const run = lines.slice(i, j), op = lines[i].op;
    if (op === "+" || run.length <= min) out.push(...run);
    else {
      const tail = op === " " ? ctx : 0;
      out.push(...run.slice(0, ctx), { fold: run.length - ctx - tail, lines: run.slice(ctx, run.length - tail) },
        ...run.slice(run.length - tail));
    }
    i = j;
  }
  return out;
}
