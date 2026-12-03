import { useState } from "react";
import type { Config, Inquiry, LoadMetrics, ServiceState, StatusReport } from "../types";

// The architecture as it runs: where each node sits (percent of the map) and which status
// check it reports. Icons are read from /icons/<icon>.svg; a missing file shows initials.
type NodeId =
  | "gmail"
  | "api"
  | "scheduler"
  | "pubsub"
  | "worker"
  | "voice"
  | "gemini"
  | "firestore"
  | "gcs"
  | "mail"
  | "twilio";
const NODES: Record<NodeId, { name: string; x: number; y: number; icon: string; service?: string[] }> = {
  gmail: { name: "Gmail intake", x: 8, y: 36, icon: "gmail", service: ["gmail", "fake-gmail"] },
  api: { name: "API", x: 28, y: 36, icon: "cloud-run", service: ["api"] },
  scheduler: { name: "Cloud Scheduler", x: 28, y: 84, icon: "cloud-scheduler", service: ["scheduler"] },
  pubsub: { name: "Pub/Sub", x: 48, y: 36, icon: "pubsub", service: ["pubsub"] },
  worker: { name: "Worker", x: 68, y: 36, icon: "cloud-run", service: ["worker"] },
  voice: { name: "Voice agent", x: 68, y: 88, icon: "cloud-run", service: ["voice"] },
  gemini: { name: "Gemini", x: 91, y: 8, icon: "vertex-ai", service: ["gemini"] },
  firestore: { name: "Firestore", x: 91, y: 28, icon: "firestore", service: ["firestore"] },
  gcs: { name: "Cloud Storage", x: 91, y: 48, icon: "cloud-storage", service: ["gcs"] },
  mail: { name: "Email delivery", x: 91, y: 68, icon: "gmail", service: ["mail", "mailpit"] },
  twilio: { name: "Twilio", x: 91, y: 88, icon: "twilio" },
};
const EDGES: [NodeId, NodeId][] = [
  ["gmail", "api"],
  ["api", "pubsub"],
  ["scheduler", "api"],
  ["pubsub", "worker"],
  ["worker", "gemini"],
  ["worker", "firestore"],
  ["worker", "gcs"],
  ["worker", "mail"],
  ["worker", "voice"],
  ["voice", "twilio"],
];
const HALF_W = 8; // half a node's width, in percent of the map

const initials = (name: string) =>
  name
    .split(/[\s/]+/)
    .map((w) => w[0])
    .join("")
    .slice(0, 2);

function Icon({ name, icon }: { name: string; icon: string }) {
  const [missing, setMissing] = useState(false);
  if (missing) return <span className="node-icon fallback">{initials(name)}</span>;
  return <img className="node-icon" src={`/icons/${icon}.svg`} alt="" onError={() => setMissing(true)} />;
}

/** Live counts per node, from the inquiries the console already polls and the running load
 * test (no extra requests). */
function activity(rows: Inquiry[], metrics: LoadMetrics | null, workers: number | null, config: Config | null) {
  const now = Date.now() / 1000;
  const minute = (t?: number | null) => !!t && now - t < 60;
  const open = rows.filter((r) => !r.completed && r.state !== "CALLING");
  const queued = open.filter((r) => r.dispatched && !r.claimed).length;
  const processing = open.filter((r) => r.claimed).length;
  const calling = rows.filter((r) => r.state === "CALLING").length;
  const load = metrics && metrics.in_flight > 0 ? metrics.in_flight : 0;
  const busy = processing + load;
  const intake = rows.filter((r) => r.intake && minute(r.intake.noticed)).length;
  const accepted = rows.filter((r) => minute(r.created)).length;
  const sent = rows.filter((r) => minute(r.completed)).length;
  const rate = metrics && load ? `${metrics.throughput_per_s.toFixed(1)}/s` : "";
  const nodes: Record<NodeId, [string, number]> = {
    gmail: [config?.gmail ? `${intake} received / min` : "Not connected", intake],
    api: [load ? `${metrics?.accepted ?? 0} this run` : `${accepted} accepted / min`, accepted + load],
    scheduler: ["Outbox sweep / min", 0],
    pubsub: [load ? `${queued + load} in flight` : `${queued} queued`, queued + load],
    worker: [`${busy} busy${workers ? ` · ${workers} up` : ""}`, busy],
    voice: [calling ? `${calling} on a call` : config?.voice === "off" ? "Off" : "Idle", calling],
    gemini: [busy ? "Extracting" : "Idle", busy],
    firestore: [`${rows.length} recent inquiries`, busy + accepted],
    gcs: [busy ? "Reading leases" : "Idle", busy],
    mail: load ? ["Capturing replies", load] : [`${sent} sent / min`, sent],
    twilio: [calling ? "Live call" : "Idle", calling],
  };
  const edges: Partial<Record<string, string>> = { "pubsub-worker": rate };
  return { nodes, edges };
}

const TONE: Record<ServiceState, string> = {
  operational: "ok",
  degraded: "warn",
  down: "bad",
  not_configured: "off",
  warming_up: "idle",
};

/** The pipeline as a live map: each service with its health and what it is doing now. */
export function SystemMap({
  report,
  rows,
  metrics,
  workers,
  config,
}: {
  report: StatusReport | null;
  rows: Inquiry[];
  metrics: LoadMetrics | null;
  workers: number | null;
  config: Config | null;
}) {
  const services = new Map((report?.groups ?? []).flatMap((g) => g.services).map((s) => [s.id, s]));
  const { nodes, edges } = activity(rows, metrics, workers, config);
  const state = (id: NodeId) => {
    const ids = NODES[id].service ?? [];
    const found = ids.map((s) => services.get(s)).find(Boolean);
    if (id === "twilio") return config?.voice === "twilio" ? "idle" : "off";
    // A service with no check here (the local SQLite profile runs the queue and worker in
    // process) still does its job, so it shows without a health colour.
    return found ? TONE[found.state] : "idle";
  };

  return (
    <section className="system-map" aria-label="System map">
      <svg className="map-edges" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {EDGES.map(([from, to]) => {
          const a = NODES[from];
          const b = NODES[to];
          const vertical = Math.abs(a.x - b.x) < 1;
          const [x1, y1, x2, y2] = vertical
            ? [a.x, a.y + (b.y < a.y ? -7 : 7), b.x, b.y + (b.y < a.y ? 7 : -7)]
            : [a.x + HALF_W, a.y, b.x - HALF_W, b.y];
          const mid = (x1 + x2) / 2;
          const d = vertical ? `M${x1},${y1} L${x2},${y2}` : `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`;
          // Work flows along an edge when both ends are doing it.
          const live = nodes[from][1] > 0 && nodes[to][1] > 0 && state(from) !== "off" && state(to) !== "off";
          return <path key={from + to} d={d} className={live ? "edge live" : "edge"} />;
        })}
      </svg>
      {EDGES.map(([from, to]) => {
        const label = edges[`${from}-${to}`];
        if (!label) return null;
        const x = (NODES[from].x + NODES[to].x) / 2;
        return (
          <span key={from + to} className="edge-label" style={{ left: `${x}%`, top: `${NODES[from].y - 7}%` }}>
            {label}
          </span>
        );
      })}
      {(Object.keys(NODES) as NodeId[]).map((id) => {
        const node = NODES[id];
        const [detail, count] = nodes[id];
        const tone = state(id);
        return (
          <div
            key={id}
            className={`map-node ${tone}${count > 0 && tone !== "off" ? " busy" : ""}`}
            style={{ left: `${node.x}%`, top: `${node.y}%` }}
            title={tone === "off" ? "Not used by this deployment" : undefined}
          >
            <Icon name={node.name} icon={node.icon} />
            <span className="node-text">
              <span className="node-name">{node.name}</span>
              <span className="node-detail">{tone === "off" ? "Not enabled" : detail}</span>
            </span>
            <span className={`dot ${tone}`} aria-hidden="true" />
          </div>
        );
      })}
    </section>
  );
}
