import { useState } from "react";
import { sender, waiting, when } from "../format";
import type { Inquiry } from "../types";
import { StatusBadge } from "./StatusBadge";

// The states a manager sorts by. In-flight states (received, processing, calling) only show
// under All, since they settle within seconds.
const FILTERS = [
  ["all", "All"],
  ["ESCALATED", "Needs you"],
  ["ANSWERED", "Answered"],
  ["FAILED", "Failed"],
] as const;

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
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const matches = (r: Inquiry) =>
    !needle ||
    [r.result?.fields.name, r.input.reply_to, r.input.message, properties[r.input.property_id]]
      .join(" ")
      .toLowerCase()
      .includes(needle);
  const count = (state: string) => rows.filter((r) => state === "all" || r.state === state).length;
  const visible = rows.filter((r) => (filter === "all" || r.state === filter) && matches(r));
  return (
    <section className="pane list-pane" aria-label="Inquiries">
      <div className="list-head">
        <div className="list-title">
          <h1>Inbox</h1>
          {onSync && (
            <button className="button text" onClick={onSync} disabled={syncing} title="Read new Gmail messages now">
              {syncing ? "Syncing…" : "Sync"}
            </button>
          )}
        </div>
        <input
          type="search"
          className="search"
          placeholder="Search name, email or message"
          aria-label="Search inquiries"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="filters" role="tablist" aria-label="Filter by state">
          {FILTERS.map(([id, label]) => (
            <button
              key={id}
              role="tab"
              aria-selected={filter === id}
              className={filter === id ? "filter active" : "filter"}
              onClick={() => onFilter(id)}
            >
              {label}
              {id !== "all" && count(id) > 0 && <span className="filter-count">{count(id)}</span>}
            </button>
          ))}
        </div>
      </div>
      {loading && !rows.length ? (
        <p className="empty">Loading…</p>
      ) : !visible.length ? (
        <p className="empty">
          {needle ? "No inquiries match." : rows.length ? "Nothing here." : "No inquiries yet."}
        </p>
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
                  <time className="muted">{when(r.created)}</time>
                </span>
                <span className="row-line">
                  <span className="muted ellipsis">{properties[r.input.property_id]}</span>
                  <StatusBadge state={r.state} />
                </span>
                <Preview inquiry={r} />
              </button>
            </li>
          ))}
        </ul>
      )}
      <label className="toggle list-foot">
        <input type="checkbox" checked={hideLoad} onChange={(e) => onHideLoad(e.target.checked)} />
        Hide load-test inquiries
      </label>
    </section>
  );
}

/** One line under the row: the first question still waiting for the manager, else the start of
 * the message. */
function Preview({ inquiry }: { inquiry: Inquiry }) {
  const open = inquiry.state === "ESCALATED" ? waiting(inquiry) : [];
  if (open.length) {
    return (
      <span className="row-line row-open" title={open.map((o) => o.question).join("\n")}>
        <span className="ellipsis">{open[0].question}</span>
        {open.length > 1 && <span className="muted count">+{open.length - 1}</span>}
      </span>
    );
  }
  return (
    <span className="row-line row-snippet">
      <span className="ellipsis muted">{inquiry.input.message.replace(/\s+/g, " ")}</span>
    </span>
  );
}
