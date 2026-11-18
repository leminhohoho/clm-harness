import { memo, useEffect, useState } from "react";
import { api, sortTriggers, triggerCols, type Ev, type Trigger } from "./derive";

export const TriggersView = memo(function TriggersView({ live, profile }: { live: Ev[] | null; profile: string }) {
  const [rows, setRows] = useState<Trigger[] | null>(null);
  const [now, setNow] = useState(Date.now() / 1000);
  const updated = live?.findLast((e) => e.type === "trigger_update")?.seq;

  const load = () => void fetch(`${api(profile)}/triggers`).then((r) => r.json()).then((d) => setRows(sortTriggers(d)), () => {});
  useEffect(load, [profile, updated]);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 30_000);
    return () => clearInterval(t);
  }, []);

  if (!rows?.length) return <div className="view"><div className="dim empty pad">{rows ? "no triggers — the agent creates them with h.at, h.every and h.when." : "loading…"}</div></div>;
  return (
    <div className="view">
      <div className="scroll triggers">
        {rows.map((t) => {
          const { schedule, state } = triggerCols(t, now);
          return (
            <div key={t.id} className={`trow ${t.status === "active" ? "" : "off"}`}>
              <span className="dim">#{t.id}</span>
              <b className="tnote">{t.note}</b>
              <span className="tsched" title={schedule}>{schedule}</span>
              <span className="dim tstate">{state}</span>
              {t.status === "active"
                ? <button onClick={() => void fetch(`${api(profile)}/triggers/${t.id}`, { method: "DELETE" }).then(load)}>cancel</button>
                : <span />}
            </div>
          );
        })}
      </div>
    </div>
  );
});
