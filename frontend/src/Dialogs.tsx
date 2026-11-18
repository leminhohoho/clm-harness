import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { EFFORTS, modelOptions, rollback, type Effort, type GatewayModel, type Profile } from "./derive";
import { Picker } from "./Picker";

const DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash";
let models: Promise<GatewayModel[]> | undefined; // the gateway list rarely changes: fetch once per page load
const LEVELS = [{ value: "", label: "default" }, ...EFFORTS.map((e) => ({ value: e, label: e }))];
type Check = { s: "idle" | "checking" | "ok" | "soft" } | { s: "unknown"; error: string };

/** FastAPI errors: our own detail is a string, pydantic validation errors are a list. */
async function errorOf(r: Response) {
  const d = (await r.json().catch(() => ({}))).detail;
  return typeof d === "string" ? d : d?.[0]?.msg ?? `error ${r.status}`;
}

/** Centered card over a dimmed backdrop (a full-screen sheet on mobile); Esc is handled by the app. */
export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal" role="dialog" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head"><h3>{title}</h3><button className="x" title="close (esc)" onClick={onClose}>×</button></div>
        {children}
      </div>
    </div>
  );
}

/** One field for the model: type to filter the gateway's chat models, or keep any typed id. */
function ModelPicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [list, setList] = useState<GatewayModel[]>([]);
  useEffect(() => {
    models ??= fetch("/api/models").then((r) => r.json()).catch(() => ((models = undefined), []));
    void models.then(setList);
  }, []);
  return <Picker value={value} onChange={onChange} wide filter={(q) => modelOptions(list, q)}
    foot={(n) => `${n} of ${list.length} models · ↑↓ move · Enter pick · Esc close`} />;
}

/** The model + level being edited, the check's note to show under the fields, and whether a check is running. */
type ModelEffort = {
  model: string; effort: Effort; note: ReactNode; busy: boolean;
  setModel: (m: string) => void; setEffort: (e: Effort) => void;
};

/**
 * Every change with a level set is checked with the gateway (1-token test); a refused level snaps back to
 * `saved.effort`, or to default when that is the one refused, and says so.
 */
function useModelEffort(saved: { model: string; effort: Effort }): ModelEffort {
  const [model, setModel] = useState(saved.model);
  const [effort, setEffort] = useState<Effort>(saved.effort);
  const [check, setCheck] = useState<Check>({ s: "idle" });
  const [warn, setWarn] = useState("");
  const seq = useRef(0);
  const short = model.split("/").pop();
  useEffect(() => {
    const n = ++seq.current; // only the latest check counts
    if (!effort || !model) return setCheck({ s: "idle" });
    setCheck({ s: "checking" });
    void fetch("/api/models/check", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model, effort }),
    }).then((r) => r.json()).catch((e) => ({ ok: null, error: String(e) })).then((r) => {
      if (n !== seq.current) return;
      if (r.ok === false) {
        const to = rollback(saved.effort, effort);
        setWarn(`⚠ ${short} doesn't support "${effort}", so it went back to "${to ?? "default"}".`);
        setEffort(to);
      } else if (r.ok === true) setCheck({ s: r.reasoning || effort === "off" ? "ok" : "soft" });
      else setCheck({ s: "unknown", error: r.error ?? r.detail?.[0]?.msg ?? "no answer" });
    });
  }, [model, effort]); // eslint-disable-line react-hooks/exhaustive-deps
  const note =
    check.s === "checking" ? <span className="note dim"><span className="spin" />checking "{effort}" with {short}…</span>
    : warn ? <span className="note warn">{warn}</span>
    : check.s === "soft" ? <span className="note dim">ⓘ Accepted, but {short} returned no reasoning tokens. It may ignore this level.</span>
    : check.s === "unknown" ? <span className="note dim">ⓘ Couldn't check "{effort}" with {short}: {check.error}</span>
    : null;
  return {
    model, effort, note, busy: check.s === "checking",
    setModel: (m: string) => (setWarn(""), setModel(m)),
    setEffort: (e: Effort) => (setWarn(""), setEffort(e)),
  };
}

/** Model + Reasoning fields side by side, plus whatever goes at the end of the row (the Save button). */
function ModelFields({ m, children }: { m: ModelEffort; children?: ReactNode }) {
  return (
    <>
      <div className="row">
        <label>Model<ModelPicker value={m.model} onChange={m.setModel} /></label>
        <label className="eff">Reasoning
          <Picker value={m.effort ?? ""} options={LEVELS} onChange={(v) => m.setEffort((v || null) as Effort)} />
        </label>
        {children}
      </div>
      {m.note}
    </>
  );
}

export function NewAgent({ onCreated, onClose }: { onCreated: (name: string) => void; onClose: () => void }) {
  const [name, setName] = useState("");
  const m = useModelEffort({ model: DEFAULT_MODEL, effort: null });
  const [err, setErr] = useState("");
  const create = async (e: FormEvent) => {
    e.preventDefault();
    const r = await fetch("/api/profiles", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, model: m.model, effort: m.effort }),
    });
    if (!r.ok) return setErr(await errorOf(r));
    onCreated(name);
  };
  return (
    <Modal title="New agent" onClose={onClose}>
      <form className="form" onSubmit={(e) => void create(e)}>
        <label>Name<input autoFocus value={name} onChange={(e) => setName(e.target.value)} /></label>
        <span className="hint dim">a-z, 0-9, _ or -, up to 32 chars, starting with a letter or digit · folder data/{name || "<name>"}</span>
        <ModelFields m={m} />
        {err && <span className="err">{err}</span>}
        <div className="actions"><button type="button" onClick={onClose}>Cancel</button><button className="primary" disabled={!name || !m.model || m.busy}>Create</button></div>
      </form>
    </Modal>
  );
}

export function AgentSettings({ agent, onChanged, onDeleted, onClose }: {
  agent: Profile; onChanged: () => void; onDeleted: () => void; onClose: () => void;
}) {
  const m = useModelEffort(agent);
  const [saved, setSaved] = useState(false);
  const [typed, setTyped] = useState("");
  const [err, setErr] = useState("");
  const url = `/api/profiles/${encodeURIComponent(agent.name)}`;
  const changed = m.model !== agent.model || m.effort !== agent.effort;
  useEffect(() => setSaved(false), [m.model, m.effort]);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const r = await fetch(url, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: m.model, effort: m.effort }),
    });
    if (!r.ok) return setErr(await errorOf(r));
    setErr("");
    setSaved(true);
    onChanged();
  };
  const del = async () => {
    const r = await fetch(url, { method: "DELETE" });
    if (!r.ok) return setErr(await errorOf(r));
    onDeleted();
  };

  return (
    <Modal title={`${agent.name} · settings`} onClose={onClose}>
      <div className="form">
        <dl className="info">
          <dt>Name</dt><dd>{agent.name}</dd>
          <dt>Folder</dt><dd className="mono">data/{agent.name}</dd>
          <dt>State</dt><dd>{agent.state}</dd>
        </dl>
        <form className="form" onSubmit={(e) => void save(e)}>
          <ModelFields m={m}><button className="primary" disabled={!m.model || !changed || m.busy}>Save</button></ModelFields>
        </form>
        {saved && <span className="ok">saved · applies from the next model call</span>}
        <div className="danger-zone">
          <b className="err">Danger zone</b>
          <span>Deletes the folder and kills its jobs. Type <b>{agent.name}</b> to delete.</span>
          <div className="row">
            <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={agent.name} />
            <button className="danger" disabled={typed !== agent.name} onClick={() => void del()}>Delete</button>
          </div>
        </div>
        {err && <span className="err">{err}</span>}
      </div>
    </Modal>
  );
}
