export function HandbookList({
  properties,
}: {
  properties: Record<string, string>;
}) {
  return (
    <div className="books">
      {Object.entries(properties).map(([id, name]) => (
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
  );
}
