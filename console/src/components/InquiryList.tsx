import { clock, sender, states } from "../format";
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
}: {
  rows: Inquiry[];
  loading: boolean;
  selected: string | undefined;
  properties: Record<string, string>;
  filter: string;
  onFilter: (value: string) => void;
  onSelect: (id: string) => void;
}) {
  const visible = rows.filter((r) => filter === "all" || r.state === filter);
  return (
    <section className="list" aria-label="Inquiries">
      <div className="list-head">
        <h2>Inquiries</h2>
        <label className="sr" htmlFor="filter">
          Filter by status
        </label>
        <select id="filter" value={filter} onChange={(e) => onFilter(e.target.value)}>
          <option value="all">All</option>
          {Object.entries(states).map(([k, v]) => (
            <option value={k} key={k}>
              {v}
            </option>
          ))}
        </select>
      </div>
      {loading && !rows.length ? (
        <div className="empty">
          <p>Loading inquiries…</p>
        </div>
      ) : !visible.length ? (
        <div className="empty">
          <h3>{rows.length ? "Nothing with this status" : "No inquiries yet"}</h3>
          <p>
            {rows.length
              ? "Choose another filter."
              : "Use “New inquiry” and pick a persona to see one flow through."}
          </p>
        </div>
      ) : (
        <ul>
          {visible.map((r) => (
            <li key={r.id}>
              <button
                className={"row" + (selected === r.id ? " selected" : "")}
                aria-current={selected === r.id}
                onClick={() => onSelect(r.id)}
              >
                <span className="row-top">
                  <strong>{sender(r.result?.fields.name, r.input.reply_to)}</strong>
                  <time>{clock(r.created)}</time>
                </span>
                <span className="row-bottom">
                  <span className="muted">{properties[r.input.property_id]}</span>
                  <StatusBadge state={r.state} />
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
