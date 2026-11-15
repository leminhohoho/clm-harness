import { useEffect, useState, type ReactNode } from "react";
import { Md } from "./ChatView";
import { api, fileKind, fmtSize, langOf, rawUrl } from "./derive";
import { Code, PdfView, Table } from "./viewers";

type Entry = { name: string; dir: boolean; size: number; mtime: number };
type Sel = { path: string; size: number };
const TEXT_LIMIT = 1 << 20;
const TABLE_LIMIT = 20 << 20;

type Content = { rev: number } & ({ text: string } | { binary: true } | { status: number });

function FilePane({ profile, sel, rev }: { profile: string; sel: Sel; rev: number }) {
  const [content, setContent] = useState<Content>();
  const [src, setSrc] = useState(false);
  const [pages, setPages] = useState(0);
  const kind = fileKind(sel.path);
  const table = kind === "csv" || kind === "tsv";
  const limit = src || !table ? TEXT_LIMIT : TABLE_LIMIT;
  const url = `${rawUrl(profile, sel.path)}?r=${rev}`;
  const fetches = kind !== "image" && kind !== "pdf" && sel.size <= limit;
  useEffect(() => {
    if (!fetches) return;
    let live = true;
    fetch(url).then(async (r) => {
      const bytes = r.ok ? new Uint8Array(await r.arrayBuffer()) : null;
      if (!live) return;
      setContent(!bytes ? { rev, status: r.status } : bytes.subarray(0, 8192).includes(0) ? { rev, binary: true }
        : { rev, text: new TextDecoder().decode(bytes) });
    });
    return () => void (live = false);
  }, [url, fetches]);

  const cur = content?.rev === rev ? content : undefined;
  const body: ReactNode =
    kind === "image" ? <div className="preview"><img src={url} alt={sel.path} /></div>
    : kind === "pdf" ? <PdfView url={url} onPages={setPages} />
    : kind === "html" && !src ? <iframe className="frame" sandbox="allow-scripts" src={url} title={sel.path} />
    : sel.size > limit ? <div className="preview dim">too large to preview · {fmtSize(sel.size)}</div>
    : !cur ? <div />
    : "status" in cur ? <div className="preview err">not readable ({cur.status}) · deleted, or a link outside the agent folder</div>
    : "binary" in cur ? <div className="preview dim">binary file · {fmtSize(sel.size)}</div>
    : src || kind === "text" ? <Code text={cur.text} lang={langOf(sel.path)} />
    : kind === "markdown" ? <div className="md-file"><Md text={cur.text} /></div>
    : <Table text={cur.text} sep={kind === "csv" ? "," : "\t"} />;
  return (
    <div className="file">
      <div className="bar">
        <span className="name">{sel.path} · {fmtSize(sel.size)}{pages ? ` · ${pages} page${pages > 1 ? "s" : ""}` : ""}</span>
        {(table || kind === "html" || kind === "markdown") && (
          <span className="tabs">
            <button className={`tab ${src ? "" : "active"}`} onClick={() => setSrc(false)}>{table ? "table" : "preview"}</button>
            <button className={`tab ${src ? "active" : ""}`} onClick={() => setSrc(true)}>source</button>
          </span>
        )}
        <a href={rawUrl(profile, sel.path, true)}>Download</a>
      </div>
      {body}
    </div>
  );
}

export function FilesView({ profile }: { profile: string }) {
  const [kids, setKids] = useState(new Map<string, Entry[]>());
  const [open, setOpen] = useState<Set<string>>(new Set([""]));
  const [sel, setSel] = useState<Sel>();
  const [rev, setRev] = useState(0);

  const load = (path: string) =>
    fetch(`${api(profile)}/tree?path=${encodeURIComponent(path)}`)
      .then((r) => (r.ok ? r.json() : []))
      .then((entries: Entry[]) => setKids((k) => new Map(k).set(path, entries)));

  useEffect(() => void load(""), [profile]);

  const toggle = (path: string) => {
    const next = new Set(open);
    if (next.delete(path)) return setOpen(next);
    setOpen(next.add(path));
    void load(path);
  };
  const refresh = () => {
    open.forEach((p) => void load(p));
    setRev((r) => r + 1);
  };

  const tree = (dir: string, depth: number): ReactNode =>
    (kids.get(dir) ?? []).map((e) => {
      const path = dir ? `${dir}/${e.name}` : e.name;
      return (
        <div key={path}>
          <button className={`node ${sel?.path === path ? "sel" : ""}`} style={{ paddingLeft: 10 + depth * 14 }} title={path}
            onClick={() => (e.dir ? toggle(path) : setSel({ path, size: e.size }))}>
            <span className="tw">{e.dir ? (open.has(path) ? "▾" : "▸") : ""}</span>{e.name}
          </button>
          {e.dir && open.has(path) && tree(path, depth + 1)}
        </div>
      );
    });

  return (
    <div className="view split files">
      <nav className="side">
        <div className="side-head"><span>agent folder · {profile}</span><button title="refresh" onClick={refresh}>↻</button></div>
        {tree("", 0)}
      </nav>
      {sel ? <FilePane key={sel.path} profile={profile} sel={sel} rev={rev} />
        : <div className="dim empty pad">select a file to view it.</div>}
    </div>
  );
}
