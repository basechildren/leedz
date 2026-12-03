import { clock, clockSeconds } from "../format";
import type { ServiceState, ServiceStatus, StatusReport } from "../types";

const OVERALL: Record<StatusReport["overall"], [string, string]> = {
  operational: ["All systems normal", "ok"],
  degraded: ["Degraded performance", "warn"],
  partial_outage: ["Partial outage", "warn"],
  major_outage: ["Major outage", "bad"],
};
const STATE: Record<ServiceState, [string, string]> = {
  operational: ["Normal", "ok"],
  degraded: ["Slow", "warn"],
  down: ["Down", "bad"],
  not_configured: ["Not configured", "idle"],
};

function History({ service, window }: { service: ServiceStatus; window: number }) {
  const empty = Math.max(0, window - service.history.length);
  return (
    <div className="bar" aria-hidden="true">
      {Array.from({ length: empty }, (_, i) => (
        <span key={"e" + i} className="tick none" />
      ))}
      {service.history.map((h) => (
        <span
          key={h.t}
          className={"tick " + STATE[h.state][1]}
          title={`${clockSeconds(h.t)} · ${STATE[h.state][0]} · ${h.ms} ms`}
        />
      ))}
    </div>
  );
}

export function StatusPage({ report, environment }: { report: StatusReport | null; environment: string }) {
  if (!report) {
    return (
      <div className="content">
        <h1>Status</h1>
        <p className="muted">Checking…</p>
      </div>
    );
  }
  const [headline, tone] = OVERALL[report.overall];
  const minutes = Math.round((report.window * report.interval) / 60);
  return (
    <div className="content">
      <h1>Status</h1>
      <p className="overall">
        <span className={"dot large " + tone} aria-hidden="true" />
        {headline}
      </p>

      {report.groups.map((group) => (
        <section className="group" key={group.name}>
          <h2>{group.name}</h2>
          <ul className="services">
            {group.services.map((s) => (
              <li key={s.id} className={s.state === "not_configured" ? "unconfigured" : undefined}>
                <div className="service-line">
                  <span className={"dot " + STATE[s.state][1]} aria-hidden="true" />
                  <span className="service-name">{s.name}</span>
                  <span className="muted service-desc">{s.description}</span>
                  <span className="muted tabular service-stat">
                    {s.state === "not_configured" ? (
                      "Not configured"
                    ) : (
                      <>
                        {s.state !== "operational" && <span className={"state " + STATE[s.state][1]}>{STATE[s.state][0]} · </span>}
                        {s.ms !== null ? `${Math.round(s.ms)} ms · ` : ""}
                        {s.uptime !== null ? `${s.uptime}%` : "—"}
                      </>
                    )}
                  </span>
                </div>
                {s.detail && s.detail !== "ok" && <p className="muted service-detail">{s.detail}</p>}
                {s.state !== "not_configured" && <History service={s} window={report.window} />}
              </li>
            ))}
          </ul>
        </section>
      ))}

      <section className="group" id="incidents">
        <h2>Incidents</h2>
        {report.incidents.length ? (
          <ul className="plain-list incidents">
            {report.incidents.map((i) => (
              <li key={i.service + i.start}>
                <span>
                  {i.name} {i.state === "down" ? "unavailable" : "slow"}
                  {i.end ? "" : " (ongoing)"}
                </span>
                <span className="muted tabular">
                  {clock(i.start)}
                  {i.end ? `–${clock(i.end)}` : ""} ·{" "}
                  {i.minutes < 1 ? "< 1 min" : `${Math.round(i.minutes)} min`}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No incidents.</p>
        )}
      </section>

      <p className="footnote muted">
        Checked every {report.interval} s against {environment}, and again whenever this page
        loads after a gap. Grey services are not part of this deployment. Bars show the last {minutes}{" "}
        minutes; responses slower than {report.degraded_ms} ms count as slow. History resets when
        the API restarts (since {clock(report.started)}).
      </p>
    </div>
  );
}
