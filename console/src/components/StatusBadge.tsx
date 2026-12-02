import { states } from "../format";

const TONE: Record<string, string> = { ANSWERED: "ok", ESCALATED: "warn", FAILED: "bad" };

export function StatusBadge({ state }: { state: string }) {
  return <span className={"chip " + (TONE[state] ?? "neutral")}>{states[state] || state}</span>;
}
