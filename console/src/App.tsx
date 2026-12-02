import { useCallback, useEffect, useState } from "react";
import { request } from "./api";
import { DocumentList } from "./components/DocumentList";
import { InquiryDetail } from "./components/InquiryDetail";
import { InquiryList } from "./components/InquiryList";
import { NewInquiryDialog } from "./components/NewInquiryDialog";
import { StatusPage } from "./components/StatusPage";
import { StatusPill } from "./components/StatusPill";
import type { Config, Inquiry, Input, StatusReport } from "./types";
import { usePoll } from "./usePoll";

type View = "inbox" | "documents" | "status";

function App() {
  const [view, setView] = useState<View>("inbox");
  const [config, setConfig] = useState<Config | null>(null);
  const [rows, setRows] = useState<Inquiry[]>([]);
  const [loading, setLoading] = useState(true);
  const [report, setReport] = useState<StatusReport | null>(null);
  const [selected, setSelected] = useState("");
  const [filter, setFilter] = useState("all");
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
        request<Inquiry[]>("/api/inquiries"),
      ]);
      setConfig(c);
      setRows(items);
      setError("");
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);
  usePoll(refresh, 2000);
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
      setNotice(replay ? "Duplicate accepted: same inquiry, nothing re-sent." : "Inquiry received.");
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const properties = config?.properties ?? {};
  const current = rows.find((r) => r.id === selected) ?? rows[0];
  const environment = config?.emulators
    ? "Local emulators"
    : config?.profile === "gcp"
      ? "Google Cloud"
      : config
        ? "Local"
        : "";

  return (
    <>
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden="true">
            L
          </span>
          LeadPulse
          {environment && <span className="env">{environment}</span>}
        </div>
        <nav aria-label="Views">
          {(
            [
              ["inbox", "Inbox"],
              ["documents", "Documents"],
              ["status", "Status"],
            ] as [View, string][]
          ).map(([id, label]) => (
            <button
              key={id}
              className={view === id ? "active" : ""}
              aria-current={view === id ? "page" : undefined}
              onClick={() => setView(id)}
            >
              {label}
            </button>
          ))}
        </nav>
        <div className="topbar-end">
          <StatusPill report={report} onOpen={() => setView("status")} />
          <button className="primary" onClick={() => setComposing(true)} disabled={!config}>
            New inquiry
          </button>
        </div>
      </header>

      {(notice || (error && !composing)) && (
        <div className={"toast" + (error && !composing ? " toast-error" : "")} role="status">
          {error && !composing ? error : notice}
          <button className="ghost icon" aria-label="Dismiss" onClick={() => (setNotice(""), setError(""))}>
            ×
          </button>
        </div>
      )}

      <main>
        {view === "status" ? (
          <StatusPage report={report} />
        ) : view === "documents" ? (
          <DocumentList properties={properties} />
        ) : (
          <div className="inbox">
            <InquiryList
              rows={rows}
              loading={loading}
              selected={current?.id}
              properties={properties}
              filter={filter}
              onFilter={setFilter}
              onSelect={setSelected}
            />
            <InquiryDetail
              inquiry={current}
              properties={properties}
              busy={busy}
              onReplay={(input) => void submit(input, true)}
            />
          </div>
        )}
      </main>

      <NewInquiryDialog
        open={composing}
        properties={properties}
        example={config?.example ?? ""}
        busy={busy}
        error={composing ? error : ""}
        onClose={() => setComposing(false)}
        onSubmit={(input) => void submit(input)}
      />
    </>
  );
}

export default App;
