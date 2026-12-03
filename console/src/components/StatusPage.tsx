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
  not_configured: ["Not enabled", "idle"],
  warming_up: ["Warming up", "idle"],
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
  // Services this deployment does not use are left out of the list and named once at the end.
  const off = report.groups.flatMap((g) => g.services).filter((s) => s.state === "not_configured");
  const groups = report.groups
    .map((g) => ({ ...g, services: g.services.filter((s) => s.state !== "not_configured") }))
    .filter((g) => g.services.length);
  return (
    <div className="content">
      <h1>Status</h1>
      <p className={"overall " + tone}>
        <span className={"dot large " + tone} aria-hidden="true" />
        {headline}
        <span className="overall-note">Checked every {report.interval} s</span>
      </p>

      {groups.map((group) => (
        <section className="group" key={group.name}>
          <h2>{group.name}</h2>
          <ul className="services">
            {group.services.map((s) => (
              <li key={s.id}>
                <div className="service-line">
                  <span className={"dot " + STATE[s.state][1]} aria-hidden="true" />
                  <span className="service-name">{s.name}</span>
                  <span className="muted service-desc">{s.description}</span>
                  <span className="muted tabular service-stat" title={`Slow above ${s.slow_ms} ms`}>
                    {s.state !== "operational" && <span className={"state " + STATE[s.state][1]}>{STATE[s.state][0]} · </span>}
                    {s.ms !== null ? `${Math.round(s.ms)} ms · ` : ""}
                    {s.uptime !== null ? `${s.uptime}%` : "—"}
                  </span>
                </div>
                {s.detail && s.detail !== "ok" && <p className="muted service-detail">{s.detail}</p>}
                <History service={s} window={report.window} />
                <p className="bar-legend muted" aria-hidden="true">
                  <span>{minutes} min ago</span>
                  <span>{s.uptime !== null ? `${s.uptime}% uptime` : ""}</span>
                  <span>Now</span>
                </p>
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
        Checked against {environment} while this page is open, at most every {report.interval} s.
        Bars cover the last {minutes} minutes. A service counts as slow or down after two bad
        checks in a row; hover a service for its slow threshold. Since {clock(report.started)}.
      </p>
      {off.length > 0 && (
        <p className="footnote muted not-enabled">
          Not enabled:{" "}
          {off.map((s, i) => (
            <span key={s.id} title={s.detail}>
              {s.name}
              {i < off.length - 1 ? ", " : ""}
            </span>
          ))}
        </p>
      )}
    </div>
  );
}
