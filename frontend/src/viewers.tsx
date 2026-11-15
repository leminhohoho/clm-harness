import hljs from "highlight.js/lib/common";
import dockerfile from "highlight.js/lib/languages/dockerfile";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import workerSrc from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { memo, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { TableVirtuoso } from "react-virtuoso";
import { highlightLines, parseDelimited } from "./derive";

hljs.registerLanguage("dockerfile", dockerfile);

/** Numbered, highlighted source; `lang` null = plain text. */
export const Code = memo(({ text, lang }: { text: string; lang: string | null }) => {
  const lines = useMemo(
    () => highlightLines(hljs.highlight(text.replace(/\n$/, ""), { language: lang ?? "plaintext", ignoreIllegals: true }).value),
    [text, lang]);
  return <pre className="raw numbered">{lines.map((h, i) => <span key={i} className="ln" dangerouslySetInnerHTML={{ __html: h || " " }} />)}</pre>;
});

/** CSV/TSV as a table with a sticky header; only visible rows are in the DOM. */
export const Table = memo(({ text, sep }: { text: string; sep: string }) => {
  const [head = [], ...rows] = useMemo(() => parseDelimited(text, sep), [text, sep]);
  return (
    <TableVirtuoso className="tbl" data={rows}
      fixedHeaderContent={() => <tr>{head.map((c, i) => <th key={i} title={c}>{c}</th>)}</tr>}
      itemContent={(_, r) => r.map((c, i) => <td key={i} title={c}>{c}</td>)} />
  );
});

const MAX_DPR = 2; // caps canvas memory (iOS Safari limits total canvas size)

/** One PDF page: rendered while near the scroll viewport, released when far, so memory stays bounded. */
function Page({ doc, n, width, aspect: guess, root }: { doc: PDFDocumentProxy; n: number; width: number; aspect: number; root: RefObject<HTMLDivElement | null> }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const [near, setNear] = useState(false);
  const [aspect, setAspect] = useState(guess);
  useEffect(() => {
    const io = new IntersectionObserver(([e]) => setNear(e.isIntersecting), { root: root.current, rootMargin: "100% 0px" });
    io.observe(ref.current!);
    return () => io.disconnect();
  }, [root]);
  useEffect(() => {
    const c = ref.current!;
    if (!near || !width) return void (c.width = c.height = 0);
    let live = true, task: RenderTask | undefined;
    void doc.getPage(n).then((p) => {
      if (!live) return;
      const base = p.getViewport({ scale: 1 });
      const vp = p.getViewport({ scale: (width / base.width) * Math.min(devicePixelRatio, MAX_DPR) });
      setAspect(base.height / base.width);
      c.width = vp.width;
      c.height = vp.height;
      task = p.render({ canvas: c, viewport: vp });
      task.promise.catch(() => {}); // cancelled by a newer width or scrolling away
    });
    return () => void ((live = false), task?.cancel());
  }, [near, width, doc, n]);
  return <canvas ref={ref} className="page" style={{ width, height: width * aspect }} />;
}

/** All pages of a PDF via pdf.js (loaded on first use), fitted to the pane width. */
export function PdfView({ url, onPages }: { url: string; onPages: (n: number) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<{ pdf: PDFDocumentProxy; aspect: number } | null>();
  const [width, setWidth] = useState(0);
  useEffect(() => {
    let live = true, task: PDFDocumentLoadingTask | undefined;
    setDoc(undefined);
    (async () => {
      const pdfjs = await import("pdfjs-dist"); // lazy chunk: pdf.js (~1 MB) loads only when a PDF is opened
      if (!live) return;
      pdfjs.GlobalWorkerOptions.workerSrc = workerSrc;
      task = pdfjs.getDocument({ url });
      const pdf = await task.promise;
      const vp = (await pdf.getPage(1)).getViewport({ scale: 1 });
      if (!live) return;
      setDoc({ pdf, aspect: vp.height / vp.width });
      onPages(pdf.numPages);
    })().catch(() => live && setDoc(null));
    return () => void ((live = false), task?.destroy());
  }, [url]);
  useEffect(() => {
    const el = box.current!;
    const ro = new ResizeObserver(() => setWidth(Math.max(0, el.clientWidth - 32)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return (
    <div ref={box} className="pdf">
      {doc === null ? <div className="preview err">can't render this PDF</div>
        : doc === undefined ? <div className="preview dim">loading…</div>
        : Array.from({ length: doc.pdf.numPages }, (_, i) => <Page key={i} doc={doc.pdf} n={i + 1} width={width} aspect={doc.aspect} root={box} />)}
    </div>
  );
}
