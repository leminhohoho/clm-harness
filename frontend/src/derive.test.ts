import { describe, expect, test } from "vitest";
import { chatItems, splitImages, fmtSpan, sortTriggers, triggerCols, type Trigger, contextEdits, fileKind, firstIndex, fmtCost, fmtDur, fmtSize, fmtTok, foldDiff, highlightLines, isImage, langOf, liveReplies, mergeEvents, notifyBody, openedIds, parseDelimited, rawUrl, runningJobs, shouldNotify, timeOf, traceCards, type DiffLine, type Ev, fmtCtx, modelOptions, rollback, agentSub } from "./derive";

describe("formatters", () => {
  test("tokens", () => {
    expect(fmtTok(950)).toBe("950");
    expect(fmtTok(12400)).toBe("12.4k");
    expect(fmtTok(1_210_000)).toBe("1.21M");
  });
  test("cost: unpriced shows dash, small amounts keep precision", () => {
    expect(fmtCost(null)).toBe("—");
    expect(fmtCost(0.42)).toBe("$0.42");
    expect(fmtCost(0.0042)).toBe("$0.004");
  });
  test("durations", () => {
    expect(fmtDur(2.43)).toBe("2.4s");
    expect(fmtDur(192)).toBe("3m12s");
    expect(fmtDur(11520)).toBe("3h12m");
  });
  test("file sizes", () => {
    expect(fmtSize(0)).toBe("0 B");
    expect(fmtSize(1023)).toBe("1023 B");
    expect(fmtSize(1536)).toBe("1.5 KB");
    expect(fmtSize(2.5 * 1024 * 1024)).toBe("2.5 MB");
    expect(fmtSize(3 * 1024 ** 3)).toBe("3.0 GB");
  });
  test("bubble time is local HH:MM, blank without ts", () => {
    expect(timeOf(new Date(2026, 0, 1, 9, 5).getTime() / 1000)).toBe("09:05");
    expect(timeOf(undefined)).toBe("");
  });
});

test("chat shows user and agent messages only; opened from the REST flag or a live message_opened", () => {
  const evs: Ev[] = [
    { seq: 1, type: "user_message", id: 1, text: "hi", attachments: ["a.csv"] },
    { seq: 2, type: "notification", nseq: 1, text: "[notify] …" },
    { seq: 3, type: "llm_reasoning", text: "thinking" },
    { seq: 4, type: "message_opened", id: 1 },
    { seq: 5, type: "agent_message", id: 1, text: "**yo**", files: [{ name: "a.png", size: 3 }] },
    { seq: 6, type: "user_message", id: 2, text: "more", attachments: [] },
    { seq: 7, type: "user_message", id: 3, text: "paged", attachments: [], opened: true },
    { seq: 8, type: "user_message", id: 4, text: "paged", attachments: [], opened: false },
  ];
  const items = chatItems(evs, openedIds([...evs, { seq: 9, type: "message_opened", id: 4 }]));
  expect(items.map((i) => [i.type, i.id])).toEqual([["user_message", 1], ["agent_message", 1], ["user_message", 2], ["user_message", 3], ["user_message", 4]]);
  expect(items.map((i) => i.type === "user_message" && i.opened)).toEqual([true, false, false, true, true]);
  expect(items[1]).toMatchObject({ files: [{ name: "a.png", size: 3 }] });
});

test("chatItems merges live replies into agent rows; paged rows keep theirs", () => {
  const reply = { msg: 5, data: { a: "x" }, ts: 9 };
  const evs: Ev[] = [
    { seq: 1, type: "agent_message", id: 1, text: "", files: [], html: "<input name=a>" },
    { seq: 2, type: "agent_message", id: 2, text: "", files: [], html: "<input name=a>", reply },
    { seq: 3, type: "agent_message", id: 3, text: "", files: [], html: "<input name=a>" },
  ];
  const live: Ev[] = [{ seq: 10, ts: 9, type: "message_replied", id: 1, msg: 6, data: { a: "y" } }];
  const items = chatItems(evs, openedIds(live), liveReplies(live));
  expect(items.map((i) => i.type === "agent_message" && i.reply)).toEqual([{ msg: 6, data: { a: "y" }, ts: 9 }, reply, undefined]);
});

describe("traceCards", () => {
  const usage = (seq: number, scope = "main"): Ev =>
    ({ seq, type: "usage", scope, model: "m", tin: 10, tout: 2, cached: 0, cost: null, latency: 1 });

  test("pairs main usage with reasoning and code with its result; state is not a card", () => {
    const cards = traceCards([
      { seq: 1, type: "state", state: "thinking" },
      usage(2),
      { seq: 3, type: "llm_reasoning", text: "plan" },
      { seq: 4, type: "code", code: "x" },
      { seq: 5, type: "state", state: "executing" },
      usage(6, "sub"),
      { seq: 7, type: "run_result", output: "ok" },
      usage(8),
      { seq: 9, type: "code", code: "y" },
    ]);
    expect(cards).toEqual([
      { kind: "thinking", seq: 2, usage: usage(2), text: "plan" },
      { kind: "exec", seq: 4, code: "x", output: "ok" },
      { kind: "event", seq: 6, e: usage(6, "sub") },
      { kind: "thinking", seq: 8, usage: usage(8) },
      { kind: "exec", seq: 9, code: "y" },
    ]);
  });

  test("reasoning after a texted or missing thinking card starts its own; results go to the latest open exec", () => {
    const cards = traceCards([
      { seq: 1, type: "run_result", output: "orphan" },
      { seq: 2, type: "llm_reasoning", text: "a" },
      { seq: 3, type: "llm_reasoning", text: "b" },
      { seq: 4, type: "code", code: "p" },
      { seq: 5, type: "code", code: "q" },
      { seq: 6, type: "run_result", output: "for q" },
      { seq: 7, type: "run_result", output: "for p" },
      { seq: 8, type: "message_opened", id: 1 },
    ]);
    expect(cards.map((c) => [c.kind, c.seq])).toEqual([["exec", 1], ["thinking", 2], ["thinking", 3], ["exec", 4], ["exec", 5], ["event", 8]]);
    expect(cards[0]).toEqual({ kind: "exec", seq: 1, output: "orphan" });
    expect(cards.slice(1, 5).map((c) => ("text" in c ? c.text : "output" in c && c.output))).toEqual(["a", "b", "for p", "for q"]);
  });
});

test("firstIndex counts down for rows older than the first live seq only", () => {
  const rows = (...seqs: number[]) => seqs.map((seq) => ({ seq }));
  const base = firstIndex(rows(10, 12), 10);
  expect(firstIndex(rows(10, 12, 13), 10)).toBe(base); // live append: no shift
  expect(firstIndex(rows(3, 5, 10, 12), 10)).toBe(base - 2); // two older rows prepended
  expect(firstIndex(rows(3, 5), 10)).toBe(base - 2); // view has no live rows yet
  expect(firstIndex(rows(1, 2), 0)).toBe(base); // empty live at seed: nothing is older
});

test("images are recognised by extension, case-insensitively", () => {
  expect(["a.png", "B.JPG", "c.jpeg", "d.gif", "e.webp", "f.svg"].every(isImage)).toBe(true);
  expect(["a.csv", "png", "x.png.txt", "y.svgz"].some(isImage)).toBe(false);
});

test("fileKind picks a viewer by extension, case-insensitively, ignoring folders", () => {
  const kinds = ["a/b.PNG", "r.pdf", "x.htm", "d/x.HTML", "t.csv", "t.tsv", "R.md", "n.markdown", "a.py", "pdf", "x.pdf.txt", "csv.d/f"].map(fileKind);
  expect(kinds).toEqual(["image", "pdf", "html", "html", "csv", "tsv", "markdown", "markdown", "text", "text", "text", "text"]);
});

test("langOf maps names and extensions to highlight.js languages, unknown → null", () => {
  const langs = ["a/b.py", "c.TOML", "d.jsonl", "e.tsx", "f.yml", "g.sh", ".env", "x/.env.local", "Dockerfile", "Makefile", "h.html", "notes.txt", "README", "py"].map(langOf);
  expect(langs).toEqual(["python", "ini", "json", "typescript", "yaml", "bash", "bash", "bash", "dockerfile", "makefile", "xml", null, null, null]);
});

test("highlightLines closes spans at line ends and reopens them on the next line", () => {
  expect(highlightLines('<span class="s">"""a\nb"""</span>\nx = <span class="n">1</span>')).toEqual([
    '<span class="s">"""a</span>',
    '<span class="s">b"""</span>',
    'x = <span class="n">1</span>',
  ]);
  expect(highlightLines('<span class="a">p<span class="b">q\n\nr</span>s</span>&lt;')).toEqual([
    '<span class="a">p<span class="b">q</span></span>',
    '<span class="a"><span class="b"></span></span>',
    '<span class="a"><span class="b">r</span>s</span>&lt;',
  ]);
});

test("parseDelimited handles quotes, escaped quotes, newlines in quotes, CRLF and ragged rows", () => {
  expect(parseDelimited('a,b,c\n"x, y","say ""hi"""\r\n"multi\nline",,3\n', ",")).toEqual([
    ["a", "b", "c"],
    ["x, y", 'say "hi"', ""],
    ["multi\nline", "", "3"],
  ]);
  expect(parseDelimited("a\tb\n1\t2\t3", "\t")).toEqual([["a", "b", ""], ["1", "2", "3"]]);
  expect(parseDelimited("", ",")).toEqual([]);
});

test("rawUrl encodes each path segment but keeps the slashes", () => {
  expect(rawUrl("p1", ".harness/outbox/3/a b#1.png")).toBe("/api/p/p1/raw/.harness/outbox/3/a%20b%231.png");
  expect(rawUrl("p1", "x?.csv", true)).toBe("/api/p/p1/raw/x%3F.csv?download=1");
});

test("running jobs follow job updates", () => {
  const ids = runningJobs([
    { seq: 1, type: "job_update", id: 3, status: "running" },
    { seq: 2, type: "job_update", id: 4, status: "detached" },
    { seq: 3, type: "job_update", id: 5, status: "running" },
    { seq: 4, type: "job_update", id: 3, status: "finished" },
    { seq: 5, type: "job_update", id: 5, status: "killed" },
  ]);
  expect(ids).toEqual([4]);
});

test("mergeEvents appends a batch, dropping already-seen seqs (reconnect overlap)", () => {
  const ev = (seq: number): Ev => ({ seq, type: "state", state: "idle" });
  const evs = mergeEvents([], [ev(1), ev(2)]);
  expect(mergeEvents(evs, [ev(2)])).toBe(evs);
  expect(mergeEvents(evs, [ev(2), ev(3), ev(3), ev(4)]).map((e) => e.seq)).toEqual([1, 2, 3, 4]);
});

test("contextEdits lists numbered edits newest first, rejected ones included", () => {
  const edits = contextEdits([
    { seq: 1, type: "context_edit", ok: true, receipt: "old event without n" },
    { seq: 2, type: "context_edit", ok: true, receipt: "a", n: 1 },
    { seq: 3, type: "state", state: "idle" },
    { seq: 4, type: "context_edit", ok: false, receipt: "rejected: x", n: 2 },
  ]);
  expect(edits.map((e) => e.n)).toEqual([2, 1]);
});

describe("foldDiff", () => {
  const run = (op: DiffLine["op"], n: number, tag: string = op): DiffLine[] =>
    Array.from({ length: n }, (_, i) => ({ op, text: `${tag}${i}` }));

  test("long unchanged runs keep 3 lines of context on each side", () => {
    const lines = [...run("+", 1), ...run(" ", 10), ...run("+", 1, "b")];
    const out = foldDiff(lines);
    expect(out.map((r) => ("fold" in r ? `fold${r.fold}` : r.text))).toEqual(
      ["+0", " 0", " 1", " 2", "fold4", " 7", " 8", " 9", "b0"]);
    const fold = out[4];
    expect("fold" in fold && fold.lines.map((l) => l.text)).toEqual([" 3", " 4", " 5", " 6"]);
  });

  test("runs of up to 8 unchanged lines stay unfolded", () => {
    const lines = run(" ", 8);
    expect(foldDiff(lines)).toEqual(lines);
  });

  test("long removed runs show their head, then a fold", () => {
    const out = foldDiff(run("-", 10));
    expect(out.slice(0, 3)).toEqual(run("-", 3));
    expect(out[3]).toEqual({ fold: 7, lines: run("-", 10).slice(3) });
    expect(out).toHaveLength(4);
  });

  test("added lines are never folded", () => {
    const lines = run("+", 30);
    expect(foldDiff(lines)).toEqual(lines);
  });
});

describe("notifications", () => {
  const reading = { visible: true, focused: true, agent: "b", tab: "chat", pane: "agent" as const };

  test("silent only while the focused, visible window shows that agent's chat", () => {
    const b = { agent: "b" };
    expect(shouldNotify(b, reading)).toBe(false);
    expect(shouldNotify({ agent: "a" }, reading)).toBe(true);
    expect(shouldNotify(b, { ...reading, visible: false })).toBe(true);
    expect(shouldNotify(b, { ...reading, focused: false })).toBe(true);
    expect(shouldNotify(b, { ...reading, tab: "trace" })).toBe(true);
    expect(shouldNotify(b, { ...reading, pane: "list" })).toBe(true);
  });

  test("body is a one-line preview without markdown punctuation", () => {
    expect(notifyBody("# Done\n\n**all**  `3` _tests_ > pass", [])).toBe("Done all 3 tests pass");
    const long = notifyBody("word ".repeat(60), []);
    expect(long.endsWith("…")).toBe(true);
    expect(long.length).toBeLessThanOrEqual(141);
  });

  test("html-only messages: form or message", () => {
    expect(notifyBody("", [], "<label><input type=radio name=a></label>")).toBe("sent a form");
    expect(notifyBody("", [], "<svg></svg>")).toBe("sent a message");
    expect(notifyBody("Pick one", [], "<select name=a></select>")).toBe("Pick one");
  });

  test("files: names when there is no text, a count after text", () => {
    const f = (name: string) => ({ name, size: 1 });
    expect(notifyBody("", [f("a.csv"), f("b.png")])).toBe("📎 a.csv, b.png");
    expect(notifyBody("see", [f("a.csv")])).toBe("see · 📎 1 file");
    expect(notifyBody("see", [f("a.csv"), f("b.png")])).toBe("see · 📎 2 files");
  });
});

describe("focus", () => {
  test("minutes left, null when off or expired", async () => {
    const { focusLeft } = await import("./derive");
    expect(focusLeft(1000 + 23 * 60 + 30, 1000_000)).toBe("23m");
    expect(focusLeft(1000 + 20, 1000_000)).toBe("0m");
    expect(focusLeft(999, 1000_000)).toBeNull();
    expect(focusLeft(null, 1000_000)).toBeNull();
  });
});

describe("triggers", () => {
  const base = { note: "n", created: 0, next: null, last: null, fires: 0, status: "active", last_exit: null };
  const t = (o: Partial<Trigger> & { id: number; kind: Trigger["kind"] }) => ({ ...base, ...o }) as Trigger;

  test("spans", () => {
    expect(fmtSpan(45)).toBe("45s");
    expect(fmtSpan(5400)).toBe("1h 30m");
    expect(fmtSpan(86400 + 22 * 3600 + 59)).toBe("1d 22h");
    expect(fmtSpan(86400)).toBe("1d");
  });

  test("sort: active first, then by next", () => {
    const rows = [t({ id: 1, kind: "at", status: "done", next: 5 }), t({ id: 2, kind: "at", next: 900 }), t({ id: 3, kind: "every", interval: 60, start: 0, next: 100 })];
    expect(sortTriggers(rows).map((r) => r.id)).toEqual([3, 2, 1]);
  });

  test("columns describe schedule and state", () => {
    const now = 1000;
    expect(triggerCols(t({ id: 4, kind: "when", cmd: "test -f out/model.pt", interval: 300, deadline: now + 86400 + 22 * 3600, next: now + 60, last_exit: 1 }), now))
      .toEqual({ schedule: "when test -f out/model.pt", state: "every 5m · gives up in 1d 22h · last exit 1" });
    expect(triggerCols(t({ id: 2, kind: "every", interval: 300, start: 0, status: "cancelled", next: 2000 }), now).state).toBe("cancelled");
    expect(triggerCols(t({ id: 5, kind: "every", interval: 86400, start: 0, next: now + 3600, fires: 4 }), now).state).toBe("next in 1h · fired 4×");
    expect(triggerCols(t({ id: 3, kind: "at", at: 500, status: "done", fires: 1, last: 1220 }), now).state).toMatch(/^done · fired \d\d:\d\d \(late 12m\)$/);
  });
});

describe("splitImages", () => {
  test("no markers: one text segment", () => {
    expect(splitImages("exit 0\nok")).toEqual([{ text: "exit 0\nok" }]);
  });
  test("markers become image segments in order; other marker-shaped lines stay text", () => {
    const t = "exit 0 · 1s\nout\n[[IMAGE .harness/images/1.png]]\n[[IMAGE .harness/images/2.jpg]]\n[[IMAGE src/x.png]]\n [[IMAGE .harness/images/3.png]]";
    expect(splitImages(t)).toEqual([
      { text: "exit 0 · 1s\nout" },
      { image: ".harness/images/1.png" },
      { image: ".harness/images/2.jpg" },
      { text: "[[IMAGE src/x.png]]\n [[IMAGE .harness/images/3.png]]" },
    ]);
  });
});

describe("model + reasoning pickers", () => {
  const list = [
    { id: "deepseek/a", name: "A", context_length: 1_000_000 },
    { id: "moonshotai/Kimi-K2.5", name: "Kimi", context_length: 262_144 },
    { id: "deepseek/b", name: "B", context_length: 128_000 },
    { id: "gpt-5", name: "GPT", context_length: null },
  ];
  test("context length reads as k / M", () => {
    expect([262_144, 128_000, 1_000_000, 1_048_576, 1_050_000].map(fmtCtx)).toEqual(["262k", "128k", "1M", "1M", "1.1M"]);
    expect(fmtCtx(null)).toBe("");
  });
  test("models group by provider in first-seen order, labelled without the provider", () => {
    expect(modelOptions(list, "")).toEqual([
      { value: "deepseek/a", label: "a", meta: "1M", group: "deepseek" },
      { value: "deepseek/b", label: "b", meta: "128k", group: "deepseek" },
      { value: "moonshotai/Kimi-K2.5", label: "Kimi-K2.5", meta: "262k", group: "moonshotai" },
      { value: "gpt-5", label: "gpt-5", meta: "", group: "other" },
    ]);
  });
  test("filter is a case-insensitive substring of the full id", () => {
    expect(modelOptions(list, "KIMI").map((o) => o.value)).toEqual(["moonshotai/Kimi-K2.5"]);
    expect(modelOptions(list, "seek/").map((o) => o.value)).toEqual(["deepseek/a", "deepseek/b"]);
    expect(modelOptions(list, "nope")).toEqual([]);
  });
  test("a refused level rolls back to the saved one, or to default when the saved one is what got refused", () => {
    expect(rollback("high", "off")).toBe("high");
    expect(rollback("off", "off")).toBeNull();
    expect(rollback(null, "low")).toBeNull();
  });
  test("sidebar subtitle shows the level only when one is set", () => {
    expect(agentSub({ name: "a", model: "x/m", effort: "high", state: "idle" })).toBe("high · x/m"); // level first: long ids get cut
    expect(agentSub({ name: "a", model: "x/m", effort: null, state: "idle" })).toBe("x/m");
  });
});
