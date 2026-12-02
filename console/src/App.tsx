import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { request } from "./api";
import { HandbookList } from "./components/HandbookList";
import { InquiryDetail } from "./components/InquiryDetail";
import { SamplePicker } from "./components/SamplePicker";
import { SystemPanel } from "./components/SystemPanel";
import { StatusBadge } from "./components/StatusBadge";
import { clock, states } from "./format";
import type { Config, Inquiry, Input } from "./types";

function App() {
  const [config, setConfig] = useState<Config | null>(null);
  const [rows, setRows] = useState<Inquiry[]>([]);
  const [selected, setSelected] = useState("");
  const [view, setView] = useState<"queue" | "handbooks" | "system">("queue");
  const [filter, setFilter] = useState("all");
  const [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [property, setProperty] = useState("aspen-court"),
    [message, setMessage] = useState("");
  const [reply, setReply] = useState("prospect@example.test"),
    [saving, setSaving] = useState(false);
  const key = useRef(""),
    modal = useRef<HTMLDialogElement>(null);
  const refresh = useCallback(async () => {
    const [c, items] = await Promise.all([
      request<Config>("/api/config"),
      request<Inquiry[]>("/api/inquiries"),
    ]);
    setConfig(c);
    setRows(items);
    setError("");
  }, []);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        if (alive) await refresh();
      } catch (e) {
        if (alive) setError(String(e));
      } finally {
        if (alive) timer = setTimeout(poll, 2200);
      }
    };
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [refresh]);
  const visible = rows.filter((r) => filter === "all" || r.state === filter);
  const current = visible.find((r) => r.id === selected) || visible[0];
  const props = config?.properties || {};
  function open() {
    setMessage("");
    setProperty("aspen-court");
    setReply("prospect@example.test");
    key.current = crypto.randomUUID();
    setNotice("");
    modal.current?.showModal();
  }
  async function submit(input: Input, replay = false) {
    setSaving(true);
    setError("");
    try {
      const row = await request<Inquiry>("/api/inquiries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input),
      });
      modal.current?.close();
      setSelected(row.id);
      setView("queue");
      setFilter("all");
      setNotice(
        replay
          ? "Replay accepted · same inquiry " + row.id.slice(0, 8)
          : "Inquiry received · " + row.id.slice(0, 8),
      );
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  }
  function create(event: FormEvent) {
    event.preventDefault();
    void submit({
      property_id: property,
      message,
      reply_to: reply,
      source_id: key.current,
    });
  }
  return (
    <>
      <header className="top">
        <div className="wordmark">
          <span className="mark" aria-hidden="true">
            L
          </span>
          LeadPulse
        </div>
        <nav aria-label="Workspace">
          <button
            className={view === "queue" ? "active" : ""}
            onClick={() => setView("queue")}
          >
            Inquiries
          </button>
          <button
            className={view === "handbooks" ? "active" : ""}
            onClick={() => setView("handbooks")}
          >
            Handbooks
          </button>
          <button
            className={view === "system" ? "active" : ""}
            onClick={() => setView("system")}
          >
            System
          </button>
        </nav>
        <span className="env">
          {config?.emulators
            ? "Local emulators"
            : config?.profile === "gcp"
              ? "Google Cloud"
            : config
              ? "Local workspace"
              : "Connecting…"}
        </span>
      </header>
      <main>
        <div className="mast">
          <div>
            <h1>
              {view === "queue"
                ? "Inquiry desk"
                : view === "system"
                  ? "System"
                  : "Property handbooks"}
            </h1>
            <p>
              {view === "queue"
                ? "Review rental inquiries, cited answers and delivery outcomes."
                : view === "system"
                  ? "Health of each service this deployment depends on."
                  : "Open the source documents used to answer policy questions."}
            </p>
          </div>
          {view === "queue" && (
            <button className="primary" onClick={open} disabled={!config}>
              ＋ New inquiry
            </button>
          )}
        </div>
        {error && (
          <p role="alert" className="warning">
            {error}
          </p>
        )}
        {notice && (
          <p className="notice" role="status">
            {notice}
          </p>
        )}
        {view === "system" ? (
          <SystemPanel config={config} />
        ) : view === "handbooks" ? (
          <HandbookList properties={props} />
        ) : (
          <>
            <SamplePicker
              onError={setError}
              onSubmitted={(row, sample) => {
                setSelected(row.id);
                setFilter("all");
                setNotice(
                  (row.generation ? "Replay · same inquiry " : "Persona submitted · ") +
                    sample.file +
                    " · " +
                    row.id.slice(0, 8),
                );
                void refresh();
              }}
            />
            <div
              className="stats"
              aria-label="Summary of the latest 50 inquiries"
            >
              {[
                ["Recent inquiries", rows.length],
                [
                  "Needs review",
                  rows.filter((r) => r.state === "ESCALATED").length,
                ],
                ["Answered", rows.filter((r) => r.state === "ANSWERED").length],
              ].map(([label, value]) => (
                <div key={label}>
                  <span>{label}</span>
                  <strong>{value}</strong>
                </div>
              ))}
            </div>
            <div className="desk">
              <section className="inbox">
                <div className="sectionhead">
                  <h2>Recent inquiries</h2>
                  <label className="sr" htmlFor="filter">
                    Filter by status
                  </label>
                  <select
                    id="filter"
                    value={filter}
                    onChange={(e) => setFilter(e.target.value)}
                  >
                    <option value="all">All statuses</option>
                    {Object.entries(states).map(([k, v]) => (
                      <option value={k} key={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="items">
                  {visible.map((r) => (
                    <button
                      className={
                        "item " + (current?.id === r.id ? "selected" : "")
                      }
                      key={r.id}
                      onClick={() => setSelected(r.id)}
                    >
                      <span className="meta">
                        {props[r.input.property_id]}
                        <time>{clock(r.created)}</time>
                      </span>
                      <strong>{r.input.message}</strong>
                      <StatusBadge state={r.state} />
                    </button>
                  ))}
                  {!visible.length && (
                    <div className="empty">
                      <h3>
                        {rows.length
                          ? "No matching inquiries"
                          : "Your queue is empty"}
                      </h3>
                      <p>
                        {rows.length
                          ? "Choose another status."
                          : "Submit a sample inquiry to see its answers and delivery history."}
                      </p>
                    </div>
                  )}
                </div>
              </section>
              <InquiryDetail
                current={current}
                properties={props}
                saving={saving}
                onReplay={(input) => void submit(input, true)}
              />
            </div>
          </>
        )}
      </main>
      <dialog ref={modal}>
        <form onSubmit={create}>
          <div className="sectionhead">
            <h2>New inquiry</h2>
            <button
              type="button"
              aria-label="Close dialog"
              onClick={() => modal.current?.close()}
            >
              ×
            </button>
          </div>
          <label>
            Property
            <select
              value={property}
              onChange={(e) => setProperty(e.target.value)}
            >
              {Object.entries(props).map(([id, n]) => (
                <option key={id} value={id}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <label>
            Reply address
            <input
              type="email"
              required
              value={reply}
              onChange={(e) => setReply(e.target.value)}
            />
          </label>
          <label>
            Inquiry
            <textarea
              required
              maxLength={6000}
              rows={5}
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              placeholder="What would you like to know about this property?"
            />
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="actions">
            <button
              type="button"
              onClick={() => setMessage(config?.example ?? "")}
            >
              Use sample
            </button>
            <button disabled={saving || !message.trim()} className="primary">
              Submit inquiry
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
}
export default App;
