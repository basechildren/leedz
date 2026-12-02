import { clock, clockSeconds, OVERALL_LABEL } from "../format";
import type { ServiceState, ServiceStatus, StatusReport } from "../types";

const STATE_LABEL: Record<ServiceState, string> = {
  operational: "Operational",
  degraded: "Degraded",
  down: "Down",
};

function Bar({ service, window }: { service: ServiceStatus; window: number }) {
  const empty = Math.max(0, window - service.history.length);
  return (
    <div className="ticks" role="img" aria-label={`Last ${service.history.length} checks`}>
      {Array.from({ length: empty }, (_, i) => (
        <span key={"e" + i} className="tick tick-none" />
      ))}
      {service.history.map((h) => (
        <span
          key={h.t}
          className={"tick tick-" + h.state}
          title={`${clockSeconds(h.t)} · ${STATE_LABEL[h.state]} · ${h.ms} ms`}
        />
      ))}
    </div>
  );
}

export function StatusPage({ report }: { report: StatusReport | null }) {
  if (!report) {
    return (
      <div className="page">
        <p className="muted">Checking services…</p>
      </div>
    );
  }
  const minutes = Math.round((report.window * report.interval) / 60);
  return (
    <div className="page status">
      <div className={"banner banner-" + report.overall} role="status">
        <span className="banner-icon" aria-hidden="true">
          {report.overall === "operational" ? "✓" : "!"}
        </span>
        {OVERALL_LABEL[report.overall]}
      </div>

      {report.groups.map((group) => (
        <section className="status-group" key={group.name}>
          <h2>{group.name}</h2>
          {group.services.map((s) => (
            <div className="service" key={s.id}>
              <div className="service-head">
                <div>
                  <strong>{s.name}</strong>
                  <span className="muted">{s.description}</span>
                </div>
                <div className="service-meta">
                  <span className="muted">{s.ms !== null ? `${s.ms} ms` : "—"}</span>
                  <span className={"pill pill-" + s.state}>{STATE_LABEL[s.state]}</span>
                </div>
              </div>
              <Bar service={s} window={report.window} />
              <div className="service-foot muted">
                <span>{minutes} min ago</span>
                <span>{s.uptime !== null ? `${s.uptime}% uptime` : ""}</span>
                <span>now</span>
              </div>
            </div>
          ))}
        </section>
      ))}

      <section className="status-group">
        <h2>Recent incidents</h2>
        {report.incidents.length ? (
          <ul className="incidents">
            {report.incidents.map((i) => (
              <li key={i.service + i.start}>
                <span className={"pill pill-" + (i.end ? "resolved" : i.state)}>
                  {i.end ? "Resolved" : STATE_LABEL[i.state]}
                </span>
                <span>
                  <strong>{i.name}</strong> {i.state === "down" ? "down" : "slow"}{" "}
                  {clock(i.start)}
                  {i.end ? ` to ${clock(i.end)}` : ", ongoing"} ·{" "}
                  {i.minutes < 1 ? "under 1 min" : `${Math.round(i.minutes)} min`}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No incidents since monitoring started.</p>
        )}
      </section>

      <p className="footnote muted">
        Checks every {report.interval} s; latency over {report.degraded_ms} ms counts as degraded.
        History is kept in memory since {clock(report.started)} (it resets when the API restarts).
      </p>
    </div>
  );
}
