import type { Inquiry, Input } from "../types";
import { clock } from "../format";
import { StatusBadge } from "./StatusBadge";
import { Timeline } from "./Timeline";

export function InquiryDetail({
  current,
  properties: props,
  saving,
  onReplay,
}: {
  current: Inquiry | undefined;
  properties: Record<string, string>;
  saving: boolean;
  onReplay: (input: Input) => void;
}) {
  return (
    <section className="detail">
      {current ? (
        <>
          <div className="sectionhead">
            <span className="id">INQ / {current.id.slice(0, 8)}</span>
            <StatusBadge state={current.state} />
          </div>
          <h2>{props[current.input.property_id]}</h2>
          <p className="original">{current.input.message}</p>
          <div className="meta">
            <span>{current.input.reply_to}</span>
            <span>{clock(current.created)}</span>
          </div>
          <Timeline inquiry={current} />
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
                  <h3>
                    Supported answer
                    {a.section ? <small> · {a.section}</small> : null}
                    {a.score !== undefined ? <small> · BM25 {a.score.toFixed(2)}</small> : null}
                  </h3>
                  <p className="asked">“{a.question}”</p>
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
                  {v.reason ? " · " + v.reason : ""}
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
              onClick={() => onReplay(current.input)}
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
  );
}
