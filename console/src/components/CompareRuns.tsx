import { useState } from "react";
import { request } from "../api";
import type { LoadMetrics, LoadRunInfo } from "../types";
import { usePoll } from "../usePoll";

const MAX_PICK = 8;

type Row = { info: LoadRunInfo; m: LoadMetrics | undefined };

const ms = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v)}`);
const stage = (m: LoadMetrics | undefined, name: string) => m?.stages.find((s) => s.name === name && s.n);
const nameOf = (info: LoadRunInfo) => info.label || info.run;
const when = (t: number) =>
  new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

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

export function CompareRuns() {
  const [runs, setRuns] = useState<LoadRunInfo[]>([]);
  const [group, setGroup] = useState<string>(""); // "" until the runs load; "pick" = choose by hand
  const [picked, setPicked] = useState<string[]>([]);
  const [metrics, setMetrics] = useState<Record<string, LoadMetrics>>({});

  const groups = [...new Set(runs.map((r) => r.group).filter((g): g is string => !!g))];
  const chosen = group && group !== "pick" ? runs.filter((r) => r.group === group).map((r) => r.run) : picked;

  usePoll(async () => {
    const list = await request<LoadRunInfo[]>("/api/load").catch(() => null);
    if (!list) return;
    setRuns(list);
    if (!group) {
      const latest = list.find((r) => r.group)?.group;
      setGroup(latest ?? "pick");
      if (!latest) setPicked(list.slice(0, 4).map((r) => r.run));
    }
    // Fetch numbers for chosen runs that are new or still running.
    const ids = (group && group !== "pick" ? list.filter((r) => r.group === group).map((r) => r.run) : picked)
      .filter((id) => !metrics[id] || metrics[id].completed < (list.find((r) => r.run === id)?.size ?? 0));
    const fresh = await Promise.all(ids.map((id) => request<LoadMetrics>(`/api/load/${id}`).catch(() => null)));
    if (fresh.some(Boolean)) {
      setMetrics((old) => ({ ...old, ...Object.fromEntries(fresh.filter((m): m is LoadMetrics => !!m).map((m) => [m.run, m])) }));
    }
  }, 2000);

  const rows: Row[] = runs
    .filter((r) => chosen.includes(r.run))
    .map((info) => ({ info, m: metrics[info.run] }))
    .sort((a, b) => (a.info.workers ?? 999) - (b.info.workers ?? 999) || a.info.started - b.info.started);
  const platforms = [...new Set(rows.map((r) => r.info.setup?.platform).filter(Boolean))];

  return (
    <section aria-label="Compare runs">
      <div className="load-controls">
        <label>
          Runs
          <select value={group} onChange={(e) => setGroup(e.target.value)}>
            {groups.map((g) => {
              const of = runs.filter((r) => r.group === g);
              return (
                <option key={g} value={g}>
                  Sweep {g} · {when(Math.min(...of.map((r) => r.started)))} · {of.length} runs
                </option>
              );
            })}
            <option value="pick">Choose runs…</option>
          </select>
        </label>
        <p className="muted compare-hint">
          Run a sweep with <code>make worker-sweep</code> locally or <code>scripts/worker_sweep.sh</code> in
          the cloud; each run records the worker setup it ran against.
        </p>
      </div>

      {group === "pick" && (
        <fieldset className="run-picker">
          <legend className="muted">Pick up to {MAX_PICK} runs</legend>
          {runs.slice(0, 30).map((r) => (
            <label key={r.run}>
              <input type="checkbox" checked={picked.includes(r.run)}
                disabled={!picked.includes(r.run) && picked.length >= MAX_PICK}
                onChange={(e) => setPicked(e.target.checked ? [...picked, r.run] : picked.filter((p) => p !== r.run))} />
              <span>{nameOf(r)}</span>
              <span className="muted tabular">{r.size} · {r.source === "gmail" ? "Gmail" : "API"} · {when(r.started)}</span>
            </label>
          ))}
          {!runs.length && <p className="muted">No load runs yet.</p>}
        </fieldset>
      )}

      {rows.length > 0 && (
        <>
          <table className="stages compare tabular">
            <thead>
              <tr>
                <th>Run</th><th>Workers</th><th>Done</th><th>Per second</th>
                <th>p50 ms</th><th>p95 ms</th><th>p99 ms</th><th>Queue p50</th><th>Queue p95</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ info, m }) => (
                <tr key={info.run}>
                  <td>{nameOf(info)} <span className="muted mono">{info.run}</span></td>
                  <td>{info.workers ?? "—"}</td>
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
              Ran on {platforms.join(" and ")}
              {rows[0].info.setup.concurrency ? `, ${rows[0].info.setup.concurrency} request per worker at a time` : ""}.
              Each run sends {rows[0].info.size} inquiries, 8 at a time from one client.
            </p>
          )}
        </>
      )}
    </section>
  );
}
