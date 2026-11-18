import { Fragment, useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import type { Option } from "./derive";

/** `label` with its first case-insensitive match of `q` marked. */
function marked(label: string, q: string | null): ReactNode {
  const i = q ? label.toLowerCase().indexOf(q.toLowerCase()) : -1;
  return i < 0 ? label : <>{label.slice(0, i)}<mark>{label.slice(i, i + q!.length)}</mark>{label.slice(i + q!.length)}</>;
}

/**
 * In-app dropdown (a native <select> opens the OS menu). With `filter` it is a combobox: the text field is the
 * trigger, typing filters, and typed text that matches nothing is kept on Enter / leaving. The list is portalled
 * to <body> (fixed, so the dialog's overflow can't clip it), spans the enclosing `.row` when `wide`, and opens
 * upwards when there is no room below.
 */
export function Picker({ value, onChange, options = [], filter, foot, wide }: {
  value: string; onChange: (v: string) => void; options?: Option[];
  filter?: (q: string) => Option[]; foot?: (shown: number) => string; wide?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState<string | null>(null); // typed text; null = not typed yet (show everything)
  const [hi, setHi] = useState(-1);
  const [pos, setPos] = useState<CSSProperties>({});
  const root = useRef<HTMLSpanElement>(null), pop = useRef<HTMLDivElement>(null);
  const opts = filter ? filter(q ?? "") : options;

  /** Close the list committing `v`: the picked value, by default the typed text (combobox), null to discard. */
  const close = (v: string | null | undefined = (filter && q?.trim()) || undefined) => {
    if (v != null && v !== value) onChange(v);
    setOpen(false), setQ(null), setHi(-1);
  };
  const show = () => {
    if (open) return;
    const r = root.current!.getBoundingClientRect(), below = innerHeight - r.bottom - 12, above = r.top - 12;
    const x = ((wide && root.current!.closest(".row")) || root.current!).getBoundingClientRect(); // wide: span the row
    const up = below < 240 && above > below;
    setPos({ left: x.left, width: Math.max(x.width, 150),
      ...(up ? { bottom: innerHeight - r.top + 4, maxHeight: above } : { top: r.bottom + 4, maxHeight: below }) });
    setHi(opts.findIndex((o) => o.value === value));
    setOpen(true);
  };

  useEffect(() => {
    if (!open) return;
    const out = (e: Event) => {
      const t = e.target as Node;
      if (!root.current?.contains(t) && !pop.current?.contains(t)) close();
    };
    const gone = () => close();
    addEventListener("mousedown", out);
    addEventListener("scroll", out, true);
    addEventListener("resize", gone);
    return () => (removeEventListener("mousedown", out), removeEventListener("scroll", out, true), removeEventListener("resize", gone));
  });
  useEffect(() => void pop.current?.querySelector(".pk-opt.hi")?.scrollIntoView({ block: "nearest" }), [hi]); // void: new Chromes return a Promise

  const key = (e: KeyboardEvent) => {
    if (e.key === "Escape" && open) return e.stopPropagation(), close(null); // only the list; the dialog stays
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = opts.length, d = e.key === "ArrowDown" ? 1 : -1;
      if (!open) show();
      else if (n) setHi((h) => (h < 0 ? (d > 0 ? 0 : n - 1) : (h + d + n) % n));
    } else if (e.key === "Enter" && open) {
      e.preventDefault();
      close(opts[hi]?.value);
    } else if (e.key === "Tab" && open) close();
  };
  const toggle = () => (open ? close() : show()); // trigger button and the combobox chevron

  return (
    <span ref={root} className="picker" onKeyDown={key}>
      {filter ? (
        <span className={`pk-trig${open ? " open" : ""}`}>
          <input value={q ?? value} placeholder="model" role="combobox" aria-expanded={open} onClick={show}
            onFocus={(e) => e.target.select()} // typing replaces the current id instead of editing it
            onChange={(e) => (show(), setQ(e.target.value), setHi(0))} />
          <button type="button" tabIndex={-1} className="pk-chev" onClick={toggle}>{open ? "▴" : "▾"}</button>
        </span>
      ) : (
        <button type="button" className={`pk-trig${open ? " open" : ""}`} aria-haspopup="listbox" aria-expanded={open} onClick={toggle}>
          <span className="v">{opts.find((o) => o.value === value)?.label ?? value}</span>
          <span className="pk-chev">{open ? "▴" : "▾"}</span>
        </button>
      )}
      {open && createPortal(
        <div ref={pop} className="pk-pop" style={pos} role="listbox">
          <div className="pk-list">
            {opts.map((o, i) => (
              <Fragment key={o.value}>
                {o.group && o.group !== opts[i - 1]?.group && <div className="pk-grp">{o.group}</div>}
                <div role="option" aria-selected={o.value === value}
                  className={`pk-opt${i === hi ? " hi" : ""}${o.value === value ? " sel" : ""}`}
                  onMouseEnter={() => setHi(i)} onMouseDown={(e) => e.preventDefault()} onClick={() => close(o.value)}>
                  <span className="ck">{o.value === value ? "✓" : ""}</span>
                  <span className="n">{marked(o.label, q)}</span>
                  {o.meta && <span className="m">{o.meta}</span>}
                </div>
              </Fragment>
            ))}
            {!opts.length && <div className="pk-opt dim">no match{q?.trim() ? ` · Enter keeps "${q.trim()}"` : ""}</div>}
          </div>
          {foot && <div className="pk-foot">{foot(opts.length)}</div>}
        </div>,
        document.body,
      )}
    </span>
  );
}
