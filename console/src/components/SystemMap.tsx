import { useEffect, useState } from "react";
import { clockSeconds } from "../format";
import { duration, reachedCount, stepSeconds, traceStages, type Stage } from "../trace";
import type { Config, Inquiry, LoadMetrics, ServiceState, StatusReport } from "../types";

// The architecture from the project proposal (Figure 1), plus Talk to an agent, which was
// future work there. Positions are percent of a 1080 x 580 map; icons are in /icons/.
const W = 1080;
const H = 580;

type NodeId =
  | "clients"
  | "inbox"
  | "api"
  | "firestore"
  | "tasks"
  | "gemini"
  | "worker"
  | "events"
  | "dead"
  | "voice"
  | "scheduler"
  | "redis"
  | "gcs"
  | "gmail";

type Node = {
  name: string;
  sub: string;
  x: number;
  y: number;
  icon?: string;
  service?: string[]; // status check ids; the first one reported decides the health dot
  tone?: "danger";
};

const NODES: Record<NodeId, Node> = {
  clients: { name: "Test clients", sub: "Console · Locust", x: 9, y: 40 },
  inbox: {
    name: "Test Gmail inbox",
    sub: "Prospect email",
    x: 9,
    y: 64,
    icon: "gmail.png",
    service: ["fake-gmail", "gmail"],
  },
  api: { name: "API service", sub: "Cloud Run · FastAPI", x: 29, y: 40, icon: "cloud-run.svg", service: ["api"] },
  firestore: {
    name: "Firestore",
    sub: "Inquiries · outbox · claims",
    x: 50,
    y: 13,
    icon: "firestore.svg",
    service: ["firestore"],
  },
  gemini: { name: "Gemini API", sub: "Vertex AI", x: 71, y: 13, icon: "gemini.svg", service: ["gemini"] },
  tasks: { name: "Pub/Sub", sub: "lead-tasks · auth push", x: 50, y: 40, icon: "pubsub.svg", service: ["pubsub"] },
  worker: {
    name: "Inquiry worker",
    sub: "Cloud Run · Python",
    x: 71,
    y: 40,
    icon: "cloud-run.svg",
    service: ["worker"],
  },
  events: { name: "Pub/Sub", sub: "gmail-events", x: 29, y: 64, icon: "pubsub.svg", service: ["gmail"] },
  dead: {
    name: "Dead-letter topic",
    sub: "Inspection subscription",
    x: 50,
    y: 64,
    icon: "pubsub.svg",
    service: ["pubsub"],
    tone: "danger",
  },
  voice: { name: "Talk to an agent", sub: "API · Gemini Live", x: 71, y: 64, icon: "gemini.svg", service: ["voice"] },
  scheduler: {
    name: "Cloud Scheduler",
    sub: "Watch + recovery",
    x: 29,
    y: 88,
    icon: "cloud-scheduler.svg",
    service: ["scheduler"],
  },
  redis: { name: "Redis", sub: "Retrieval cache", x: 50, y: 88, icon: "redis.svg", service: ["redis"] },
  gcs: { name: "Cloud Storage", sub: "PDFs · chunks · BM25S", x: 71, y: 88, icon: "cloud-storage.svg", service: ["gcs"] },
  gmail: {
    name: "Gmail API",
    sub: "Summary · prospect reply",
    x: 91,
    y: 40,
    icon: "gmail.png",
    service: ["mail", "mailpit"],
  },
};

type Edge = {
  from: NodeId;
  to: NodeId;
  points: [number, number][]; // percent, drawn as right-angled lines
  label?: [string, number, number];
  style?: "dashed" | "danger";
  both?: boolean; // arrowheads at both ends
};
const EDGES: Edge[] = [
  { from: "clients", to: "api", points: [[17, 40], [21, 40]], both: true },
  {
    from: "api",
    to: "inbox",
    points: [[24, 46.5], [24, 52], [9, 52], [9, 57.5]],
    label: ["Fetch history / mail", 15, 49.5],
  },
  { from: "inbox", to: "events", points: [[17, 64], [21, 64]] },
  { from: "events", to: "api", points: [[29, 57.5], [29, 46.5]], label: ["Push event", 33.5, 52] },
  { from: "api", to: "tasks", points: [[37, 40], [42, 40]] },
  {
    from: "api",
    to: "firestore",
    points: [[29, 33.5], [29, 13], [42, 13]],
    label: ["Accept / read", 35, 10.5],
    both: true,
  },
  { from: "tasks", to: "worker", points: [[58, 40], [63, 40]] },
  { from: "worker", to: "firestore", points: [[63, 36.5], [61, 36.5], [61, 13], [58, 13]], both: true },
  { from: "worker", to: "gemini", points: [[71, 33.5], [71, 19.5]], label: ["Extract / answer", 71, 26.5], both: true },
  { from: "tasks", to: "dead", points: [[50, 46.5], [50, 57.5]], label: ["Delivery failures", 50, 52], style: "danger" },
  { from: "worker", to: "gmail", points: [[79, 40], [83, 40]] },
  {
    from: "scheduler",
    to: "api",
    points: [[37, 88], [39.5, 88], [39.5, 44], [37, 44]],
    label: ["Scheduled maintenance", 39.5, 76],
    style: "dashed",
  },
  {
    from: "worker",
    to: "redis",
    points: [[66, 46.5], [66, 51], [61, 51], [61, 88], [58, 88]],
    label: ["Private network", 61, 78],
  },
  {
    from: "worker",
    to: "gcs",
    points: [[79, 44], [81, 44], [81, 88], [79, 88]],
    label: ["Read index", 81, 76],
    both: true,
  },
  { from: "worker", to: "voice", points: [[71, 46.5], [71, 57.5]], label: ["Waits for answer", 71, 52] },
];

const TONE: Record<ServiceState, string> = {
  operational: "ok",
  degraded: "warn",
  down: "bad",
  not_configured: "off",
  warming_up: "idle",
};

function Icon({ icon }: { icon?: string }) {
  const [missing, setMissing] = useState(false);
  if (!icon || missing) {
    return (
      <svg className="node-icon" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="3" y="4" width="18" height="16" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" />
        <path d="M3 8h18" stroke="currentColor" strokeWidth="1.5" />
      </svg>
    );
  }
  return <img className="node-icon" src={`/icons/${icon}`} alt="" onError={() => setMissing(true)} />;
}

/** Live counts per node, from the inquiries the console already polls and the running load
 * test, so the map adds no requests. [text, how busy] */
/** Worker instances: an exact count when pinned (a sweep step), else the autoscaling ceiling. */
const instances = ({ count, pinned }: WorkerTierNow) =>
  !count ? "" : ` · ${pinned ? "" : "up to "}${count} instance${count === 1 ? "" : "s"}`;

export type WorkerTierNow = { count: number | null; pinned: boolean };

function activity(rows: Inquiry[], metrics: LoadMetrics | null, workers: WorkerTierNow, config: Config | null) {
  const rate = metrics && metrics.in_flight > 0 ? ` · ${metrics.throughput_per_s.toFixed(0)}/s` : "";
  const now = Date.now() / 1000;
  const minute = (t?: number | null) => !!t && now - t < 60;
  const open = rows.filter((r) => !r.completed && r.state !== "CALLING");
  const queued = open.filter((r) => r.dispatched && !r.claimed).length;
  const processing = open.filter((r) => r.claimed).length;
  const calling = rows.filter((r) => r.state === "CALLING").length;
  const load = metrics && metrics.in_flight > 0 ? metrics.in_flight : 0;
  const busy = processing + load;
  const pushed = rows.filter((r) => r.intake?.via === "push" && minute(r.intake.noticed)).length;
  const intake = rows.filter((r) => r.intake && minute(r.intake.noticed)).length;
  const accepted = rows.filter((r) => minute(r.created)).length;
  const sent = rows.filter((r) => minute(r.completed)).length;
  const failed = rows.filter((r) => r.state === "FAILED").length;
  const result: Record<NodeId, [string, number]> = {
    clients: [load ? `Load test: ${metrics?.accepted ?? 0} sent` : `${accepted} / min`, load + accepted],
    inbox: [config?.gmail ? `${intake} / min` : "Not connected", intake],
    api: [load ? `${metrics?.accepted ?? 0} accepted` : `${accepted} accepted / min`, accepted + load],
    firestore: [`${rows.length} recent inquiries`, busy + accepted],
    gemini: [busy ? "Extracting" : "Idle", busy],
    tasks: [load ? `${queued + load} in flight${rate}` : `${queued} queued`, queued + load],
    worker: [`${busy} in flight${instances(workers)}`, busy],
    events: [`${pushed} pushed / min`, pushed],
    dead: [failed ? `${failed} failed` : "Empty", failed],
    voice: [calling ? `${calling} talking or waiting` : "Idle", calling],
    scheduler: ["Sweep every 5 min", 0],
    redis: [busy ? "Caching lookups" : "Idle", busy],
    gcs: [busy ? "Reading leases" : "Idle", busy],
    gmail: [load ? "Capturing replies" : `${sent} sent / min`, load || sent],
  };
  return result;
}

// A stage stays on screen at least this long, so a pipeline that finishes in half a second
// can still be followed by eye. Stages are never shown before the inquiry reaches them.
const STEP_MS = 900;

/** Plays an inquiry's stages one by one as it reaches them. Returns the stage on screen. */
function usePlayback(id: string | undefined, reached: number) {
  const [play, setPlay] = useState({ id, shown: 0 });
  const shown = play.id === id ? play.shown : 0;
  useEffect(() => {
    if (!id) return;
    const timer = setInterval(() => {
      setPlay((p) => {
        const at = p.id === id ? p.shown : 0;
        return { id, shown: at < reached - 1 ? at + 1 : at };
      });
    }, STEP_MS);
    return () => clearInterval(timer);
  }, [id, reached]);
  return Math.min(shown, Math.max(0, reached - 1));
}

const touches = (stage: Stage, from: string, to: string) =>
  stage.edges.some(([a, b]) => (a === from && b === to) || (a === to && b === from));

/** Who the trace follows: the prospect's name when the email gave one, else the property.
 * Load-test inquiries come from made-up mailboxes, so their sender is never a name. */
function traceTitle(inquiry: Inquiry, config: Config | null) {
  const property = config?.properties[inquiry.input.property_id] ?? inquiry.input.property_id;
  const name = inquiry.input.load_run ? null : (inquiry.result?.fields.name ?? inquiry.input.name);
  const kind = inquiry.input.load_run ? "a load-test inquiry" : "an inquiry";
  return name ? `Tracing ${name}'s inquiry for ${property}` : `Tracing ${kind} for ${property}`;
}

/** The traced inquiry's stages as a strip above the map. Each finished stage shows how long
 * it took and, under that, the running time since the trace started. */
function TraceStrip({
  inquiry,
  stages,
  shown,
  config,
  onStop,
}: {
  inquiry: Inquiry;
  stages: Stage[];
  shown: number;
  config: Config | null;
  onStop?: () => void;
}) {
  const start = stages[0]?.at ?? inquiry.created;
  const steps = stepSeconds(inquiry, stages);
  const last = stages.length - 1;
  const done = shown === last && stages[shown].reached;
  const total = done && stages[last].at ? stages[last].at - (inquiry.intake?.received ?? start) : null;
  const call = inquiry.call;
  const onCall = call?.started && call.ended ? call.ended - call.started : 0;
  return (
    <section className="trace" aria-label="Inquiry trace">
      <div className="trace-head">
        <p>
          <strong>{traceTitle(inquiry, config)}</strong>
          <span className="muted"> · {done ? stages[shown].label : `${stages[shown].label}…`}</span>
          {total != null && (
            <span className="trace-total tabular">
              Done in {duration(total)}
              {onCall > 0 && <span className="muted"> ({duration(onCall)} of it with the agent)</span>}
            </span>
          )}
        </p>
        {onStop && (
          <button className="button" onClick={onStop}>
            Stop tracing
          </button>
        )}
      </div>
      <ol className="trace-steps">
        {stages.map((stage, i) => {
          const state = i < shown || (i === shown && done) ? "done" : i === shown ? "now" : "next";
          const took = steps[i];
          const final = i === last && !stage.bad;
          return (
            <li key={stage.label} className={`${state}${stage.bad && state !== "next" ? " bad" : ""}`}>
              <span className="trace-dot" aria-hidden="true" />
              <span className="trace-label">{stage.label}</span>
              {state !== "next" && (
                <span className="tabular small trace-time">
                  {i === 0 && stage.at ? (
                    <span className="muted">
                      {took != null ? `${duration(took)} · ` : ""}at {clockSeconds(stage.at)}
                    </span>
                  ) : final ? (
                    total != null && <strong>Total {duration(total)}</strong>
                  ) : (
                    <>
                      {took != null && <strong>{duration(took)}</strong>}
                      {stage.at && <span className="muted"> · +{duration(stage.at - start)}</span>}
                    </>
                  )}
                </span>
              )}
              {stage.detail && state !== "next" && <span className="trace-detail small">{stage.detail}</span>}
            </li>
          );
        })}
      </ol>
      <p className="muted small trace-help">
        Bold is how long each step took; +time is the running total since the first step. Times
        come from timestamps the inquiry stores, not from the animation.
      </p>
    </section>
  );
}

const px = ([x, y]: [number, number]) => `${(x / 100) * W},${(y / 100) * H}`;

/** The proposal's architecture as a live map: each service with its health and what it is
 * doing now. Lines animate while work moves along them. */
export function SystemMap({
  report,
  rows,
  metrics,
  workers,
  config,
  trace,
  onStopTrace,
}: {
  report: StatusReport | null;
  rows: Inquiry[];
  metrics: LoadMetrics | null;
  workers: WorkerTierNow;
  config: Config | null;
  trace?: Inquiry; // one inquiry to follow through the map, stage by stage
  onStopTrace?: () => void;
}) {
  const stages = trace ? traceStages(trace) : [];
  const shown = usePlayback(trace?.id, reachedCount(stages));
  const current = trace ? stages[shown] : undefined;
  const visited = new Set(stages.slice(0, shown).flatMap((s) => s.nodes));
  const services = new Map((report?.groups ?? []).flatMap((g) => g.services).map((s) => [s.id, s]));
  const live = activity(rows, metrics, workers, config);
  const state = (id: NodeId) => {
    if (id === "clients") return "ok";
    if (id === "voice" && config?.voice !== "browser") return "off";
    const found = (NODES[id].service ?? []).map((s) => services.get(s)).find(Boolean);
    // No check here (the local SQLite profile runs the queue and worker in process): the
    // service still does its job, so it shows without a health colour.
    return found ? TONE[found.state] : "idle";
  };

  return (
    <>
    {trace && <TraceStrip inquiry={trace} stages={stages} shown={shown} config={config} onStop={onStopTrace} />}
    <div className="map-scroll">
      <section className={trace ? "system-map tracing" : "system-map"} aria-label="System architecture, live">
        <div className="map-cloud" style={{ left: "19.5%", top: "2%", width: "64%", height: "96%" }}>
          <span>
            Google Cloud project <span className="muted">· us-central1</span>
          </span>
        </div>
        <span className="map-column" style={{ left: "9%", top: "29%" }}>
          Inputs
        </span>
        <span className="map-column" style={{ left: "91%", top: "29%" }}>
          Outputs
        </span>

        <svg className="map-edges" viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
          <defs>
            {["idle", "live", "danger"].map((kind) => (
              <marker
                key={kind}
                id={`arrow-${kind}`}
                viewBox="0 0 10 10"
                refX="9"
                refY="5"
                markerWidth="7"
                markerHeight="7"
                orient="auto-start-reverse"
              >
                <path d="M0,1 L9,5 L0,9 z" className={`arrow ${kind}`} />
              </marker>
            ))}
          </defs>
          {EDGES.map((e) => {
            // While tracing, only the traced inquiry's path lights up: done stages solid, the
            // current one moving. Otherwise a line moves when both ends are busy.
            const now = current ? touches(current, e.from, e.to) : false;
            const past = current ? stages.slice(0, shown).some((s) => touches(s, e.from, e.to)) : false;
            const flowing = current
              ? now && !(shown === stages.length - 1 && current.reached && !current.bad)
              : live[e.from][1] > 0 && live[e.to][1] > 0 && state(e.from) !== "off" && state(e.to) !== "off";
            const kind =
              e.style === "danger" || (now && current?.bad) ? "danger" : flowing || now || past ? "live" : "idle";
            const traced = current ? (now || past ? " traced" : " faded") : "";
            return (
              <polyline
                key={e.from + e.to}
                points={e.points.map(px).join(" ")}
                className={`edge ${kind}${e.style === "dashed" ? " dashed" : ""}${flowing ? " flowing" : ""}${traced}`}
                markerEnd={`url(#arrow-${kind})`}
                markerStart={e.both ? `url(#arrow-${kind})` : undefined}
              />
            );
          })}
        </svg>

        {EDGES.filter((e) => e.label).map((e) => {
          const [text, x, y] = e.label!;
          return (
            <span key={text} className="edge-label" style={{ left: `${x}%`, top: `${y}%` }}>
              {text}
            </span>
          );
        })}

        {(Object.keys(NODES) as NodeId[]).map((id) => {
          const node = NODES[id];
          const [detail, count] = live[id];
          const tone = state(id);
          const here = !!current?.nodes.includes(id);
          const classes = current
            ? [
                "map-node",
                tone,
                node.tone ?? "",
                here ? (current.bad ? "busy failed" : "busy") : visited.has(id) ? "visited" : "faded",
              ]
            : ["map-node", tone, node.tone ?? "", count > 0 && tone !== "off" ? "busy" : ""];
          return (
            <div
              key={id}
              className={classes.filter(Boolean).join(" ")}
              style={{ left: `${node.x}%`, top: `${node.y}%` }}
              title={tone === "off" ? "Switched off in this deployment; nothing is broken" : undefined}
            >
              <span className="node-title">
                <Icon icon={node.icon} />
                <span className="node-name">{node.name}</span>
              </span>
              <span className="node-sub">{node.sub}</span>
              <span className="node-live">
                <span className={`dot ${tone}`} aria-hidden="true" />
                {tone === "off" ? "Off in this demo" : detail}
              </span>
            </div>
          );
        })}
      </section>
    </div>
    </>
  );
}
