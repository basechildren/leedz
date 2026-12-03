import { useState } from "react";
import { clock, sender, waiting } from "../format";
import type { Inquiry, Input } from "../types";
import { FollowUpForm } from "./FollowUpForm";
import { StatusBadge } from "./StatusBadge";
import { Timeline } from "./Timeline";

const FIELD_LABEL: Record<string, string> = { name: "Name", budget: "Budget", move_in: "Move-in" };

export function InquiryDetail({
  inquiry,
  properties,
  busy,
  onReplay,
  onNotice,
  onError,
  onEditProfile,
  onTrace,
}: {
  inquiry: Inquiry | undefined;
  properties: Record<string, string>;
  busy: boolean;
  onReplay: (input: Input) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  onEditProfile: (id: string) => void;
  onTrace: (id: string) => void;
}) {
  const [details, setDetails] = useState(false);
  if (!inquiry) {
    return (
      <section className="pane detail-pane">
        <p className="empty">Select an inquiry.</p>
      </section>
    );
  }
  const result = inquiry.result;
  const fields = Object.entries(result?.fields ?? {}).filter(([, v]) => v);
  const deliveries = Object.entries(inquiry.deliveries);
  const open = waiting(inquiry).length > 0;
  const followUp = (
    <FollowUpForm
      key={inquiry.id}
      inquiry={inquiry}
      onSent={onNotice}
      onError={onError}
      onEditProfile={() => onEditProfile(inquiry.input.property_id)}
    />
  );
  return (
    <section className="pane detail-pane" aria-label="Inquiry">
      <div className="detail">
        <header className="detail-head">
          <div>
            <h2>{sender(result?.fields.name, inquiry.input.reply_to)}</h2>
            <p className="muted">
              {inquiry.input.reply_to} · {clock(inquiry.created)}
            </p>
          </div>
          <StatusBadge state={inquiry.state} />
        </header>
        <p className="detail-property">
          <span>{properties[inquiry.input.property_id]}</span>
          <button className="button text" onClick={() => onEditProfile(inquiry.input.property_id)}>
            Property details
          </button>
        </p>

        {/* What needs the manager comes first; the message and answers are context for it. */}
        {result && open && followUp}

        <section className="block">
          <h3>Message</h3>
          <p className="message">{inquiry.input.message}</p>
          {!!fields.length && (
            <dl className="facts">
              {fields.map(([k, v]) => (
                <div key={k}>
                  <dt>{FIELD_LABEL[k] ?? k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
          )}
        </section>

        {!result ? (
          <p className="muted">Processing…</p>
        ) : (
          <>
            <section className="block">
              <h3>
                Answered automatically{" "}
                <span className="muted">({result.answers.length})</span>
              </h3>
              {result.answers.length ? (
                <ul className="answers">
                  {result.answers.map((a, i) => (
                    <li key={i}>
                      <p className="question">{a.question}</p>
                      <p>{a.quote}</p>
                      {a.url ? (
                        <a href={a.url} target="_blank" rel="noreferrer">
                          {a.citation ?? `${a.document}, p. ${a.page}`}
                        </a>
                      ) : (
                        <p className="muted small">{a.citation}</p>
                      )}
                      {details && (
                        <p className="mono muted">
                          score {a.score?.toFixed(2)} · {a.chunk_id}
                        </p>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="muted">None.</p>
              )}
            </section>
            {!open && followUp}
          </>
        )}

        {inquiry.call && (
          <details className="fold" open={inquiry.state === "CALLING" || undefined}>
            <summary>
              Phone call {inquiry.call.phone ? `to ${inquiry.call.phone}` : ""} ·{" "}
              {(inquiry.call.status ?? "").toLowerCase()}
            </summary>
            {inquiry.call.transcript?.length ? (
              <ol className="transcript">
                {inquiry.call.transcript.map((line, i) => (
                  <li key={i} className={line.who === "caller" ? "caller" : "agent"}>
                    <span className="muted">{line.who === "caller" ? "Caller" : "Agent"}</span> {line.text}
                  </li>
                ))}
              </ol>
            ) : (
              <p className="muted">
                {inquiry.state === "CALLING" ? "The transcript appears when the call ends." : "No transcript."}
              </p>
            )}
          </details>
        )}

        <details className="fold">
          <summary>Pipeline</summary>
          <Timeline inquiry={inquiry} />
        </details>

        <details className="fold">
          <summary>Deliveries ({deliveries.length})</summary>
          {deliveries.length ? (
            deliveries.map(([role, d]) => (
              <div className="delivery" key={role}>
                <p>
                  <span className="question">
                    {role === "manager" ? "Manager summary" : "Reply to prospect"}
                  </span>{" "}
                  <span className="muted">
                    to {d.recipient} · {d.status.toLowerCase()}
                    {d.reason ? ` (${d.reason})` : ""}
                  </span>
                </p>
                <p className="muted">{d.subject}</p>
                <pre>{d.body}</pre>
                {!!d.attachments?.length && (
                  <ul className="attachments">
                    {d.attachments.map((a) => (
                      <li key={a.id}>
                        <a
                          href={`/api/properties/${inquiry.input.property_id}/photos/${a.id}`}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Attached: {a.name || a.id}
                        </a>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ))
          ) : (
            <p className="muted">None yet.</p>
          )}
        </details>

        {details && (
          <dl className="tech">
            <div>
              <dt>Inquiry</dt>
              <dd>{inquiry.id}</dd>
            </div>
            <div>
              <dt>Source</dt>
              <dd>{inquiry.input.source_id}</dd>
            </div>
            <div>
              <dt>Attempts</dt>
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
                <dd>
                  {inquiry.call.status}
                  {inquiry.call.duration ? ` · ${inquiry.call.duration} s` : ""}
                  {inquiry.call.reason ? ` · ${inquiry.call.reason}` : ""}
                </dd>
              </div>
            )}
          </dl>
        )}

        <footer className="detail-foot">
          <button className="button text" onClick={() => setDetails((v) => !v)} aria-pressed={details}>
            {details ? "Hide details" : "Show details"}
          </button>
          <span className="detail-actions">
            <button className="button" onClick={() => onTrace(inquiry.id)}>
              Trace on system map
            </button>
            <button className="button" disabled={busy} onClick={() => onReplay(inquiry.input)}>
              Replay as duplicate
            </button>
          </span>
        </footer>
      </div>
    </section>
  );
}
