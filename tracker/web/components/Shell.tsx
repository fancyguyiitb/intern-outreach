"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { ReactNode, useEffect, useRef } from "react";
import { api } from "@/lib/api";
import { useFinder } from "@/lib/finder";
import { ago, num } from "@/lib/format";
import ContactDrawer from "./ContactDrawer";
import { useLive, useUI } from "./Providers";

const NAV = [
  { href: "/", label: "Dashboard", icon: "▦", badge: null, section: "Outreach" },
  { href: "/inbox/", label: "Needs reply", icon: "✉", badge: "needs_action" },
  { href: "/replies/", label: "All replies", icon: "↩", badge: "replied" },
  { href: "/contacts/", label: "Contacts", icon: "☰", badge: null },
  { href: "/campaigns/", label: "Send emails", icon: "➤", badge: null },
  { href: "/scheduled/", label: "Scheduled", icon: "◷", badge: "active_batches" },
  { href: "/finder/", label: "Find contacts", icon: "⌕", badge: null, section: "Contact finder", exact: true },
  { href: "/finder/contacts/", label: "Found contacts", icon: "✓", badge: null },
  { href: "/finder/settings/", label: "Finder settings", icon: "⚙", badge: null },
] as { href: string; label: string; icon: string; badge: string | null; section?: string; exact?: boolean }[];

const TITLES: Record<string, string> = {
  "/": "Dashboard",
  "/inbox/": "Needs reply",
  "/replies/": "All replies",
  "/contacts/": "Contacts",
  "/campaigns/": "Send emails",
  "/scheduled/": "Scheduled batches",
  "/finder/": "Find contacts",
  "/finder/contacts/": "Found contacts",
  "/finder/settings/": "Finder settings",
};

const JOB_NAMES: Record<string, string> = {
  sync: "Syncing Gmail", analyze: "Analyzing replies", campaign: "Sending emails",
  "finder:export": "Writing finder CSVs", "finder:revalidate": "Re-checking people", "finder:retry_dead": "Retrying failed finder jobs",
  "finder:preflight": "Port-25 test", "finder:profile_build": "Building skills profile", "finder:feedback": "Pulling bounces into the finder",
};

export default function Shell({ children }: { children: ReactNode }) {
  const path = usePathname() || "/";
  const norm = path.endsWith("/") ? path : `${path}/`;
  const { stats, settings, job, connected } = useLive();
  const { toast, activityOpen, setActivityOpen } = useUI();
  const { data: finder, reload: reloadFinder } = useFinder(6000);
  const finderToggle = async () => {
    try {
      await api(finder?.running ? "/api/enricher/stop" : "/api/enricher/start", {});
      toast(finder?.running ? "Stopping the contact finder…" : "Starting the contact finder…");
      setTimeout(reloadFinder, 1500);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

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
            <div className="brand-sub">{settings?.gmail || "find · send · track"}</div>
          </div>
        </div>
        <nav>
          {NAV.map((n) => {
            const active = n.href === "/" || n.exact ? norm === n.href : norm.startsWith(n.href);
            const count = n.badge && stats ? (stats as unknown as Record<string, number>)[n.badge] : 0;
            return (
              <div key={n.href}>
                {n.section && <div className="nav-section">{n.section}</div>}
              <Link href={n.href} className={active ? "active" : ""}>
                <span className="ico">{n.icon}</span>
                {n.label}
                {count ? <span className={`badge ${n.badge === "replied" ? "muted" : ""}`}>{num(count)}</span> : null}
                {n.href === "/finder/" && <span className="badge" style={{ background: finder?.running ? "var(--good)" : "var(--text-3)" }}>{finder?.running ? "on" : "off"}</span>}
              </Link>
              </div>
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
            Data: <code>data/outreach.db</code>, <code>data/enricher/</code>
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
            {finder && (
              <button className="btn" onClick={finderToggle} disabled={!!finder.stopping} title={finder.running ? "Stop the contact finder" : "Start the contact finder"}>
                <span style={{ color: finder.running ? "var(--good)" : "var(--text-3)" }}>●</span> Finder {finder.stopping ? "stopping…" : finder.running ? "on · Stop" : "off · Start"}
              </button>
            )}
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
