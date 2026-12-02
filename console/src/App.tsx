import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import "./App.css";

type Input = {
  property_id: string;
  message: string;
  source_id: string;
  reply_to: string;
};
type Answer = {
  question: string;
  quote: string;
  document: string;
  page: number;
  url: string;
};
type Result = {
  fields: Record<string, string | null>;
  answers: Answer[];
  review: string[];
};
type Delivery = {
  subject: string;
  body: string;
  recipient: string;
  status: string;
  mode: string;
};
type Inquiry = {
  id: string;
  input: Input;
  created: number;
  completed: number | null;
  generation: number;
  state: string;
  deliveries: Record<string, Delivery>;
  result: Result | null;
};
type Config = {
  properties: Record<string, string>;
  profile: string;
  delivery: string;
  model: string;
  example: string;
};
const states: Record<string, string> = {
  RECEIVED: "Received",
  PROCESSING: "Processing",
  ANSWERED: "Answered",
  ESCALATED: "Needs review",
  FAILED: "Failed",
};
const clock = (n: number) =>
  new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
  }).format(n * 1000);
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === "string"
        ? body.detail
        : "Request failed (" + response.status + ").",
    );
  }
  return response.json();
}
function Badge({ state }: { state: string }) {
  return (
    <span className={"badge " + state.toLowerCase()}>
      {states[state] || state}
    </span>
  );
}
function App() {
  const [config, setConfig] = useState<Config | null>(null);
  const [rows, setRows] = useState<Inquiry[]>([]);
  const [selected, setSelected] = useState("");
  const [view, setView] = useState<"queue" | "handbooks">("queue");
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
        </nav>
        <span className="env">
          {config?.profile === "gcp"
            ? "Google Cloud"
            : config
              ? "Local workspace"
              : "Connecting…"}
        </span>
      </header>
      <main>
        <div className="mast">
          <div>
            <h1>{view === "queue" ? "Inquiry desk" : "Property handbooks"}</h1>
            <p>
              {view === "queue"
                ? "Review rental inquiries, cited answers and delivery outcomes."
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
        {view === "handbooks" ? (
          <div className="books">
            {Object.entries(props).map(([id, name]) => (
              <article key={id}>
                <span className="docicon">PDF</span>
                <h2>{name}</h2>
                <p>Resident handbook · Edition 1</p>
                <a
                  href={"/api/handbooks/" + id}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open handbook ↗
                </a>
              </article>
            ))}
          </div>
        ) : (
          <>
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
                      <Badge state={r.state} />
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
              <section className="detail">
                {current ? (
                  <>
                    <div className="sectionhead">
                      <span className="id">INQ / {current.id.slice(0, 8)}</span>
                      <Badge state={current.state} />
                    </div>
                    <h2>{props[current.input.property_id]}</h2>
                    <p className="original">{current.input.message}</p>
                    <div className="meta">
                      <span>{current.input.reply_to}</span>
                      <span>{clock(current.created)}</span>
                    </div>
                    {current.result && (
                      <>
                        <div className="fields">
                          {Object.entries(current.result.fields).map(
                            ([k, v]) => (
                              <div key={k}>
                                <span>{k.replace("_", " ")}</span>
                                <b>{v ?? "Unspecified"}</b>
                              </div>
                            ),
                          )}
                        </div>
                        {current.result.answers.map((a, i) => (
                          <div className="evidence" key={i}>
                            <h3>Supported answer</h3>
                            <p>{a.quote}</p>
                            <a href={a.url} target="_blank" rel="noreferrer">
                              {a.document} · p. {a.page} ↗
                            </a>
                          </div>
                        ))}
                        {!!current.result.review.length && (
                          <div className="review">
                            <h3>Manager review</h3>
                            <ul>
                              {current.result.review.map((q, i) => (
                                <li key={i}>{q}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                      </>
                    )}
                    <h3 className="deliveryheading">Delivery history</h3>
                    {Object.entries(current.deliveries).map(([role, v]) => (
                      <details key={role}>
                        <summary>
                          <span>{role}</span>
                          <small>
                            {v.status.toLowerCase()} · {v.mode}
                          </small>
                        </summary>
                        <p>{v.recipient}</p>
                        <strong>{v.subject}</strong>
                        <pre>{v.body}</pre>
                      </details>
                    ))}
                    {!Object.keys(current.deliveries).length && (
                      <p>Waiting for the worker.</p>
                    )}
                    <div className="actions">
                      <button
                        disabled={saving}
                        onClick={() => void submit(current.input, true)}
                      >
                        Replay inquiry
                      </button>
                      <span>Attempt {current.generation}</span>
                    </div>
                  </>
                ) : (
                  <div className="empty big">
                    <div className="paper" aria-hidden="true">
                      ≡
                    </div>
                    <h2>Inquiry details</h2>
                    <p>Answers, citations and manager handoffs appear here.</p>
                  </div>
                )}
              </section>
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
