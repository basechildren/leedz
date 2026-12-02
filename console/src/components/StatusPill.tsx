import type { StatusReport } from "../types";

const SHORT: Record<StatusReport["overall"], string> = {
  operational: "All systems normal",
  degraded: "Degraded",
  partial_outage: "Partial outage",
  major_outage: "Major outage",
};
const DOT: Record<StatusReport["overall"], string> = {
  operational: "operational",
  degraded: "degraded",
  partial_outage: "degraded",
  major_outage: "down",
};

/** A quiet status pill for the top bar; the full status page is one click away. */
export function StatusPill({ report, onOpen }: { report: StatusReport | null; onOpen: () => void }) {
  const label = report ? SHORT[report.overall] : "Checking";
  return (
    <button className="status-pill" onClick={onOpen} aria-label={`Service status: ${label}. Open the status page`}>
      <span className={"dot dot-" + (report ? DOT[report.overall] : "none")} aria-hidden="true" />
      {label}
    </button>
  );
}
