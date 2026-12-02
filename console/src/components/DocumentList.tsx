import { useEffect, useState } from "react";
import { request } from "../api";
import type { DocumentInfo } from "../types";

/** Each property's lease packet: the documents answers are cited from. */
export function DocumentList({ properties }: { properties: Record<string, string> }) {
  const [docs, setDocs] = useState<Record<string, DocumentInfo[]>>({});
  useEffect(() => {
    for (const id of Object.keys(properties)) {
      request<DocumentInfo[]>("/api/documents/" + id)
        .then((list) => setDocs((d) => ({ ...d, [id]: list })))
        .catch(() => setDocs((d) => ({ ...d, [id]: [] })));
    }
  }, [properties]);
  return (
    <div className="page">
      <header className="page-head">
        <h1>Lease documents</h1>
        <p className="muted">Answers quote these documents and link to the cited page.</p>
      </header>
      <div className="cards">
        {Object.entries(properties).map(([id, name]) => (
          <article className="card" key={id}>
            <h2>{name}</h2>
            <ul>
              {(docs[id] ?? []).map((d) => (
                <li key={d.slug}>
                  <a href={d.url} target="_blank" rel="noreferrer">
                    {d.title} ↗
                  </a>
                  <span className="muted">
                    {d.pages} page{d.pages === 1 ? "" : "s"}
                  </span>
                </li>
              ))}
              {!docs[id] && <li className="muted">Loading…</li>}
            </ul>
          </article>
        ))}
      </div>
    </div>
  );
}
