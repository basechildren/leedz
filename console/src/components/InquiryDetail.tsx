import { useState } from "react";
import { clock, sender, waiting } from "../format";
import type { Inquiry, Input } from "../types";
import { FollowUpForm } from "./FollowUpForm";
import { StatusBadge } from "./StatusBadge";
import { Timeline } from "./Timeline";

const FIELD_LABEL: Record<string, string> = { name: "Name", budget: "Budget", move_in: "Move-in" };

function DocIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
      <path d="M4 1.5h5l3 3v10H4z" fill="none" stroke="currentColor" strokeWidth="1.3" />
      <path d="M9 1.5v3h3M6 8h4M6 10.5h4" fill="none" stroke="currentColor" strokeWidth="1.3" />
    </svg>
  );
}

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
  const call = inquiry.call;
  // A conversation worth showing: one in progress or with a transcript.
  const talked = inquiry.state === "CALLING" || !!call?.transcript?.length;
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
              {inquiry.input.reply_to} · {clock(inquiry.created)} ·{" "}
              <button className="link" onClick={() => onEditProfile(inquiry.input.property_id)}>
                {properties[inquiry.input.property_id] ?? "Property"}
              </button>
            </p>
          </div>
          <StatusBadge state={inquiry.state} />
        </header>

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
            {!!result.answers.length && (
              <section className="block">
                <h3>
                  Answered automatically <span className="muted">({result.answers.length})</span>
                </h3>
                <ul className="answers">
                  {result.answers.map((a, i) => (
                    <li key={i}>
                      <p className="question">{a.question}</p>
                      <p>{a.quote}</p>
                      {a.url ? (
                        <a className="citation" href={a.url} target="_blank" rel="noreferrer"
                          title="Open the source document on this page">
                          <DocIcon />
                          {a.citation ?? `${a.document}, p. ${a.page}`}
                        </a>
                      ) : (
                        <p className="citation plain">
                          <DocIcon />
                          {a.citation}
                        </p>
                      )}
                      {details && (
                        <p className="mono muted">
                          score {a.score?.toFixed(2)} · {a.chunk_id}
                        </p>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {!open && followUp}
          </>
        )}

        {talked && call && (
          <details className="fold" open={inquiry.state === "CALLING" || undefined}>
            <summary>Conversation with the agent</summary>
            {call.transcript?.length ? (
              <ol className="transcript">
                {call.transcript.map((line, i) => (
                  <li key={i} className={line.who === "caller" ? "caller" : "agent"}>
                    <span className="muted">{line.who === "caller" ? "Prospect" : "Agent"}</span> {line.text}
                  </li>
                ))}
              </ol>
            ) : (
              <p className="muted">The transcript appears when the conversation ends.</p>
            )}
          </details>
        )}

        <details className="fold">
          <summary>Emails ({deliveries.length})</summary>
          {deliveries.length ? (
            deliveries.map(([role, d]) => (
              <div className="delivery" key={role}>
                <p>
                  <span className="question">
                    {role === "manager" ? "Summary to you" : "Reply to prospect"}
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

        {/* Everything technical in one place, closed by default. */}
        <details className="fold" onToggle={(e) => setDetails(e.currentTarget.open)}>
          <summary>Behind the scenes</summary>
          <div className="behind">
            <Timeline inquiry={inquiry} />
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
              {call?.status && (
                <div>
                  <dt>Voice</dt>
                  <dd>
                    {call.status.toLowerCase()}
                    {call.duration ? ` · ${call.duration} s` : ""}
                    {call.reason ? ` · ${call.reason}` : ""}
                  </dd>
                </div>
              )}
            </dl>
            <div className="detail-actions">
              <button className="button" onClick={() => onTrace(inquiry.id)}>
                Trace on system map
              </button>
              <button className="button" disabled={busy} onClick={() => onReplay(inquiry.input)}>
                Replay as duplicate
              </button>
            </div>
          </div>
        </details>
      </div>
    </section>
  );
}
