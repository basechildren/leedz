import { states } from "../format";

export function StatusBadge({ state }: { state: string }) {
  return (
    <span className={"badge " + state.toLowerCase()}>
      {states[state] || state}
    </span>
  );
}
