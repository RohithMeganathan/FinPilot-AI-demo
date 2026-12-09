import { FormEvent, useEffect, useState } from "react";
import { api, getTenant, ROLE, SECURE_MODE, setTenant, store, USER, validTenant } from "./api";
import { ApprovalsPage, ChatPage, DocumentsPage, LlmOpsPage, OverviewPage } from "./pages";
import { Icon } from "./ui";

const TABS = [
  { id: "overview", label: "Overview", icon: "home" },
  { id: "chat", label: "Ask FinPilot", icon: "chat" },
  { id: "documents", label: "Documents", icon: "file" },
  { id: "approvals", label: "Approvals", icon: "check" },
  { id: "llmops", label: "LLMOps", icon: "activity" },
] as const;
type Tab = (typeof TABS)[number]["id"];

const fromHash = (): Tab => {
  const id = window.location.hash.replace("#/", "").split("?")[0];
  return (TABS.find((t) => t.id === id)?.id ?? "overview") as Tab;
};

type Conn = "checking" | "online" | "offline";

export default function App() {
  const [tab, setTab] = useState<Tab>(fromHash);
  const [conn, setConn] = useState<Conn>("checking");
  const [model, setModel] = useState("");
  const [dark, setDark] = useState<boolean>(() => {
    const saved = store.get("fp.theme");
    return saved ? saved === "dark" : window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;
  });
  const [ws, setWs] = useState(getTenant());
  const [editWs, setEditWs] = useState(false);
  const [wsDraft, setWsDraft] = useState(ws);
  const [version, setVersion] = useState(0); // bump to remount pages after a workspace change

  useEffect(() => {
    const onHash = () => setTab(fromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    store.set("fp.theme", dark ? "dark" : "light");
  }, [dark]);

  useEffect(() => {
    let live = true;
    const ping = () => api.health()
      .then((h) => { if (live) { setConn("online"); setModel(`${h.provider}${h.chat_model ? ` · ${h.chat_model}` : ""}`); } })
      .catch(() => { if (live) setConn("offline"); });
    ping();
    const t = window.setInterval(ping, 20000);
    return () => { live = false; window.clearInterval(t); };
  }, []);

  useEffect(() => { document.title = `${TABS.find((t) => t.id === tab)?.label} · FinPilot AI`; }, [tab]);

  const go = (route: string) => { window.location.hash = `#/${route}`; };
  const current = TABS.find((t) => t.id === tab)!;
  const wsError = editWs && !validTenant(wsDraft) ? "Use letters, numbers, - or _ (max 40)." : "";

  function saveWs(e: FormEvent) {
    e.preventDefault();
    if (!validTenant(wsDraft)) return;
    setTenant(wsDraft); setWs(wsDraft); setEditWs(false); setVersion((v) => v + 1);
  }

  return (
    <div className="shell">
      <a href="#main" className="skip" onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>Skip to content</a>
      <aside className="sidebar">
        <div className="brand"><span className="logo" aria-hidden="true">F</span> FinPilot AI</div>
        <nav aria-label="Main" className="nav-list">
          {TABS.map((t) => (
            <a key={t.id} href={`#/${t.id}`} className={tab === t.id ? "nav active" : "nav"} aria-current={tab === t.id ? "page" : undefined}>
              <Icon name={t.icon} /> <span>{t.label}</span>
            </a>
          ))}
        </nav>
        <div className="rail-foot">
          <div className="ws">
            <span className="small muted">Workspace</span>
            {editWs ? (
              <form onSubmit={saveWs} className="ws-form">
                <label htmlFor="ws" className="sr-only">Workspace name</label>
                <input id="ws" value={wsDraft} onChange={(e) => setWsDraft(e.target.value)} aria-invalid={Boolean(wsError)} aria-describedby={wsError ? "ws-err" : undefined} />
                {wsError && <span id="ws-err" className="small bad-text" role="alert">{wsError}</span>}
                <div className="row"><button className="primary" type="submit" disabled={Boolean(wsError)}>Switch</button><button type="button" onClick={() => { setEditWs(false); setWsDraft(ws); }}>Cancel</button></div>
              </form>
            ) : (
              <button className="ws-btn" onClick={() => { setWsDraft(ws); setEditWs(true); }} aria-label={`Workspace ${ws}. Change workspace`}><strong>{ws}</strong> <Icon name="plus" /></button>
            )}
            {SECURE_MODE && <span className="small muted">Tenant comes from your sign-in token.</span>}
          </div>
          <div className="user"><span className="avatar" aria-hidden="true">{USER[0].toUpperCase()}</span><span><strong className="small">{USER}</strong><br /><span className="small muted">{ROLE}</span></span></div>
        </div>
      </aside>

      <div className="main-col">
        <header className="topbar">
          <nav aria-label="Breadcrumb" className="crumb">FinPilot <span aria-hidden="true">/</span> <span aria-current="page">{current.label}</span></nav>
          <div className="row">
            <span className={`conn ${conn}`} role="status">
              <span aria-hidden="true">{conn === "online" ? "●" : conn === "offline" ? "✕" : "○"}</span>{" "}
              {conn === "online" ? `AI service online${model ? ` · ${model}` : ""}` : conn === "offline" ? "AI service offline" : "Checking..."}
            </span>
            <button className="icon-btn" onClick={() => setDark(!dark)} aria-pressed={dark} aria-label="Dark mode"><Icon name={dark ? "sun" : "moon"} /></button>
          </div>
        </header>
        <main id="main" tabIndex={-1} className="content" key={`${tab}-${version}-${ws}`}>
          {conn === "offline" && (
            <div className="notice error" role="alert">
              The AI service is not reachable. Start it with <code>scripts\run-dev.ps1</code> and make sure Ollama is running, then refresh.
            </div>
          )}
          {tab === "overview" && <OverviewPage go={go} />}
          {tab === "chat" && <ChatPage />}
          {tab === "documents" && <DocumentsPage />}
          {tab === "approvals" && <ApprovalsPage />}
          {tab === "llmops" && <LlmOpsPage />}
        </main>
      </div>
    </div>
  );
}
