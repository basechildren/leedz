import { useState } from "react";
import { request } from "../api";
import { runTitle } from "../runLabel";
import type { Config, Inquiry, LoadMetrics, LoadRunInfo, StatusReport, WorkerTier } from "../types";
import { usePoll } from "../usePoll";
import { CompareRuns } from "./CompareRuns";
import { CostPanel } from "./CostPanel";
import { SystemMap } from "./SystemMap";

const SIZES = [10, 50, 100, 200];
const BATCH = 8; // requests in flight at once from this browser
const STAGES: Record<string, string> = {
  intake: "Gmail noticed the email (push or poll)",
  publish: "API saved it and published to Pub/Sub",
  queue: "Waiting in Pub/Sub for a worker",
  processing: "Worker searched the lease and wrote answers",
  delivery: "Emails captured and inquiry closed",
};

type Run = {
  id: string;
  size: number;
  source: "api" | "gmail";
  submitted: number;
  error: string;
  info?: LoadRunInfo;
};
const SWEEP = [1, 2, 4, 8];
// Checked inside the API itself, so there is no network round trip to time.
const IN_PROCESS = new Set(["api", "voice"]);
const json = (body: unknown) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const plural = (n: number) => `${n} worker${n === 1 ? "" : "s"}`;

const newRunId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(4)), (b) => b.toString(16).padStart(2, "0")).join("");

/** Milliseconds below one second, seconds above, so long stages stay readable. */
const ms = (value: number | undefined) =>
  value === undefined ? "—" : value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(value < 10000 ? 2 : 1)} s`;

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

export function LoadTestPage({
  config,
  report,
  rows,
  trace,
  onStopTrace,
}: {
  config: Config | null;
  report: StatusReport | null;
  rows: Inquiry[];
  trace?: Inquiry;
  onStopTrace?: () => void;
}) {
  const properties = config?.properties ?? {};
  const questions = config?.load?.questions ?? [];
  const max = config?.load?.max ?? 200;
  const [size, setSize] = useState(10);
  const [source, setSource] = useState<"api" | "gmail">("api");
  const [chosen, setChosen] = useState<string[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [metrics, setMetrics] = useState<LoadMetrics | null>(null);
  const [view, setView] = useState<"run" | "compare">("run");
  const [tier, setTier] = useState<WorkerTier | null>(null);
  const [workers, setWorkers] = useState<number | "current">("current");
  const [phase, setPhase] = useState(""); // what a pinned run or sweep is doing right now
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  const props = chosen.length ? chosen : Object.keys(properties);
  const runDone = !!run && (!!run.error || (!!metrics && metrics.completed + metrics.failed >= run.size));
  const running = busy || (!!run && !runDone);
  const canPin = !!tier?.backend;

  usePoll(
    async () => {
      setTier(await request<WorkerTier>("/api/load/workers").catch(() => null));
    },
    view === "run" && !busy ? 30000 : null,
  );

  usePoll(
    async () => {
      if (!run) return;
      try {
        setMetrics(await request<LoadMetrics>(`/api/load/${run.id}`));
      } catch {
        /* keep the last numbers */
      }
    },
    run && !busy && !runDone ? 1500 : null,
  );

  /** Record a run and send its inquiries; returns once they are all submitted. */
  async function launch(group?: string): Promise<Run> {
    const id = newRunId();
    let current: Run = { id, size, source, submitted: 0, error: "" };
    setRun(current);
    setMetrics(null);
    // Recorded first, so Compare runs lists it; the API adds the worker setup it runs against.
    current = { ...current, info: await request<LoadRunInfo>(`/api/load/${id}`, json({ size, source, group })) };
    setRun(current);
    if (source === "gmail") {
      await request(`/api/load/${id}/gmail`, json({ count: size, properties: props }));
      current = { ...current, submitted: size };
      setRun(current);
      return current;
    }
    let sent = 0;
    const one = (n: number) =>
      request(`/api/inquiries`, {
        ...json({
          property_id: props[n % props.length],
          message: questions[n % questions.length],
          reply_to: `load-${id}-${n}@example.test`,
          load_run: id,
        }),
        headers: { "Content-Type": "application/json", "Idempotency-Key": `load-${id}-${n}` },
      }).then(() => {
        sent += 1;
        setRun((r) => (r && r.id === id ? { ...r, submitted: sent } : r));
      });
    for (let n = 0; n < size; n += BATCH) {
      await Promise.all(Array.from({ length: Math.min(BATCH, size - n) }, (_, i) => one(n + i)));
    }
    return current;
  }

  /** Wait until every inquiry of a run has finished (or 10 minutes pass). */
  async function finished(r: Run) {
    const deadline = Date.now() + 10 * 60_000;
    while (Date.now() < deadline) {
      const m = await request<LoadMetrics>(`/api/load/${r.id}`).catch(() => null);
      if (m) setMetrics(m);
      if (m && m.completed + m.failed >= r.size) return;
      await new Promise((ok) => setTimeout(ok, 1500));
    }
  }

  async function pin(n: number) {
    setPhase(
      tier?.backend === "cloud run"
        ? `Setting leadpulse-worker to ${plural(n)} (min = max = ${n}); Cloud Run rolls out a revision, about a minute…`
        : `Starting ${plural(n)}…`,
    );
    await request(`/api/load/workers`, json({ workers: n }));
  }

  async function restore() {
    setPhase("Putting the worker tier back…");
    try {
      await request(`/api/load/workers/restore`, { method: "POST" });
    } catch (e) {
      setProblem(`Could not restore the worker tier (${String(e)}). The scheduler's sweep restores it within 15 minutes.`);
    }
  }

  // Launch a single run or a 1/2/4/8 worker sweep, pinning and restoring the worker tier around it.
  async function go(counts: number[] | null) {
    setBusy(true);
    setProblem("");
    const group = counts && counts.length > 1 ? `sw${Math.floor(Date.now() / 1000)}` : undefined;
    let pinned = false;
    let failed = false;
    try {
      if (!counts) {
        const r = await launch();
        setPhase("");
        return void (await finished(r));
      }
      for (const [i, n] of counts.entries()) {
        await pin(n);
        pinned = true;
        setPhase(group ? `Sweep run ${i + 1} of ${counts.length}: ${plural(n)}` : `Running on ${plural(n)}`);
        await finished(await launch(group));
      }
    } catch (e) {
      failed = true;
      setProblem(String(e).replace(/^Error: /, ""));
      setRun((r) => (r ? { ...r, error: "stopped" } : r));
    } finally {
      if (pinned) await restore();
      setTier(await request<WorkerTier>("/api/load/workers").catch(() => null));
      setPhase(group && !failed ? "Sweep finished. Open Compare runs to see it side by side." : "");
      setBusy(false);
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
      <SystemMap
        report={report}
        rows={rows}
        metrics={running ? metrics : null}
        workers={
          // During a run, the tier it was recorded against (a sweep pins 1, 2, 4, then 8
          // instances); otherwise the tier as deployed now.
          running && run?.info
            ? { count: run.info.workers, pinned: run.info.pinned !== false }
            : { count: tier?.current.workers ?? null, pinned: !!tier?.current.pinned }
        }
        config={config}
        trace={trace}
        onStopTrace={onStopTrace}
      />
      <div className="segmented" role="tablist" aria-label="Load test view">
        <button role="tab" aria-selected={view === "run"} className={view === "run" ? "active" : ""}
          onClick={() => setView("run")}>New run</button>
        <button role="tab" aria-selected={view === "compare"} className={view === "compare" ? "active" : ""}
          onClick={() => setView("compare")}>Compare runs</button>
      </div>
      {view === "compare" ? <CompareRuns onNewRun={() => setView("run")} /> : <>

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
        <fieldset className="choice" disabled={running}>
          <legend>Workers (autoscaled, or pin an exact count)</legend>
          <label>
            <input type="radio" checked={workers === "current"} onChange={() => setWorkers("current")} /> Autoscale
            {tier?.current.workers ? (
              <span className="muted">
                {" "}({tier.current.pinned === false ? "up to " : ""}{tier.current.workers})
              </span>
            ) : null}
          </label>
          {(tier?.choices ?? SWEEP).map((n) => (
            <label key={n} title={canPin ? "" : "This deployment cannot change its worker count"}>
              <input type="radio" checked={workers === n} disabled={!canPin} onChange={() => setWorkers(n)} /> {n}
            </label>
          ))}
        </fieldset>
        <div className="load-actions">
          <button className="button primary" onClick={() => void go(workers === "current" ? null : [workers])}
            disabled={running || !config}>
            {running ? "Running…" : "Start run"}
          </button>
          <button className="button" onClick={() => void go(SWEEP)} disabled={running || !config || !canPin}
            title={canPin ? "One run on each of 1, 2, 4 and 8 workers, then the tier is put back" : "This deployment cannot change its worker count"}>
            Sweep 1, 2, 4 and 8 workers
          </button>
        </div>
      </section>
      {(phase || problem || (tier && !canPin)) && (
        <p className={"load-phase" + (problem ? " state bad" : " muted")} role="status">
          {problem ||
            phase ||
            "Worker counts are fixed here (no scaler or Cloud Run backend); runs record the tier as deployed."}
        </p>
      )}

      {run && (
        <>
          <p className="muted run-line tabular">
            {run.info ? runTitle(run.info) : `N=${run.size} · ${run.source === "gmail" ? "Gmail" : "API"}`} ·{" "}
            {run.source === "api" ? `${run.submitted}/${run.size} submitted` : run.submitted ? "imported" : "importing…"}
            {" · "}<span className="mono" title="Run id">{run.id}</span>
            {run.error && <span className="state bad"> · {run.error}</span>}
          </p>
          <dl className="stats tabular">
            <div><dt>Completed</dt><dd>{metrics?.completed ?? 0}<span className="muted">/{run.size}</span></dd></div>
            <div><dt>In flight</dt><dd>{metrics?.in_flight ?? 0}</dd></div>
            <div><dt>Failed</dt><dd className={metrics?.failed ? "state bad" : ""}>{metrics?.failed ?? 0}</dd></div>
            <div><dt>Throughput</dt><dd>{metrics?.throughput_per_s ?? 0}<span className="muted"> per s</span></dd></div>
            <div><dt>Median (p50)</dt><dd>{ms(e2e?.p50)}</dd></div>
            <div><dt>p95</dt><dd>{ms(e2e?.p95)}</dd></div>
            <div><dt>p99</dt><dd>{ms(e2e?.p99)}</dd></div>
          </dl>
          <p className="muted small">
            Latency is end to end for each inquiry: from the API accepting it to its emails being recorded.
            p95 means 95% of inquiries finished at least this fast.
            {metrics?.elapsed_s ? ` The run took ${metrics.elapsed_s.toFixed(1)} s in total.` : ""}
          </p>

          <h2>End-to-end latency as inquiries complete</h2>
          <Chart points={metrics?.series ?? []} />

          <h2>Where the time goes</h2>
          <p className="muted small">Each stage on its own, for the inquiries that finished. Together they make up the end-to-end time.</p>
          <table className="stages tabular">
            <thead>
              <tr><th>Stage</th><th>Inquiries</th><th>Median</th><th>p95</th></tr>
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

      <CostPanel cost={metrics?.cost ?? null} running={running} />

      </>}

      <h2>Services right now</h2>
      <p className="muted small">Response time of each service's latest health check. The API and Talk to an agent run inside the API, so they have no round trip.</p>
      <ul className="service-ms tabular">
        {services.map((s) => (
          <li key={s.id}>
            <span className={"dot " + (s.state === "operational" ? "ok" : s.state === "degraded" ? "warn" : s.state === "warming_up" ? "" : "bad")} aria-hidden="true" />
            {s.name}
            <span className="muted">
              {IN_PROCESS.has(s.id) ? "checked in process" : `${Math.round(s.ms ?? 0)} ms`}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
