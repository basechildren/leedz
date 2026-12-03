import { useCallback, useEffect, useState } from "react";
import { request } from "./api";
import { DocumentList } from "./components/DocumentList";
import { InquiryDetail } from "./components/InquiryDetail";
import { InquiryList } from "./components/InquiryList";
import { LoadTestPage } from "./components/LoadTestPage";
import { NewInquiryDialog } from "./components/NewInquiryDialog";
import { PropertyProfiles } from "./components/PropertyProfiles";
import { StatusPage } from "./components/StatusPage";
import { StatusPill } from "./components/StatusPill";
import type { Config, Inquiry, Input, StatusReport } from "./types";
import { usePoll } from "./usePoll";

const views = [
  ["inbox", "Inbox"],
  ["properties", "Properties"],
  ["status", "Status"],
  ["load", "Load test"],
  ["documents", "Documents"],
] as const;
type View = (typeof views)[number][0];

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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [view]);

  const refresh = useCallback(async () => {
    try {
      const [c, items] = await Promise.all([
        request<Config>("/api/config"),
        request<Inquiry[]>(hideLoad ? "/api/inquiries?hide_load=true" : "/api/inquiries"),
      ]);
      setConfig(c);
      setRows(items);
      setError("");
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [hideLoad]);
  usePoll(refresh, 2000);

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
  usePoll(async () => {
    try {
      setReport(await request<StatusReport>("/api/status"));
    } catch {
      setReport(null);
    }
  }, 5000);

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
      setView("inbox");
      setNotice(replay ? "Same inquiry returned. Nothing was sent again." : "Inquiry received.");
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const properties = config?.properties ?? {};
  const current = rows.find((r) => r.id === selected) ?? rows[0];
  return (
    <>
      <header className="appbar">
        <div className="brand">
          <img src="/brand/logo-mark.png" alt="" width={41} height={28} />
          <span>LeadPulse</span>
        </div>
        <nav className="tabs" aria-label="Views">
          {views.map(([id, label]) => (
            <button
              key={id}
              className={view === id ? "tab active" : "tab"}
              aria-current={view === id ? "page" : undefined}
              onClick={() => {
                setProfileFromInquiry(false);
                setView(id);
              }}
            >
              {label}
            </button>
          ))}
        </nav>
        <div className="appbar-end">
          <StatusPill report={report} onOpen={() => setView("status")} />
          <button className="button primary" onClick={() => setComposing(true)} disabled={!config}>
            New inquiry
          </button>
        </div>
      </header>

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
        />
      </main>
      {view !== "inbox" && (
        <main className="page">
          {view === "status" ? (
            <StatusPage report={report} environment={environmentLabel(config)} />
          ) : view === "load" ? (
            <LoadTestPage config={config} report={report} />
          ) : view === "properties" ? (
            <PropertyProfiles
              properties={properties}
              property={property}
              onPropertyChange={setProperty}
              onBack={profileFromInquiry ? () => setView("inbox") : undefined}
            />
          ) : (
            <DocumentList properties={properties} />
          )}
        </main>
      )}

      <NewInquiryDialog
        open={composing}
        properties={properties}
        example={config?.example ?? ""}
        voice={config?.voice}
        busy={busy}
        error={composing ? error : ""}
        onClose={() => setComposing(false)}
        onSubmit={(input) => void submit(input)}
      />
    </>
  );
}

export default App;
