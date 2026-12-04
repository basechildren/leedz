import { useState } from "react";
import { request } from "../api";
import type { CostEstimate, Spend } from "../types";
import { usePoll } from "../usePoll";

/** Costs are fractions of a cent, so they show enough digits to tell runs apart. */
function usd(value: number) {
  if (value <= 0) return "$0";
  if (value < 0.00000001) return "< $0.00000001";
  // Two significant digits for small amounts: $0.000012, $0.0031; cents above that.
  const digits = value >= 0.01 ? 2 : Math.min(8, 1 - Math.floor(Math.log10(value)));
  return `$${value.toFixed(digits)}`;
}

/** Estimated Google Cloud cost: the run on screen, live, and every finished run so far. With
 * no run on screen, only the running total shows. */
export function CostPanel({ cost, running }: { cost: CostEstimate | null; running: boolean }) {
  const [spend, setSpend] = useState<Spend | null>(null);
  usePoll(
    async () => {
      setSpend(await request<Spend>("/api/load/spend").catch(() => null));
    },
    running ? 3000 : 10000,
  );

  const ids = [...new Set([...(cost?.services.map((s) => s.id) ?? []), ...Object.keys(spend?.services ?? {})])];
  if (!ids.length) return null;
  const name = (id: string) => cost?.services.find((s) => s.id === id)?.name ?? spend?.services[id]?.name ?? id;
  const allRuns = `All finished runs${spend?.runs ? ` (${spend.runs})` : ""}`;
  return (
    <section className="cost" aria-label="Estimated cost">
      <h2>
        Estimated cost <span className="muted">· Google Cloud list prices, us-central1</span>
        {running && <span className="muted"> · updating live</span>}
      </h2>
      {!cost && <p className="muted small">Start a run to see what it costs, live, next to the running total.</p>}
      <table className="stages cost-table tabular">
        <thead>
          <tr>
            <th>Service</th>
            {cost && <th>What this run used</th>}
            {cost && <th>This run (est.)</th>}
            <th>{allRuns} (est.)</th>
          </tr>
        </thead>
        <tbody>
          {ids.map((id) => {
            const now = cost?.services.find((s) => s.id === id);
            const unused = UNUSED[id];
            return (
              <tr key={id} className={unused ? "muted" : undefined}>
                <td>{name(id)}</td>
                {cost && <td className="muted">{unused ?? now?.usage ?? "Not used"}</td>}
                {cost && <td>{usd(now?.usd ?? 0)}</td>}
                <td>{usd(spend?.services[id]?.usd ?? 0)}</td>
              </tr>
            );
          })}
        </tbody>
        <tfoot>
          <tr>
            <th>Total</th>
            {cost && <th>{`${usd(cost.per_inquiry_usd)} per inquiry`}</th>}
            {cost && <th>{usd(cost.total_usd)}</th>}
            <th>{usd(spend?.total_usd ?? 0)}</th>
          </tr>
        </tfoot>
      </table>
      <p className="muted small">
        Estimates, not a bill. Each run's usage (requests, CPU seconds, reads and writes, messages) is
        multiplied by Google Cloud list prices for us-central1, checked December 4, 2026: Cloud Run
        $0.000024 per vCPU-second and $0.40 per million requests, Firestore $0.03 per 100,000 reads and
        $0.09 per 100,000 writes, Pub/Sub $40 per TiB with a 1 KB minimum per message. Free tiers are
        left out, so the real charge for these runs is $0. Usage includes the console polling the run
        while it runs. All finished runs adds every completed run, deleted ones included
        {spend?.inquiries ? ` (${spend.inquiries.toLocaleString()} inquiries)` : ""}; a run in progress is
        added when it finishes.
      </p>
    </section>
  );
}

/** Services a load run never charges for, and why (the server reports them at $0). */
const UNUSED: Record<string, string> = {
  gemini: "Not called: load runs use rule-based extraction (real inquiries and calls do use it)",
  gmail: "Not called: load-run emails are captured, not sent (and Gmail has no per-call fee)",
};
