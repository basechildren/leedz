import { useEffect, useRef, useState } from "react";
import { request } from "../api";
import { runDetails, runTime, runTitle, workersShort, workersText } from "../runLabel";
import type { LoadMetrics, LoadRunInfo } from "../types";
import { usePoll } from "../usePoll";

const MAX_PICK = 8;

type Row = { info: LoadRunInfo; m: LoadMetrics | undefined };

const ms = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v)}`);
const stage = (m: LoadMetrics | undefined, name: string) => m?.stages.find((s) => s.name === name && s.n);
const nameOf = (info: LoadRunInfo) => workersShort(info);

/** Bars: inquiries per second for each run. */
function ThroughputChart({ rows }: { rows: Row[] }) {
  const width = 320;
  const height = 180;
  const values = rows.map((r) => r.m?.throughput_per_s ?? 0);
  const top = Math.max(...values, 1);
  const slot = (width - 16) / rows.length;
  const bar = Math.min(40, slot * 0.6);
  return (
    <svg className="chart compare-chart" viewBox={`0 0 ${width} ${height}`} role="img"
      aria-label={`Throughput: ${rows.map((r, i) => `${nameOf(r.info)} ${values[i]} per second`).join(", ")}`}>
      <line className="axis" x1={8} y1={height - 24} x2={width - 8} y2={height - 24} />
      {rows.map((r, i) => {
        const h = (values[i] / top) * (height - 56);
        const x = 8 + slot * i + (slot - bar) / 2;
        return (
          <g key={r.info.run}>
            <rect className="bar-fill" x={x} y={height - 24 - h} width={bar} height={h} rx={2} />
            <text className="value-label" x={x + bar / 2} y={height - 30 - h} textAnchor="middle">{values[i]}</text>
            <text className="axis-label" x={x + bar / 2} y={height - 8} textAnchor="middle">{nameOf(r.info)}</text>
          </g>
        );
      })}
    </svg>
  );
}

const LINES: { key: string; label: string; pick: (r: Row) => number | undefined; cls: string }[] = [
  { key: "p50", label: "p50", pick: (r) => r.m?.e2e_ms?.p50, cls: "series" },
  { key: "p95", label: "p95", pick: (r) => r.m?.e2e_ms?.p95, cls: "series dashed" },
  { key: "p99", label: "p99", pick: (r) => r.m?.e2e_ms?.p99, cls: "series dotted" },
  { key: "queue", label: "queue p50", pick: (r) => stage(r.m, "queue")?.p50, cls: "series muted-line" },
];

/** Lines: end-to-end p50/p95/p99 and the median queue wait, across the runs. */
function LatencyChart({ rows }: { rows: Row[] }) {
  const width = 420;
  const height = 180;
  const left = 60;
  const right = 72; // room for the line labels
  const top = Math.max(...rows.flatMap((r) => LINES.map((l) => l.pick(r) ?? 0)), 1);
  const x = (i: number) => left + (rows.length === 1 ? 0.5 : i / (rows.length - 1)) * (width - left - right);
  const y = (v: number) => height - 24 - (v / top) * (height - 40);
  // End labels sit beside the last point, pushed apart so close lines stay readable.
  const ends = LINES.map((l, n) => ({ n, at: y(l.pick(rows[rows.length - 1]) ?? 0) + 4 }));
  ends.sort((a, b) => a.at - b.at);
  ends.forEach((e, i) => {
    if (i > 0) e.at = Math.max(e.at, ends[i - 1].at + 12);
  });
  for (let i = ends.length - 1; i >= 0; i--) {
    const floor = i === ends.length - 1 ? height - 28 : ends[i + 1].at - 12; // stay above the axis
    ends[i].at = Math.min(ends[i].at, floor);
  }
  const labelY = Object.fromEntries(ends.map((e) => [e.n, e.at])) as Record<number, number>;
  return (
    <svg className="chart compare-chart" viewBox={`0 0 ${width} ${height}`} role="img"
      aria-label={`Latency in ms by run: ${rows.map((r) => `${nameOf(r.info)} p50 ${ms(r.m?.e2e_ms?.p50)}, p95 ${ms(r.m?.e2e_ms?.p95)}`).join("; ")}`}>
      <line className="axis" x1={left} y1={height - 24} x2={width - right} y2={height - 24} />
      <line className="axis" x1={left} y1={12} x2={left} y2={height - 24} />
      <text className="axis-label" x={left - 4} y={16} textAnchor="end">{Math.round(top)} ms</text>
      <text className="axis-label" x={left - 4} y={height - 24} textAnchor="end">0</text>
      {rows.map((r, i) => (
        <text key={r.info.run} className="axis-label" x={x(i)} y={height - 8} textAnchor="middle">{nameOf(r.info)}</text>
      ))}
      {LINES.map((line, n) => {
        const pts = rows.map((r, i) => [x(i), y(line.pick(r) ?? 0)] as const);
        return (
          <g key={line.key}>
            <polyline className={line.cls} points={pts.map(([a, b]) => `${a.toFixed(1)},${b.toFixed(1)}`).join(" ")} />
            {pts.map(([a, b], i) => <circle key={i} className={"point " + line.key} cx={a} cy={b} r={2.5} />)}
            <text className="axis-label" x={width - right + 6} y={labelY[n]}>{line.label}</text>
          </g>
        );
      })}
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
      <path d="M6 2h4M2.5 4h11M4 4l.7 9.2a1 1 0 0 0 1 .8h4.6a1 1 0 0 0 1-.8L12 4M6.5 6.5v5M9.5 6.5v5"
        fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** "Delete run 2 workers · N=100…?" with what it removes; nothing else in the inbox is touched. */
function ConfirmDelete({ runs, busy, error, onCancel, onConfirm }: {
  runs: LoadRunInfo[];
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current;
    if (el && !el.open) el.showModal();
  }, []);
  const total = runs.reduce((n, r) => n + r.size, 0);
  const one = runs.length === 1;
  return (
    <dialog ref={dialog} onClose={onCancel} aria-labelledby="delete-title" className="confirm">
      <form method="dialog" onSubmit={(e) => { e.preventDefault(); onConfirm(); }}>
        <h2 id="delete-title">{one ? `Delete run ${runTitle(runs[0])}?` : `Delete ${runs.length} runs?`}</h2>
        <p>
          This removes {one ? "its" : "their"} {total} load-test inquir{total === 1 ? "y" : "ies"} and{" "}
          {one ? "its" : "their"} numbers. Other inquiries are not affected. This can't be undone.
        </p>
        {!one && (
          <ul className="confirm-list muted">
            {runs.slice(0, 8).map((r) => <li key={r.run}>{runTitle(r)}</li>)}
            {runs.length > 8 && <li>and {runs.length - 8} more</li>}
          </ul>
        )}
        {error && <p role="alert" className="error">{error}</p>}
        <div className="dialog-actions">
          <button type="button" className="button" onClick={onCancel} disabled={busy}>Cancel</button>
          <button type="submit" className="button danger" disabled={busy} autoFocus>
            {busy ? "Deleting…" : one ? "Delete run" : `Delete ${runs.length} runs`}
          </button>
        </div>
      </form>
    </dialog>
  );
}

type Section = { key: string; title: string; detail: string; runs: LoadRunInfo[] };

/** Sweeps first (newest first), then the runs that belong to no sweep. */
function sections(runs: LoadRunInfo[]): Section[] {
  const sweeps = new Map<string, LoadRunInfo[]>();
  const single: LoadRunInfo[] = [];
  for (const r of runs) {
    if (r.group) sweeps.set(r.group, [...(sweeps.get(r.group) ?? []), r]);
    else single.push(r);
  }
  const byWorkers = (a: LoadRunInfo, b: LoadRunInfo) => (a.workers ?? 999) - (b.workers ?? 999) || a.started - b.started;
  const out: Section[] = [...sweeps.entries()].map(([g, of]) => ({
    key: g,
    title: "Sweep",
    detail: `${runTime(Math.min(...of.map((r) => r.started)))} · ${of.length} run${of.length === 1 ? "" : "s"} · N=${of[0].size}`,
    runs: [...of].sort(byWorkers),
  }));
  if (single.length) {
    out.push({ key: "single", title: "Single runs", detail: `${Math.min(single.length, 30)} most recent`, runs: single.slice(0, 30) });
  }
  return out;
}

export function CompareRuns({ onNewRun }: { onNewRun?: () => void }) {
  const [runs, setRuns] = useState<LoadRunInfo[] | null>(null);
  const [picked, setPicked] = useState<string[] | null>(null); // null until the first list loads
  const [metrics, setMetrics] = useState<Record<string, LoadMetrics>>({});
  const [doomed, setDoomed] = useState<LoadRunInfo[] | null>(null); // runs awaiting confirmation
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const chosen = picked ?? [];

  async function remove(list: LoadRunInfo[]) {
    setDeleting(true);
    setDeleteError("");
    const gone: string[] = [];
    try {
      for (const r of list) {
        await request(`/api/load/${r.run}`, { method: "DELETE" });
        gone.push(r.run);
      }
      setDoomed(null);
    } catch (e) {
      const left = list.length - gone.length;
      setDeleteError(`${String(e).replace(/^Error: /, "")}${left > 1 ? ` (${left} runs not deleted)` : ""}`);
      setDoomed(list.filter((r) => !gone.includes(r.run)));
    } finally {
      setRuns((old) => (old ?? []).filter((r) => !gone.includes(r.run)));
      setPicked((old) => (old ?? []).filter((id) => !gone.includes(id)));
      setDeleting(false);
    }
  }
  const ask = (list: LoadRunInfo[]) => {
    setDeleteError("");
    setDoomed(list);
  };

  usePoll(async () => {
    const list = await request<LoadRunInfo[]>("/api/load").catch(() => null);
    if (!list) return;
    setRuns(list);
    let ids = picked;
    if (ids === null) {
      // Start with the latest sweep, or the four most recent runs.
      const latest = list.find((r) => r.group)?.group;
      ids = (latest ? list.filter((r) => r.group === latest) : list.slice(0, 4)).map((r) => r.run).slice(0, MAX_PICK);
      setPicked(ids);
    }
    // Fetch numbers for chosen runs that are new or still running.
    const stale = ids.filter((id) => !metrics[id] || metrics[id].completed < (list.find((r) => r.run === id)?.size ?? 0));
    const fresh = await Promise.all(stale.map((id) => request<LoadMetrics>(`/api/load/${id}`).catch(() => null)));
    if (fresh.some(Boolean)) {
      setMetrics((old) => ({ ...old, ...Object.fromEntries(fresh.filter((m): m is LoadMetrics => !!m).map((m) => [m.run, m])) }));
    }
  }, 2000);

  const toggle = (id: string, on: boolean) =>
    setPicked(on ? [...chosen, id].slice(0, MAX_PICK) : chosen.filter((p) => p !== id));
  const toggleSection = (sec: Section) => {
    const ids = sec.runs.map((r) => r.run);
    const all = ids.every((id) => chosen.includes(id));
    setPicked(all ? chosen.filter((id) => !ids.includes(id)) : [...chosen, ...ids.filter((id) => !chosen.includes(id))].slice(0, MAX_PICK));
  };

  const rows: Row[] = (runs ?? [])
    .filter((r) => chosen.includes(r.run))
    .map((info) => ({ info, m: metrics[info.run] }))
    .sort((a, b) => (a.info.workers ?? 999) - (b.info.workers ?? 999) || a.info.started - b.info.started);
  const platforms = [...new Set(rows.map((r) => r.info.setup?.platform).filter(Boolean))];
  const full = chosen.length >= MAX_PICK;

  if (runs !== null && runs.length === 0) {
    return (
      <section aria-label="Compare runs" className="compare-empty">
        <h2>No load runs yet</h2>
        <p className="muted">
          Each run records how many workers it ran against. Start one, or run a sweep of 1, 2, 4 and 8
          workers, and compare them here.
        </p>
        {onNewRun && <button className="button" onClick={onNewRun}>New run</button>}
      </section>
    );
  }

  return (
    <section aria-label="Compare runs">
      <div className="picker">
        <div className="picker-head">
          <span className="tabular" aria-live="polite"><strong>{chosen.length}</strong> of {MAX_PICK} selected</span>
          {chosen.length > 0 && (
            <span className="picker-actions">
              <button className="button text danger-text"
                onClick={() => ask((runs ?? []).filter((r) => chosen.includes(r.run)))}>
                Delete selected
              </button>
              <button className="button text" onClick={() => setPicked([])}>Clear</button>
            </span>
          )}
        </div>
        <div className="picker-list" role="group" aria-label="Runs to compare">
          {sections(runs ?? []).map((sec) => {
            const ids = sec.runs.map((r) => r.run);
            const on = ids.filter((id) => chosen.includes(id)).length;
            return (
              <div className="picker-group" key={sec.key}>
                <div className="picker-group-head">
                  <label>
                    <input type="checkbox" checked={on === ids.length} aria-label={`Select all of ${sec.title.toLowerCase()} ${sec.detail}`}
                      ref={(el) => { if (el) el.indeterminate = on > 0 && on < ids.length; }}
                      disabled={!on && full} onChange={() => toggleSection(sec)} />
                    <span className="picker-title">{sec.title}</span>
                    <span className="muted tabular">{sec.detail}</span>
                  </label>
                  {sec.key !== "single" && (
                    <button className="icon-button" onClick={() => ask(sec.runs)}
                      aria-label={`Delete sweep ${sec.detail}`} title="Delete this sweep">
                      <TrashIcon />
                    </button>
                  )}
                </div>
                <ul>
                  {sec.runs.map((r) => {
                    const checked = chosen.includes(r.run);
                    return (
                      <li key={r.run}>
                        <label className={checked ? "checked" : ""}>
                          <input type="checkbox" checked={checked} disabled={!checked && full}
                            onChange={(e) => toggle(r.run, e.target.checked)} />
                          <span className="picker-run">{workersText(r)}</span>
                          <span className="muted tabular">{runDetails(r)}</span>
                        </label>
                        <button className="icon-button" onClick={() => ask([r])}
                          aria-label={`Delete run ${runTitle(r)}`} title="Delete this run">
                          <TrashIcon />
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            );
          })}
        </div>
        {full && <p className="muted footnote">That is the most a comparison shows; clear one to add another.</p>}
      </div>
      {doomed && doomed.length > 0 && (
        <ConfirmDelete runs={doomed} busy={deleting} error={deleteError}
          onCancel={() => !deleting && setDoomed(null)} onConfirm={() => void remove(doomed)} />
      )}

      {rows.length === 0 ? (
        <p className="muted compare-none">Select runs above to compare them.</p>
      ) : (
        <>
          <table className="stages compare tabular">
            <thead>
              <tr>
                <th>Run</th><th>Done</th><th>Per second</th>
                <th>p50 ms</th><th>p95 ms</th><th>p99 ms</th><th>Queue p50 ms</th><th>Queue p95 ms</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ info, m }) => (
                <tr key={info.run}>
                  <td>
                    <div className="run-cell">
                      <span>{workersText(info)}</span>
                      <span className="muted">{runDetails(info)} · <span className="mono" title="Run id">{info.run}</span></span>
                    </div>
                  </td>
                  <td>{m ? `${m.completed}/${info.size}` : "…"}</td>
                  <td>{m?.throughput_per_s ?? "—"}</td>
                  <td>{ms(m?.e2e_ms?.p50)}</td>
                  <td>{ms(m?.e2e_ms?.p95)}</td>
                  <td>{ms(m?.e2e_ms?.p99)}</td>
                  <td>{ms(stage(m, "queue")?.p50)}</td>
                  <td>{ms(stage(m, "queue")?.p95)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="compare-charts">
            <div>
              <h2>Throughput (inquiries per second)</h2>
              <ThroughputChart rows={rows} />
            </div>
            <div>
              <h2>Latency (ms)</h2>
              <LatencyChart rows={rows} />
            </div>
          </div>
          {platforms.length > 0 && (
            <p className="footnote muted">
              Ran on {platforms.join(" and ")}. Each run sends its inquiries 8 at a time from one client;
              Cloud Run runs pin the worker service to min = max instances.
            </p>
          )}
        </>
      )}
    </section>
  );
}
