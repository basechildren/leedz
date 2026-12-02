import { useEffect, useState } from "react";
import { request } from "../api";
import type { Config, ServiceHealth } from "../types";

/** Health of every service the API depends on (from /api/system), refreshed every 5 s. */
export function SystemPanel({ config }: { config: Config | null }) {
  const [services, setServices] = useState<ServiceHealth[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const rows = await request<ServiceHealth[]>("/api/system");
        if (alive) {
          setServices(rows);
          setError("");
        }
      } catch (e) {
        if (alive) setError(String(e));
      } finally {
        if (alive) timer = setTimeout(poll, 5000);
      }
    };
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, []);
  return (
    <div className="system">
      {error && <p role="alert">{error}</p>}
      <div className="services">
        {(services ?? []).map((s) => (
          <article key={s.name} className={s.ok ? "up" : "down"}>
            <span className="dot" aria-hidden="true" />
            <h2>{s.name}</h2>
            <p>
              {s.ok ? "healthy" : s.detail} · {s.ms} ms
            </p>
          </article>
        ))}
        {services && !services.length && (
          <p>No service checks are configured for this deployment.</p>
        )}
      </div>
      {config && (
        <dl className="runtime">
          <div>
            <dt>Environment</dt>
            <dd>
              {config.emulators
                ? "Local emulators"
                : config.profile === "gcp"
                  ? "Google Cloud"
                  : "Local (SQLite)"}
            </dd>
          </div>
          <div>
            <dt>Extraction</dt>
            <dd>{config.model}</dd>
          </div>
          <div>
            <dt>Delivery</dt>
            <dd>{config.delivery}</dd>
          </div>
          <div>
            <dt>Cache</dt>
            <dd>{config.cache}</dd>
          </div>
          <div>
            <dt>Build</dt>
            <dd>{config.git_sha}</dd>
          </div>
        </dl>
      )}
    </div>
  );
}
