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
  const allRuns = `All runs${spend?.runs ? ` (${spend.runs})` : ""}`;
  return (
    <section className="cost" aria-label="Estimated cost">
      <h2>
        Estimated cost{running && <span className="muted"> · updating live</span>}
      </h2>
      {!cost && <p className="muted small">Start a run to see what it costs, live, next to the running total.</p>}
      <table className="stages cost-table tabular">
        <thead>
          <tr>
            <th>Service</th>
            {cost && <th>This run's usage</th>}
            {cost && <th>This run</th>}
            <th>{allRuns}</th>
          </tr>
        </thead>
        <tbody>
          {ids.map((id) => {
            const now = cost?.services.find((s) => s.id === id);
            return (
              <tr key={id}>
                <td>{name(id)}</td>
                {cost && <td className="muted">{now?.usage ?? ""}</td>}
                {cost && <td>{now ? usd(now.usd) : "$0"}</td>}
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
        An estimate from Google Cloud list prices (us-central1) and what each run used, before free
        tiers, so the real bill is lower and often zero. It includes the console reading the run while it
        runs. Load runs skip Gemini and only capture their emails, and the Gmail API has no per-call
        charge. All runs counts every finished run, deleted ones included
        {spend?.inquiries ? ` (${spend.inquiries.toLocaleString()} inquiries)` : ""}.
      </p>
    </section>
  );
}
