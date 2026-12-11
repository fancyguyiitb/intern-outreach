"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { ReactNode, useEffect, useRef } from "react";
import { api } from "@/lib/api";
import { ago, num } from "@/lib/format";
import ContactDrawer from "./ContactDrawer";
import { useLive, useUI } from "./Providers";

const NAV = [
  { href: "/", label: "Dashboard", icon: "▦", badge: null },
  { href: "/inbox/", label: "Needs reply", icon: "✉", badge: "needs_action" },
  { href: "/replies/", label: "All replies", icon: "↩", badge: "replied" },
  { href: "/contacts/", label: "Contacts", icon: "☰", badge: null },
  { href: "/campaigns/", label: "Send emails", icon: "➤", badge: null },
  { href: "/scheduled/", label: "Scheduled", icon: "◷", badge: "active_batches" },
] as const;

const TITLES: Record<string, string> = {
  "/": "Dashboard",
  "/inbox/": "Needs reply",
  "/replies/": "All replies",
  "/contacts/": "Contacts",
  "/campaigns/": "Send emails",
  "/scheduled/": "Scheduled batches",
};

const JOB_NAMES: Record<string, string> = { sync: "Syncing Gmail", analyze: "Analyzing replies", campaign: "Sending emails" };

export default function Shell({ children }: { children: ReactNode }) {
  const path = usePathname() || "/";
  const norm = path.endsWith("/") ? path : `${path}/`;
  const { stats, settings, job, connected } = useLive();
  const { toast, activityOpen, setActivityOpen } = useUI();

  const sync = async () => {
    try {
      await api("/api/sync", {});
      setActivityOpen(true);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">◆</div>
          <div>
            <div className="brand-name">Outreach</div>
            <div className="brand-sub">{settings?.gmail || "tracker"}</div>
          </div>
        </div>
        <nav>
          {NAV.map((n) => {
            const active = n.href === "/" ? norm === "/" : norm.startsWith(n.href);
            const count = n.badge && stats ? (stats as unknown as Record<string, number>)[n.badge] : 0;
            return (
              <Link key={n.href} href={n.href} className={active ? "active" : ""}>
                <span className="ico">{n.icon}</span>
                {n.label}
                {count ? <span className={`badge ${n.badge === "replied" ? "muted" : ""}`}>{num(count)}</span> : null}
              </Link>
            );
          })}
        </nav>
        <div className="sidebar-foot">
          <div className="small muted">
            <span style={{ color: connected ? "var(--good)" : "var(--bad)" }}>●</span>{" "}
            {connected ? "Live" : "Reconnecting to tracker…"}
          </div>
          {settings && (
            <div className="small muted">
              OpenAI: {settings.openai ? "on" : "off (set OPENAI_API_KEY)"}
            </div>
          )}
          <div className="muted small">
            Runs only on this computer.
            <br />
            Data: <code>data/outreach.db</code>
          </div>
        </div>
      </aside>

      <main>
        <header className="topbar">
          <div>
            <h1>{TITLES[norm] || "Outreach"}</h1>
            <div className="muted small">
              Gmail synced {ago(stats?.synced_at)}
              {stats?.oldest_message ? ` · mail since ${new Date(stats.oldest_message).toLocaleDateString()}` : ""}
            </div>
          </div>
          <div className="topbar-actions">
            {job?.running && (
              <div className="job-pill" onClick={() => setActivityOpen(true)} title="Show activity">
                <span className="spinner" />
                {JOB_NAMES[job.kind] || job.kind}…
              </div>
            )}
            <button className="btn" onClick={() => setActivityOpen(!activityOpen)}>
              Activity
            </button>
            <button className="btn primary" onClick={sync} disabled={!!job?.running}>
              ⟳ Sync Gmail
            </button>
          </div>
        </header>
        <section id="view">{children}</section>
      </main>

      {activityOpen && <Activity onClose={() => setActivityOpen(false)} />}
      <ContactDrawer />
    </div>
  );
}

function Activity({ onClose }: { onClose: () => void }) {
  const { job } = useLive();
  const { toast } = useUI();
  const ref = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  }, [job?.total_lines]);
  return (
    <div className="activity">
      <div className="activity-head">
        <strong>
          {job ? `${JOB_NAMES[job.kind] || job.kind} ${job.running ? "(running)" : job.error ? "(failed)" : "(done)"}` : "Activity"}
        </strong>
        <div className="btn-row">
          {job?.running && (
            <button
              className="btn small"
              onClick={() => api("/api/job/stop", {}).then(() => toast("Stopping after the current item…"))}
            >
              Stop
            </button>
          )}
          <button className="btn small ghost" onClick={onClose}>
            ✕
          </button>
        </div>
      </div>
      <pre className="log" ref={ref}>
        {job ? job.lines.slice(-1500).join("\n") || "Starting…" : "Nothing has run yet. Sync Gmail, analyze replies or send a campaign."}
      </pre>
    </div>
  );
}
