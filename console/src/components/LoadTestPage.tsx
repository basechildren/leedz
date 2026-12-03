import { useState } from "react";
import { request } from "../api";
import type { Config, LoadMetrics, StatusReport } from "../types";
import { usePoll } from "../usePoll";
import { CompareRuns } from "./CompareRuns";

const SIZES = [10, 50, 100, 200];
const BATCH = 8; // requests in flight at once from this browser
const STAGES: Record<string, string> = {
  intake: "Email → push (Gmail source)",
  publish: "Accept → task queued",
  queue: "Queue wait (until a worker claims it)",
  processing: "Processing (retrieval and answer)",
  delivery: "Delivery records",
};

type Run = { id: string; size: number; source: "api" | "gmail"; submitted: number; error: string };

const newRunId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(4)), (b) => b.toString(16).padStart(2, "0")).join("");

const ms = (value: number | undefined) => (value === undefined ? "—" : `${Math.round(value)} ms`);

function Chart({ points }: { points: LoadMetrics["series"] }) {
  const width = 640;
  const height = 160;
  if (points.length < 2) {
    return <div className="chart empty-chart muted">The latency line appears as inquiries complete.</div>;
  }
  const maxT = Math.max(...points.map((p) => p.t), 1);
  const maxMs = Math.max(...points.map((p) => p.ms), 1);
  const x = (t: number) => (t / maxT) * (width - 64) + 60;
  const y = (v: number) => height - 20 - (v / maxMs) * (height - 32);
  const line = points.map((p) => `${x(p.t).toFixed(1)},${y(p.ms).toFixed(1)}`).join(" ");
  return (
    <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img"
      aria-label={`End-to-end latency over ${maxT.toFixed(1)} seconds, up to ${Math.round(maxMs)} ms`}>
      <line className="axis" x1={60} y1={height - 20} x2={width - 4} y2={height - 20} />
      <line className="axis" x1={60} y1={12} x2={60} y2={height - 20} />
      <text className="axis-label" x={56} y={16} textAnchor="end">{Math.round(maxMs)} ms</text>
      <text className="axis-label" x={56} y={height - 20} textAnchor="end">0</text>
      <text className="axis-label" x={width - 4} y={height - 4} textAnchor="end">{maxT.toFixed(1)} s</text>
      <polyline className="series" points={line} />
    </svg>
  );
}

export function LoadTestPage({ config, report }: { config: Config | null; report: StatusReport | null }) {
  const properties = config?.properties ?? {};
  const questions = config?.load?.questions ?? [];
  const max = config?.load?.max ?? 200;
  const [size, setSize] = useState(10);
  const [source, setSource] = useState<"api" | "gmail">("api");
  const [chosen, setChosen] = useState<string[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [metrics, setMetrics] = useState<LoadMetrics | null>(null);
  const [view, setView] = useState<"run" | "compare">("run");

  const props = chosen.length ? chosen : Object.keys(properties);
  const running = !!run && !run.error && (!metrics || metrics.completed < run.size);

  usePoll(async () => {
    if (!run) return;
    try {
      setMetrics(await request<LoadMetrics>(`/api/load/${run.id}`));
    } catch {
      /* keep the last numbers */
    }
  }, 1500);

  async function start() {
    const id = newRunId();
    const current: Run = { id, size, source, submitted: 0, error: "" };
    setRun(current);
    setMetrics(null);
    try {
      // Recorded first, so Compare runs lists it with its size and source.
      await request(`/api/load/${id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ size, source }),
      });
      if (source === "gmail") {
        await request(`/api/load/${id}/gmail`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ count: size, properties: props }),
        });
        setRun({ ...current, submitted: size });
        return;
      }
      let sent = 0;
      const one = (n: number) =>
        request(`/api/inquiries`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": `load-${id}-${n}` },
          body: JSON.stringify({
            property_id: props[n % props.length],
            message: questions[n % questions.length],
            reply_to: `load-${id}-${n}@example.test`,
            load_run: id,
          }),
        }).then(() => {
          sent += 1;
          setRun((r) => (r && r.id === id ? { ...r, submitted: sent } : r));
        });
      for (let n = 0; n < size; n += BATCH) {
        await Promise.all(Array.from({ length: Math.min(BATCH, size - n) }, (_, i) => one(n + i)));
      }
    } catch (e) {
      setRun((r) => (r && r.id === id ? { ...r, error: String(e) } : r));
    }
  }

  const services = (report?.groups ?? [])
    .flatMap((g) => g.services)
    .filter((s) => s.state !== "not_configured" && s.ms !== null);
  const e2e = metrics?.e2e_ms;
  return (
    <div className="content wide">
      <h1>Load test</h1>
      <p className="muted lede">
        Sends a batch of inquiries and measures each one from the timestamps it stores. Load-test
        inquiries always use deterministic extraction and only capture their emails, so a run
        spends no model credits and sends no mail.
      </p>
      <div className="segmented" role="tablist" aria-label="Load test view">
        <button role="tab" aria-selected={view === "run"} className={view === "run" ? "active" : ""}
          onClick={() => setView("run")}>New run</button>
        <button role="tab" aria-selected={view === "compare"} className={view === "compare" ? "active" : ""}
          onClick={() => setView("compare")}>Compare runs</button>
      </div>
      {view === "compare" ? <CompareRuns /> : <>

      <section className="load-controls" aria-label="Run settings">
        <label>
          Inquiries
          <select value={size} onChange={(e) => setSize(Number(e.target.value))} disabled={running}>
            {SIZES.filter((s) => s <= max).map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </label>
        <fieldset className="choice" disabled={running}>
          <legend>Source</legend>
          <label><input type="radio" checked={source === "api"} onChange={() => setSource("api")} /> API</label>
          <label title={config?.gmail ? "" : "Gmail intake is not configured"}>
            <input type="radio" checked={source === "gmail"} disabled={!config?.gmail}
              onChange={() => setSource("gmail")} /> Gmail inbox
          </label>
        </fieldset>
        <fieldset className="choice" disabled={running}>
          <legend>Properties</legend>
          {Object.entries(properties).map(([id, name]) => (
            <label key={id}>
              <input type="checkbox" checked={props.includes(id)}
                onChange={(e) => {
                  const next = e.target.checked ? [...props, id] : props.filter((p) => p !== id);
                  setChosen(next.length ? next : []);
                }} /> {name}
            </label>
          ))}
        </fieldset>
        <button className="button primary" onClick={() => void start()} disabled={running || !config}>
          {running ? "Running…" : "Start"}
        </button>
      </section>

      {run && (
        <>
          <p className="muted run-line tabular">
            Run <span className="mono">{run.id}</span> · {run.source === "gmail" ? "Gmail inbox" : "API"} ·{" "}
            {run.source === "api" ? `${run.submitted}/${run.size} submitted` : run.submitted ? "imported" : "importing…"}
            {run.error && <span className="state bad"> · {run.error}</span>}
          </p>
          <dl className="stats tabular">
            <div><dt>Completed</dt><dd>{metrics?.completed ?? 0}<span className="muted">/{run.size}</span></dd></div>
            <div><dt>In flight</dt><dd>{metrics?.in_flight ?? 0}</dd></div>
            <div><dt>Failed</dt><dd className={metrics?.failed ? "state bad" : ""}>{metrics?.failed ?? 0}</dd></div>
            <div><dt>Throughput</dt><dd>{metrics?.throughput_per_s ?? 0}<span className="muted">/s</span></dd></div>
            <div><dt>p50</dt><dd>{ms(e2e?.p50)}</dd></div>
            <div><dt>p95</dt><dd>{ms(e2e?.p95)}</dd></div>
            <div><dt>p99</dt><dd>{ms(e2e?.p99)}</dd></div>
          </dl>

          <h2>End-to-end latency as inquiries complete</h2>
          <Chart points={metrics?.series ?? []} />

          <h2>Where the time goes</h2>
          <table className="stages tabular">
            <thead>
              <tr><th>Stage</th><th>n</th><th>p50</th><th>p95</th></tr>
            </thead>
            <tbody>
              {(metrics?.stages ?? []).filter((s) => s.n).map((s) => (
                <tr key={s.name}>
                  <td>{STAGES[s.name] ?? s.name}</td><td>{s.n}</td><td>{ms(s.p50)}</td><td>{ms(s.p95)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      </>}

      <h2>Services right now</h2>
      <ul className="service-ms tabular">
        {services.map((s) => (
          <li key={s.id}>
            <span className={"dot " + (s.state === "operational" ? "ok" : s.state === "degraded" ? "warn" : "bad")} aria-hidden="true" />
            {s.name}
            <span className="muted">{Math.round(s.ms ?? 0)} ms</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
