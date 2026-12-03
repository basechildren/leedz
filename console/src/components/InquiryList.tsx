import { clock, sender, states, waiting } from "../format";
import type { Inquiry } from "../types";
import { StatusBadge } from "./StatusBadge";

export function InquiryList({
  rows,
  loading,
  selected,
  properties,
  filter,
  onFilter,
  onSelect,
  hideLoad,
  onHideLoad,
  onSync,
  syncing,
}: {
  rows: Inquiry[];
  loading: boolean;
  selected: string | undefined;
  properties: Record<string, string>;
  filter: string;
  onFilter: (value: string) => void;
  onSelect: (id: string) => void;
  hideLoad: boolean;
  onHideLoad: (value: boolean) => void;
  onSync?: () => void;
  syncing: boolean;
}) {
  const visible = rows.filter((r) => filter === "all" || r.state === filter);
  return (
    <section className="pane list-pane" aria-label="Inquiries">
      <div className="list-head">
        <span className="muted">
          {visible.length} {visible.length === 1 ? "inquiry" : "inquiries"}
        </span>
        <label className="toggle">
          <input type="checkbox" checked={hideLoad} onChange={(e) => onHideLoad(e.target.checked)} />
          Hide load test
        </label>
        {onSync && (
          <button className="button text" onClick={onSync} disabled={syncing} title="Read new Gmail messages now">
            {syncing ? "Syncing…" : "Sync inbox"}
          </button>
        )}
        <select aria-label="Filter by state" value={filter} onChange={(e) => onFilter(e.target.value)}>
          <option value="all">All</option>
          {Object.entries(states).map(([k, v]) => (
            <option value={k} key={k}>
              {v}
            </option>
          ))}
        </select>
      </div>
      {loading && !rows.length ? (
        <p className="empty">Loading…</p>
      ) : !visible.length ? (
        <p className="empty">{rows.length ? "No inquiries in this state." : "No inquiries yet."}</p>
      ) : (
        <ul className="rows">
          {visible.map((r) => (
            <li key={r.id}>
              <button
                className={selected === r.id ? "row selected" : "row"}
                aria-current={selected === r.id}
                onClick={() => onSelect(r.id)}
              >
                <span className="row-line">
                  <span className="row-title">{sender(r.result?.fields.name, r.input.reply_to)}</span>
                  <time className="muted">{clock(r.created)}</time>
                </span>
                <span className="row-line">
                  <span className="muted">{properties[r.input.property_id]}</span>
                  <StatusBadge state={r.state} />
                </span>
                <OpenPreview inquiry={r} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** The first question still waiting for the manager, on one line. */
function OpenPreview({ inquiry }: { inquiry: Inquiry }) {
  if (inquiry.state !== "ESCALATED") return null;
  const open = waiting(inquiry.result);
  if (!open.length) return null;
  return (
    <span className="row-line row-open" title={open.map((o) => o.question).join("\n")}>
      <span className="ellipsis">{open[0].question}</span>
      {open.length > 1 && <span className="muted count">+{open.length - 1}</span>}
    </span>
  );
}
