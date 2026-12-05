import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { onTalk, talkSnapshot } from "./agent";
import { request } from "./api";
import { InquiryDetail } from "./components/InquiryDetail";
import { InquiryList } from "./components/InquiryList";
import { LoadTestPage } from "./components/LoadTestPage";
import { NewInquiryDialog } from "./components/NewInquiryDialog";
import { PropertyProfiles } from "./components/PropertyProfiles";
import { StatusPage } from "./components/StatusPage";
import { CallPill, CallStage } from "./components/CallStage";
import { waiting } from "./format";
import type { Config, Inquiry, Input, StatusReport } from "./types";
import { usePoll } from "./usePoll";

// Two groups: the leasing work a manager does every day, and the system pages used to run and
// measure the service. Lease documents live with their property on the Properties page.
const sections = [
  { label: "Leasing", views: [["inbox", "Inbox"], ["properties", "Properties"]] },
  { label: "System", views: [["status", "Status"], ["load", "Load test"]] },
] as const;
type View = (typeof sections)[number]["views"][number][0];

function environmentLabel(config: Config | null) {
  if (!config) return "";
  if (config.emulators) return "local emulators";
  return config.profile === "gcp" ? "Google Cloud" : "local SQLite";
}

function App() {
  const [view, setView] = useState<View>("inbox");
  const [property, setProperty] = useState("");
  const [profileFromInquiry, setProfileFromInquiry] = useState(false);
  const [config, setConfig] = useState<Config | null>(null);
  const [rows, setRows] = useState<Inquiry[]>([]);
  const [loading, setLoading] = useState(true);
  const [report, setReport] = useState<StatusReport | null>(null);
  const [selected, setSelected] = useState("");
  const [filter, setFilter] = useState("all");
  const [hideLoad, setHideLoad] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [composing, setComposing] = useState(false);
  const [talkFirst, setTalkFirst] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [view]);

  // A call takes over the screen while it runs. When it ends, the stage says so for a moment,
  // then the inbox opens on that inquiry with its transcript. Checked on each inbox poll.
  const [call, setCall] = useState<{ id: string; ended: boolean } | null>(null);
  const [minimized, setMinimized] = useState("");
  const callRef = useRef(call);
  // A manual inquiry opens Load test and is traced through the system map, stage by stage.
  const [traced, setTraced] = useState("");
  const tracedRef = useRef(traced);
  useEffect(() => {
    tracedRef.current = traced;
  }, [traced]);
  const track = useCallback((items: Inquiry[]) => {
    const active = items.find((r) => r.state === "CALLING");
    const current = callRef.current;
    const set = (next: typeof current) => {
      callRef.current = next;
      setCall(next);
    };
    if (active && active.id !== current?.id) {
      set({ id: active.id, ended: false });
    } else if (!active && current && !current.ended) {
      set({ ...current, ended: true });
      setTimeout(() => {
        if (callRef.current?.id !== current.id) return;
        set(null);
        setSelected(current.id);
        setFilter("all");
        // A traced inquiry goes back to the map to finish its trip; any other to the inbox.
        setView(tracedRef.current === current.id ? "load" : "inbox");
      }, 2500);
    }
  }, []);

  // Keep polling faster while a voice call is ringing or an inquiry/load run is still in flight.
  const configLoadedRef = useRef(false);
  const refresh = useCallback(async () => {
    try {
      const itemsPromise = request<Inquiry[]>(hideLoad ? "/api/inquiries?hide_load=true" : "/api/inquiries");
      if (!configLoadedRef.current) {
        const [c, items] = await Promise.all([request<Config>("/api/config"), itemsPromise]);
        configLoadedRef.current = true;
        setConfig(c);
        setRows(items);
        track(items);
      } else {
        const items = await itemsPromise;
        setRows(items);
        track(items);
      }
      setError("");
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [hideLoad, track]);
  const talk = useSyncExternalStore(onTalk, talkSnapshot);
  const tracing = rows.find((r) => r.id === traced);
  const activeWork = rows.some((r) => !["ANSWERED", "ESCALATED", "FAILED"].includes(r.state));
  const liveInThisTab = !!call && !call.ended && talk.id === call.id && (talk.state === "live" || talk.state === "connecting");
  const fullScreenCall = !!call && !call.ended && minimized !== call.id;
  usePoll(
    refresh,
    call && !call.ended
      ? liveInThisTab
        ? 3000
        : 500
      : (tracing && !tracing.completed) || activeWork
        ? 500
        : 5000,
  );
  useEffect(() => {
    let prev = talkSnapshot().state;
    return onTalk(() => {
      const next = talkSnapshot().state;
      if (next !== prev && next === "ended") void refresh();
      prev = next;
    });
  }, [refresh]);

  async function syncInbox() {
    setSyncing(true);
    try {
      const { accepted } = await request<{ accepted: number }>("/ops/gmail-sync", { method: "POST" });
      setNotice(accepted ? `${accepted} new email${accepted === 1 ? "" : "s"} picked up.` : "No new email.");
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setSyncing(false);
    }
  }
  usePoll(
    async () => {
      try {
        setReport(await request<StatusReport>("/api/status"));
      } catch {
        setReport(null);
      }
    },
    (view === "status" || view === "load") && !fullScreenCall ? 5000 : null,
  );

  // Submit a new inquiry (or replay an existing source_id) and trace live progress on the map.
  async function submit(input: Input, replay = false) {
    setBusy(true);
    setError("");
    try {
      const row = await request<Inquiry>("/api/inquiries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input),
      });
      setComposing(false);
      setSelected(row.id);
      setFilter("all");
      if (replay) {
        setView("inbox");
        setNotice("Same inquiry returned. Nothing was sent again.");
      } else {
        setTraced(row.id);
        setView("load");
        setNotice("Inquiry received. Follow it on the system map.");
      }
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const properties = config?.properties ?? {};
  const current = rows.find((r) => r.id === selected) ?? rows[0];
  const onCall = call ? rows.find((r) => r.id === call.id) : undefined;

  const needsYou = rows.filter((r) => r.state === "ESCALATED" && waiting(r).length).length;
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <img src="/brand/logo-mark.png" alt="" width={41} height={28} />
          <span>LeadPulse</span>
        </div>
        <button
          className="button primary new-inquiry"
          onClick={() => {
            setTalkFirst(false);
            setComposing(true);
          }}
          disabled={!config}
        >
          New inquiry
        </button>
        {config?.voice === "browser" && (
          <button
            className="button new-inquiry talk-entry"
            onClick={() => {
              setTalkFirst(true);
              setComposing(true);
            }}
          >
            Talk to an agent
          </button>
        )}
        <nav className="nav" aria-label="Views">
          {sections.map((section) => (
            <div className="nav-group" key={section.label}>
              <p className="nav-label">{section.label}</p>
              {section.views.map(([id, label]) => (
                <button
                  key={id}
                  className={view === id ? "nav-item active" : "nav-item"}
                  aria-current={view === id ? "page" : undefined}
                  onClick={() => {
                    setProfileFromInquiry(false);
                    // A trace plays once. Leaving it ends it, so coming back to Load test
                    // shows the plain map instead of replaying the same inquiry.
                    if (id !== "load" || view !== "load") setTraced("");
                    setView(id);
                  }}
                >
                  {label}
                  {id === "inbox" && needsYou > 0 && (
                    <span className="nav-count" aria-hidden="true">
                      {needsYou}
                    </span>
                  )}
                </button>
              ))}
            </div>
          ))}
        </nav>
        {config && <p className="sidebar-foot muted small">{environmentLabel(config)}</p>}
      </aside>

      {(notice || (error && !composing)) && (
        <div className={error && !composing ? "toast error" : "toast"} role="status">
          <span>{error && !composing ? error : notice}</span>
          <button
            className="toast-close"
            aria-label="Dismiss"
            onClick={() => {
              setNotice("");
              setError("");
            }}
          >
            ×
          </button>
        </div>
      )}

      <main className="inbox" hidden={view !== "inbox"}>
        <InquiryList
          rows={rows}
          loading={loading}
          selected={current?.id}
          properties={properties}
          filter={filter}
          onFilter={setFilter}
          onSelect={setSelected}
          hideLoad={hideLoad}
          onHideLoad={setHideLoad}
          onSync={config?.gmail ? () => void syncInbox() : undefined}
          syncing={syncing}
        />
        <InquiryDetail
          inquiry={current}
          properties={properties}
          busy={busy}
          onReplay={(input) => void submit(input, true)}
          onNotice={(message) => {
            setNotice(message);
            void refresh();
          }}
          onError={setError}
          onEditProfile={(id) => {
            if (current) setSelected(current.id);
            setProperty(id);
            setProfileFromInquiry(true);
            setView("properties");
          }}
          onTrace={(id) => {
            setTraced(id);
            setView("load");
          }}
        />
      </main>
      {view !== "inbox" && (
        <main className={`page page-${view}`}>
          {view === "status" ? (
            <StatusPage report={report} environment={environmentLabel(config)} />
          ) : view === "load" ? (
            <LoadTestPage
              config={config}
              report={report}
              rows={rows}
              trace={tracing}
              onStopTrace={() => setTraced("")}
            />
          ) : (
            <PropertyProfiles
              properties={properties}
              property={property}
              onPropertyChange={setProperty}
              onBack={profileFromInquiry ? () => setView("inbox") : undefined}
            />
          )}
        </main>
      )}

      {onCall && call && minimized !== call.id && (
        <CallStage
          inquiry={onCall}
          ended={call.ended}
          properties={properties}
          onMinimize={() => setMinimized(call.id)}
        />
      )}
      {onCall && call && !call.ended && minimized === call.id && (
        <CallPill inquiry={onCall} onOpen={() => setMinimized("")} />
      )}

      <NewInquiryDialog
        open={composing}
        properties={properties}
        example={config?.example ?? ""}
        voice={config?.voice}
        talkFirst={talkFirst}
        busy={busy}
        error={composing ? error : ""}
        onClose={() => setComposing(false)}
        onSubmit={(input) => void submit(input)}
      />
    </div>
  );
}

export default App;
