import type { LoadRunInfo } from "./types";

/** "2 workers", "up to 2 workers" (an autoscaling tier) or "Workers unknown". */
export function workersText(info: Pick<LoadRunInfo, "workers" | "pinned">): string {
  if (!info.workers) return "Workers unknown";
  const n = `${info.workers} worker${info.workers === 1 ? "" : "s"}`;
  return info.pinned === false ? `up to ${n}` : n;
}

/** Short form for chart axes. */
export function workersShort(info: Pick<LoadRunInfo, "workers" | "pinned">): string {
  if (!info.workers) return "?";
  return `${info.pinned === false ? "≤" : ""}${info.workers} worker${info.workers === 1 ? "" : "s"}`;
}

/** "12:20 AM" today, "Dec 2, 12:20 AM" on other days. */
export function runTime(started: number): string {
  const at = new Date(started * 1000);
  const time = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (at.toDateString() === new Date().toDateString()) return time;
  return `${at.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`;
}

/** "N=100 · API · 12:20 AM": everything about a run except its workers. */
export function runDetails(info: LoadRunInfo): string {
  return `N=${info.size} · ${info.source === "gmail" ? "Gmail" : "API"} · ${runTime(info.started)}`;
}

/** "2 workers · N=100 · API · 12:20 AM". */
export function runTitle(info: LoadRunInfo): string {
  return `${workersText(info)} · ${runDetails(info)}`;
}
