import type { Element, ElementContent, Root, RootContent } from "hast";
import { toJsxRuntime } from "hast-util-to-jsx-runtime";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";
import rehypeParse from "rehype-parse";
import rehypeSanitize, { type Options as Schema } from "rehype-sanitize";
import { unified } from "unified";
import { api, rawUrl, timeOf, type Reply } from "./derive";

const INPUT_TYPES = ["radio", "checkbox", "text", "number", "date", "time", "email", "url", "range"];
const CLASSES = ["c1", "c2", "c3", "c4", "c5", "c6", "muted", "accent", "ok", "warn", "err", "cols"];
const PAINT = ["none", "currentColor"];
const MARKER_REF = /^url\(#[\w-]+\)$/;
const SVG_ATTRS = ["viewBox", "width", "height", "x", "y", "cx", "cy", "r", "rx", "ry", "x1", "y1", "x2", "y2", "points", "d",
  "transform", "textAnchor", "dominantBaseline", "fontSize", "fontWeight", "strokeWidth", "strokeDashArray", "opacity",
  ["fill", ...PAINT], ["stroke", ...PAINT], ["markerEnd", MARKER_REF], ["markerStart", MARKER_REF]] as const;
const SVG_TAGS = ["svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "title", "defs", "marker"];
const CONTROL = ["required", "name", "value", "checked", "placeholder", "min", "max", "step", "pattern", "multiple", "rows"];

/** Allowlist: anything not listed is unwrapped (text kept), `strip` tags go with their content. */
const SCHEMA: Schema = {
  tagNames: ["p", "h1", "h2", "h3", "h4", "ul", "ol", "li", "dl", "dt", "dd", "blockquote", "pre", "code", "strong", "em", "b",
    "i", "u", "s", "sub", "sup", "br", "hr", "span", "div", "section", "table", "thead", "tbody", "tr", "th", "td", "caption",
    "details", "summary", "figure", "figcaption", "a", "img", "fieldset", "legend", "label", "input", "select", "option",
    "optgroup", "textarea", ...SVG_TAGS],
  attributes: {
    "*": [["className", ...CLASSES]],
    a: ["href"],
    img: ["src", "alt", "width", "height"],
    input: [["type", ...INPUT_TYPES], ...CONTROL],
    select: ["name", "required", "multiple"],
    option: ["value", "selected"],
    optgroup: ["label"],
    textarea: ["name", "required", "placeholder", "rows"],
    marker: [["id", /^[\w-]+$/], "refX", "refY", "markerWidth", "markerHeight", "orient", ...SVG_ATTRS],
    ...Object.fromEntries(SVG_TAGS.filter((t) => t !== "marker").map((t) => [t, [...SVG_ATTRS]])),
    svg: SVG_ATTRS.filter((a) => a !== "transform"), // a transformed root could paint over other chat rows
  } as Schema["attributes"],
  protocols: { href: ["http", "https"], src: ["data"] },
  clobber: [],
  strip: ["script", "style", "button", "iframe", "object", "embed", "template", "noscript"],
  required: {},
  ancestors: { title: ["svg"] }, // a top-level <title> would be hoisted into the page head by React
};

type Node = Root | Element;
const isEl = (n: RootContent | ElementContent): n is Element => n.type === "element";
const prop = (e: Element, k: string) => (e.properties[k] == null ? undefined : String(e.properties[k]));
const textOf = (n: RootContent | ElementContent): string =>
  n.type === "text" ? n.value : isEl(n) ? n.children.map(textOf).join("") : "";

/** Remove children for which `drop` is true (depth-first), then call `each` on every remaining element. */
function walk(n: Node, drop: (e: Element) => boolean, each: (e: Element) => void = () => {}) {
  n.children = n.children.filter((c) => !(isEl(c) && drop(c))) as typeof n.children;
  for (const c of n.children) if (isEl(c)) walk(c, drop, each), each(c);
}

export type CleanOpts = { files: string[]; profile: string; sid: number; values?: Record<string, unknown> };

/** Parse agent HTML and reduce it to the allowlist; links, images and marker ids rewritten; `values` = locked answers. */
export function clean(html: string, { files, profile, sid, values }: CleanOpts): Root {
  const proc = unified().use(rehypeParse, { fragment: true });
  const raw = proc.parse(html);
  // a dropped `type` would turn hidden/password/file inputs into visible text fields: drop those inputs whole
  walk(raw, (e) => {
    if (e.tagName !== "input") return false;
    const type = (prop(e, "type") ?? "text").toLowerCase();
    if (e.properties.type != null) e.properties.type = type;
    return !INPUT_TYPES.includes(type);
  });
  const tree = unified().use(rehypeSanitize, SCHEMA).runSync(raw) as Root;
  walk(tree, (e) => {
    if (e.tagName !== "img") return false;
    const src = prop(e, "src") ?? "";
    if (/^data:image\//i.test(src)) return false;
    if (!files.includes(src)) return true;
    e.properties.src = rawUrl(profile, `.harness/outbox/${sid}/${src}`);
    e.data = { name: src } as unknown as Element["data"]; // for referenced()
    return false;
  }, (e) => {
    if (e.tagName === "a") {
      if (!/^https?:\/\//i.test(prop(e, "href") ?? "")) delete e.properties.href;
      else Object.assign(e.properties, { target: "_blank", rel: "noopener noreferrer" });
    }
    if (e.tagName === "marker" && e.properties.id) e.properties.id = `hm${sid}-${e.properties.id}`;
    for (const k of ["markerEnd", "markerStart"]) if (typeof e.properties[k] === "string") e.properties[k] = e.properties[k].replace("#", `#hm${sid}-`);
    if (values) lock(e, values);
    uncontrolled(e);
  });
  return tree;
}

/** Set a control's initial state to the submitted answer. */
function lock(e: Element, values: Record<string, unknown>) {
  const name = prop(e, "name");
  if (name == null) return;
  const v = values[name];
  const has = (x: string) => (Array.isArray(v) ? v.map(String).includes(x) : v === true ? x === "on" : String(v) === x);
  if (e.tagName === "input") {
    const type = prop(e, "type") ?? "text";
    if (type === "radio") e.properties.checked = v != null && String(v) === (prop(e, "value") ?? "on");
    else if (type === "checkbox") e.properties.checked = v != null && has(prop(e, "value") ?? "on");
    else e.properties.value = v == null ? "" : String(v);
  } else if (e.tagName === "textarea") e.children = [{ type: "text", value: v == null ? "" : String(v) }];
  else if (e.tagName === "select")
    walk(e, () => false, (o) => {
      if (o.tagName === "option") o.properties.selected = v != null && has(prop(o, "value") ?? textOf(o));
    });
}

/** React wants defaultValue/defaultChecked for uncontrolled controls (value/checked/selected would make them read-only). */
function uncontrolled(e: Element) {
  const p = e.properties;
  if (e.tagName === "input") {
    const box = ["radio", "checkbox"].includes(prop(e, "type") ?? "text");
    if (box && p.checked != null) (p.defaultChecked = !!p.checked), delete p.checked;
    if (!box && p.value != null) (p.defaultValue = String(p.value)), delete p.value;
  } else if (e.tagName === "textarea") {
    p.defaultValue = e.children.map(textOf).join("");
    e.children = [];
  } else if (e.tagName === "select") {
    const picked: string[] = [];
    walk(e, () => false, (o) => {
      if (o.tagName !== "option") return;
      if (o.properties.selected) picked.push(prop(o, "value") ?? textOf(o));
      delete o.properties.selected;
    });
    if (picked.length) p.defaultValue = p.multiple ? picked : picked[picked.length - 1];
  }
}

export function hasControls(tree: Root): boolean {
  let found = false;
  walk(tree, () => false, (e) => void (found ||= ["input", "select", "textarea"].includes(e.tagName)));
  return found;
}

/** Attachment names the HTML shows as images. */
export function referenced(tree: Root): Set<string> {
  const names = new Set<string>();
  walk(tree, () => false, (e) => {
    const n = (e.data as unknown as { name?: string } | undefined)?.name;
    if (n) names.add(n);
  });
  return names;
}

export const render = (tree: Root): ReactNode => toJsxRuntime(tree, { Fragment, jsx, jsxs });

/** One control (or one option of a select): `type` is the input type, or select | multi | textarea. */
export type Field = { name: string; type: string; value: string; on: boolean; label: string; legend: string };

/** Agent-facing `data` and readable `question → answer` lines from a form's controls, in document order. */
export function formAnswer(fields: Field[]): { data: Record<string, unknown>; text: string } {
  const groups = new Map<string, Field[]>();
  for (const f of fields) groups.set(f.name, [...(groups.get(f.name) ?? []), f]);
  const data: Record<string, unknown> = {};
  const lines: string[] = [];
  for (const [name, fs] of groups) {
    const on = fs.filter((f) => f.on), t = fs[0].type;
    const lone = t === "checkbox" && fs.length === 1;
    const many = t === "multi" || (t === "checkbox" && !lone);
    const q = (lone || !["radio", "checkbox", "select", "multi"].includes(t) ? fs[0].label : fs[0].legend) || fs[0].legend || name;
    let answer: string;
    if (lone) {
      if (on.length) data[name] = true;
      answer = on.length ? "yes" : "no";
    } else if (many) {
      data[name] = on.map((f) => f.value);
      answer = on.map((f) => f.label || f.value).join(", ");
    } else if (t === "radio" || t === "select") {
      if (on.length) data[name] = on[0].value;
      answer = on[0] ? on[0].label || on[0].value : "";
    } else {
      const v = fs[0].value;
      if ((t === "number" || t === "range") && v !== "") data[name] = Number(v);
      else if (t !== "number" && t !== "range") data[name] = v;
      answer = v.replace(/\s+/g, " ").trim();
    }
    lines.push(`${q} → ${answer || "—"}`);
  }
  return { data, text: lines.join("\n") };
}

const words = (n: { textContent: string | null } | null | undefined) => (n?.textContent ?? "").replace(/\s+/g, " ").trim();

/** Read the form's controls with their label (wrapping <label>, its own controls' text excluded) and fieldset legend. */
function fieldsOf(form: HTMLFormElement): Field[] {
  const out: Field[] = [];
  for (const el of Array.from(form.elements) as (HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement)[]) {
    if (!el.name) continue;
    const lab = el.closest("label")?.cloneNode(true) as HTMLLabelElement | undefined;
    lab?.querySelectorAll("select, textarea").forEach((c) => c.remove());
    const base = { name: el.name, label: words(lab), legend: words(el.closest("fieldset")?.querySelector(":scope > legend")) };
    if (el instanceof HTMLSelectElement)
      for (const o of Array.from(el.options))
        (el.multiple || o.selected) && out.push({ ...base, legend: base.label || base.legend,
          type: el.multiple ? "multi" : "select", value: o.value, on: o.selected, label: words(o) });
    else if (el instanceof HTMLTextAreaElement) out.push({ ...base, type: "textarea", value: el.value, on: true });
    else out.push({ ...base, type: el.type, value: el.value, on: el.type === "radio" || el.type === "checkbox" ? el.checked : true });
  }
  return out;
}

/** An agent message's HTML: cleaned, rendered natively; controls get one harness form that locks once answered. */
export function HtmlMessage({ profile, sid, html, files, reply }: { profile: string; sid: number; html: string; files: string[]; reply?: Reply }) {
  const [sent, setSent] = useState<Reply | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const done = reply ?? sent;
  const tree = useMemo(() => clean(html, { files, profile, sid, values: done?.data }), [html, files, profile, sid, done?.data]);
  if (!hasControls(tree)) return <div className="hm">{render(tree)}</div>;
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const answer = formAnswer(fieldsOf(e.currentTarget));
    setBusy(true);
    setError("");
    const r = await fetch(`${api(profile)}/replies/${sid}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(answer),
    }).catch(() => null);
    setBusy(false);
    // 409: answered elsewhere; lock now, the real reply arrives live. Otherwise keep the inputs and say so.
    if (r?.ok || r?.status === 409) setSent({ msg: 0, data: answer.data, ts: Date.now() / 1000 });
    else setError(`not sent (${r ? r.status : "offline"}), try again`);
  };
  return (
    <form className={`hm${done ? " locked" : ""}`} key={done ? "locked" : "open"} onSubmit={submit}>
      <fieldset className="hm-all" disabled={!!done}>{render(tree)}</fieldset>
      {done ? <div className="hm-answered">answered · {timeOf(done.ts)}</div>
        : <button type="submit" className="primary hm-submit" disabled={busy}>Submit</button>}
      {error && <div className="hm-error err">{error}</div>}
    </form>
  );
}
