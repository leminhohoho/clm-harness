import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { clean, formAnswer, hasControls, referenced, render, type Field } from "./html";

const opt = { files: ["plot.png"], profile: "a", sid: 7 };
const html = (src: string, values?: Record<string, unknown>) => renderToStaticMarkup(<>{render(clean(src, { ...opt, values }))}</>);

describe("sanitizer", () => {
  it("drops script, handlers, style, iframes and dangerous URLs", () => {
    const out = html(`<p onclick="x()" style="color:red">hi<script>alert(1)</script></p><style>p{}</style>
      <iframe src="https://e.com"></iframe><object data="x"></object><a href="javascript:alert(1)">j</a>
      <a href="/api/p/a/stop">rel</a><a href="https://ok.com" onmouseover="x">ok</a><img src="https://e.com/t.png">
      <svg onload="x()"><script>1</script><foreignObject><p>f</p></foreignObject></svg><meta http-equiv="refresh">`);
    expect(out).not.toMatch(/script|alert|onclick|onmouseover|onload|style|iframe|object|javascript|e\.com|meta|foreignObject/i);
    expect(out).toContain("<p>hi</p>");
    expect(out).toContain('<a href="https://ok.com" target="_blank" rel="noopener noreferrer">ok</a>');
    expect(out).toContain("<a>rel</a>");
  });

  it("keeps only harness classes and currentColor/none fill and stroke", () => {
    const out = html(`<div class="cols evil"><span class="c1 accent app-header">x</span></div>
      <svg viewBox="0 0 10 10"><rect class="c2 x" fill="red" stroke="currentColor" x="1" width="3"/>
      <circle fill="none" stroke="#f00" r="2"/><path fill="url(#g)" d="M0 0"/></svg>`);
    expect(out).toContain('<div class="cols"><span class="c1 accent">x</span></div>');
    expect(out).toMatch(/<rect class="c2" stroke="currentColor" x="1" width="3">/);
    expect(out).toMatch(/<circle fill="none" r="2">/);
    expect(out).not.toMatch(/red|#f00|url\(#g\)|evil|app-header/);
    expect(out).toContain('viewBox="0 0 10 10"');
  });

  it("prefixes marker ids per message and drops other ids", () => {
    const out = html(`<p id="root">x</p><svg><defs><marker id="arr" refX="5" orient="auto"><path d="M0 0"/></marker></defs>
      <line x1="0" x2="5" marker-end="url(#arr)" stroke-dasharray="2 2"/><line marker-start="url(https://e.com/x)"/></svg>`);
    expect(out).toContain('<marker id="hm7-arr" refX="5" orient="auto">');
    expect(out).toContain('marker-end="url(#hm7-arr)"');
    expect(out).toContain('stroke-dasharray="2 2"');
    expect(out).not.toMatch(/root|e\.com/);
  });

  it("rewrites attachment images, keeps data:image, drops others", () => {
    const out = html(`<img src="plot.png" alt="p" width="200"><img src="other.png"><img src="data:image/png;base64,AA">
      <img src="data:text/html;base64,AA"><img src="../../secret.png">`);
    expect(out).toContain('<img src="/api/p/a/raw/.harness/outbox/7/plot.png" alt="p" width="200"/>');
    expect(out).toContain('<img src="data:image/png;base64,AA"/>');
    expect(out.match(/<img/g)).toHaveLength(2);
    expect(referenced(clean(`<img src="plot.png">`, opt))).toEqual(new Set(["plot.png"]));
  });

  it("keeps allowed controls, drops buttons and bad input types, unwraps forms", () => {
    const src = `<form action="https://e.com"><fieldset><legend>Q</legend>
      <label><input type="radio" name="a" value="x" checked> X</label>
      <label><input type="checkbox" name="b" value="y" required> Y</label></fieldset>
      <input type="hidden" name="h" value="s"><input type="password" name="p"><input type="file" name="f">
      <input type="submit"><button>go</button><input type="image" src="x">
      <label>N <input type="number" name="n" min="1" max="5" value="2"></label>
      <select name="s"><option value="1">one</option><option value="2" selected>two</option></select>
      <textarea name="t" rows="3">hello</textarea></form>`;
    const tree = clean(src, opt);
    expect(hasControls(tree)).toBe(true);
    expect(hasControls(clean("<p>x</p>", opt))).toBe(false);
    const out = html(src);
    expect(out).not.toMatch(/<form|action|hidden|password|type="file"|submit|<button|go<|type="image"/);
    expect(out).toContain('<input type="radio" name="a" checked="" value="x"/>');
    expect(out).toContain('<input type="checkbox" required="" name="b" value="y"/>');
    expect(out).toContain('<input type="number" min="1" max="5" name="n" value="2"/>');
    expect(out).toMatch(/<option value="2" selected="">two<\/option>/);
    expect(out).toContain('<textarea name="t" rows="3">hello</textarea>');
  });

  it("shows submitted values when locked", () => {
    const src = `<input type="radio" name="a" value="x" checked><input type="radio" name="a" value="y">
      <input type="checkbox" name="b" value="1"><input type="checkbox" name="b" value="2"><input type="checkbox" name="c">
      <input name="t" value="draft"><select name="s"><option value="1" selected>1</option><option value="2">2</option></select>
      <textarea name="ta">old</textarea>`;
    const out = html(src, { a: "y", b: ["2"], c: true, t: "final", s: "2", ta: "new" });
    expect(out).toContain('<input type="radio" name="a" value="x"/>');
    expect(out).toContain('<input type="radio" name="a" checked="" value="y"/>');
    expect(out).toContain('<input type="checkbox" name="b" value="1"/>');
    expect(out).toContain('<input type="checkbox" name="b" checked="" value="2"/>');
    expect(out).toContain('<input type="checkbox" name="c" checked=""/>');
    expect(out).toContain('<input name="t" value="final"/>');
    expect(out).toMatch(/<option value="1">1<\/option><option value="2" selected="">2<\/option>/);
    expect(out).toContain('<textarea name="ta">new</textarea>');
  });
});

describe("sanitizer edge cases", () => {
  it("keeps title only inside svg and lowercases input types", () => {
    const out = html(`<title>Page</title><svg><g><title>tip</title></g></svg><input type="HIDDEN" name="h"><input type="Radio" name="r">
      <svg transform="scale(9)"><g transform="translate(1)"/></svg>`);
    expect(out).not.toMatch(/<title>Page|HIDDEN|scale/);
    expect(out).toContain("<title>tip</title>");
    expect(out).toContain('<input type="radio" name="r"/>');
    expect(out).toContain('<g transform="translate(1)">');
  });
});

describe("formAnswer", () => {
  const f = (p: Partial<Field>): Field => ({ name: "x", type: "text", value: "", on: true, label: "", legend: "", ...p });
  it("maps values and builds readable lines", () => {
    const { data, text } = formAnswer([
      f({ name: "size", type: "radio", value: "s", on: false, label: "Small", legend: "Size?" }),
      f({ name: "size", type: "radio", value: "m", label: "Medium", legend: "Size?" }),
      f({ name: "tags", type: "checkbox", value: "a", label: "Alpha", legend: "Tags" }),
      f({ name: "tags", type: "checkbox", value: "b", on: false, label: "Beta", legend: "Tags" }),
      f({ name: "agree", type: "checkbox", value: "on", label: "I agree" }),
      f({ name: "news", type: "checkbox", value: "on", on: false, label: "Newsletter" }),
      f({ name: "n", type: "number", value: "3", label: "How many" }),
      f({ name: "r", type: "range", value: "0.5", label: "Level" }),
      f({ name: "empty", type: "number", value: "", label: "Optional" }),
      f({ name: "s", type: "select", value: "2", label: "two", legend: "Pick" }),
      f({ name: "m", type: "multi", value: "1", label: "one", legend: "Many" }),
      f({ name: "m", type: "multi", value: "3", label: "three", legend: "Many" }),
      f({ name: "note", type: "textarea", value: "hi\nthere", label: "Note" }),
      f({ name: "none", type: "radio", value: "q", on: false, label: "Q", legend: "Unanswered" }),
    ]);
    expect(data).toEqual({ size: "m", tags: ["a"], agree: true, n: 3, r: 0.5, s: "2", m: ["1", "3"], note: "hi\nthere" });
    expect(text.split("\n")).toEqual([
      "Size? → Medium", "Tags → Alpha", "I agree → yes", "Newsletter → no", "How many → 3", "Level → 0.5",
      "Optional → —", "Pick → two", "Many → one, three", "Note → hi there", "Unanswered → —",
    ]);
  });
  it("falls back to the field name without labels", () => {
    expect(formAnswer([f({ name: "city", value: "Hanoi" })]).text).toBe("city → Hanoi");
  });
});
