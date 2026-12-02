import { useState } from "react";
import { clock, sender } from "../format";
import type { Inquiry, Input } from "../types";
import { StatusBadge } from "./StatusBadge";
import { Timeline } from "./Timeline";

export function InquiryDetail({
  inquiry,
  properties,
  busy,
  onReplay,
}: {
  inquiry: Inquiry | undefined;
  properties: Record<string, string>;
  busy: boolean;
  onReplay: (input: Input) => void;
}) {
  const [details, setDetails] = useState(false);
  if (!inquiry) {
    return (
      <section className="detail empty big">
        <h2>Select an inquiry</h2>
        <p>Its answers, the questions for the manager and the delivery record appear here.</p>
      </section>
    );
  }
  const result = inquiry.result;
  const fields = Object.entries(result?.fields ?? {}).filter(([, v]) => v);
  const deliveries = Object.entries(inquiry.deliveries);
  return (
    <section className="detail" aria-label="Inquiry detail">
      <header className="detail-head">
        <div>
          <h2>{sender(result?.fields.name, inquiry.input.reply_to)}</h2>
          <p className="muted">
            {properties[inquiry.input.property_id]} · {inquiry.input.reply_to} ·{" "}
            {clock(inquiry.created)}
          </p>
        </div>
        <StatusBadge state={inquiry.state} />
      </header>

      <blockquote className="message">{inquiry.input.message}</blockquote>
      {!!fields.length && (
        <dl className="facts">
          {fields.map(([k, v]) => (
            <div key={k}>
              <dt>{k.replace("_", " ")}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}

      {!result ? (
        <p className="pending">Waiting for a worker to read the lease documents…</p>
      ) : (
        <>
          <h3 className="section-title">Answered</h3>
          {result.answers.length ? (
            <ul className="answers">
              {result.answers.map((a, i) => (
                <li key={i}>
                  <p className="question">{a.question}</p>
                  <p className="answer">{a.quote}</p>
                  <a href={a.url} target="_blank" rel="noreferrer" className="cite">
                    {a.citation ?? `${a.document}, p. ${a.page}`} ↗
                  </a>
                  {details && (
                    <p className="tech">
                      BM25 {a.score?.toFixed(2)} · {a.chunk_id} · version {a.version}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">Nothing could be answered from the lease documents.</p>
          )}

          {!!result.review.length && (
            <>
              <h3 className="section-title">Needs manager</h3>
              <ul className="flags">
                {result.review.map((q, i) => (
                  <li key={i}>{q}</li>
                ))}
              </ul>
            </>
          )}
        </>
      )}

      <details className="fold">
        <summary>Pipeline</summary>
        <Timeline inquiry={inquiry} />
      </details>

      <details className="fold">
        <summary>
          Deliveries <span className="muted">({deliveries.length})</span>
        </summary>
        {deliveries.length ? (
          deliveries.map(([role, d]) => (
            <div className="delivery" key={role}>
              <p>
                <strong>{role === "manager" ? "Manager summary" : "Reply to prospect"}</strong>{" "}
                <span className="muted">
                  to {d.recipient} · {d.status.toLowerCase()} via {d.mode}
                  {d.reason ? " · " + d.reason : ""}
                </span>
              </p>
              <p className="subject">{d.subject}</p>
              <pre>{d.body}</pre>
            </div>
          ))
        ) : (
          <p className="muted">No emails yet.</p>
        )}
      </details>

      <footer className="detail-foot">
        <button className="ghost" onClick={() => setDetails((v) => !v)} aria-pressed={details}>
          {details ? "Hide details" : "Details"}
        </button>
        <button disabled={busy} onClick={() => onReplay(inquiry.input)}>
          Replay as duplicate
        </button>
      </footer>
      {details && (
        <dl className="tech-grid">
          <div>
            <dt>Inquiry id</dt>
            <dd>{inquiry.id}</dd>
          </div>
          <div>
            <dt>Source id</dt>
            <dd>{inquiry.input.source_id}</dd>
          </div>
          <div>
            <dt>Attempts (generation)</dt>
            <dd>{inquiry.generation}</dd>
          </div>
          <div>
            <dt>Outbox</dt>
            <dd>{inquiry.outbox}</dd>
          </div>
          {inquiry.last_error && (
            <div>
              <dt>Last error</dt>
              <dd>{inquiry.last_error}</dd>
            </div>
          )}
          {inquiry.call?.status && (
            <div>
              <dt>Call</dt>
              <dd>{inquiry.call.status}</dd>
            </div>
          )}
        </dl>
      )}
    </section>
  );
}
