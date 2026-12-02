import { useEffect, useState } from "react";
import { request } from "../api";
import type { DocumentInfo } from "../types";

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
    <div className="content">
      <h1>Documents</h1>
      <p className="muted lead">Answers quote these lease documents and link to the cited page.</p>
      {Object.entries(properties).map(([id, name]) => (
        <section className="group" key={id}>
          <h2>{name}</h2>
          <ul className="plain-list">
            {(docs[id] ?? []).map((d) => (
              <li key={d.slug}>
                <a href={d.url} target="_blank" rel="noreferrer">
                  {d.title}
                </a>
                <span className="muted tabular">
                  {d.pages} {d.pages === 1 ? "page" : "pages"}
                </span>
              </li>
            ))}
            {!docs[id] && <li className="muted">Loading…</li>}
          </ul>
        </section>
      ))}
    </div>
  );
}
