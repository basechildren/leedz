import type { StatusReport } from "../types";

const LABEL: Record<StatusReport["overall"], string> = {
  operational: "All systems normal",
  degraded: "Degraded performance",
  partial_outage: "Partial outage",
  major_outage: "Major outage",
};
const TONE: Record<StatusReport["overall"], string> = {
  operational: "ok",
  degraded: "warn",
  partial_outage: "warn",
  major_outage: "bad",
};

export function StatusPill({ report, onOpen }: { report: StatusReport | null; onOpen: () => void }) {
  const label = report ? LABEL[report.overall] : "Checking status";
  return (
    <button className="status-pill" onClick={onOpen} title="Open the status page">
      <span className={"dot " + (report ? TONE[report.overall] : "none")} aria-hidden="true" />
      {label}
    </button>
  );
}
