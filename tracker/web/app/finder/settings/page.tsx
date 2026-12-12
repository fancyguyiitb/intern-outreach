"use client";

import { useEffect, useState } from "react";
import { useUI } from "@/components/Providers";
import { api } from "@/lib/api";
import { SOURCE_NAMES, STAGE_NAMES, useFinder } from "@/lib/finder";

interface Profile {
  roles: string[]; keywords_include: string[]; keywords_exclude: string[]; employment: string[]; work_mode: string[];
  locations_ok: string[]; company_types: string[]; contact_targets: Record<string, string[]>; max_contacts_per_company: number;
  include_no_opening_companies: boolean; board_roles: string[]; company_name_exclude: string[]; buckets: string[];
  skills_profile: { skills?: string[]; summary?: string; suggested_roles?: string[] } | null;
}
type Settings = Record<string, unknown>;

const BUCKET_NAMES: Record<string, string> = {
  founder: "Founder / CEO", cto: "CTO / CPO", eng_head: "Head / VP / Director of Engineering", eng_manager: "Engineering manager",
  tech_lead: "Tech lead / staff engineer", recruiter: "HR / talent / recruiter",
};

const list = (s: string) => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);

export default function FinderSettings() {
  const { toast } = useUI();
  const { data: ov } = useFinder(10000);
  const [p, setP] = useState<Profile | null>(null);
  const [s, setS] = useState<Settings | null>(null);
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    api<Profile>("/api/enricher/profile").then(setP).catch((e: Error) => toast(e.message, true));
    api<Settings>("/api/enricher/settings").then(setS).catch((e: Error) => toast(e.message, true));
  }, [toast]);

  if (!p || !s) return <div className="empty">Loading…</div>;

  const setProfile = (k: keyof Profile, v: unknown) => { setP({ ...p, [k]: v } as Profile); setDirty(true); };
  const setSetting = (k: string, v: unknown) => { setS({ ...s, [k]: v }); setDirty(true); };

  const save = async () => {
    try {
      const { buckets, skills_profile, ...profile } = p; // eslint-disable-line @typescript-eslint/no-unused-vars
      await api("/api/enricher/profile", profile);
      await api("/api/enricher/settings", s);
      setDirty(false);
      toast(ov?.running ? "Saved. Running agents use the new values after the finder restarts (Stop, then Start)." : "Saved.");
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const move = (type: string, i: number, d: number) => {
    const arr = [...(p.contact_targets[type] || [])];
    const j = i + d;
    if (j < 0 || j >= arr.length) return;
    [arr[i], arr[j]] = [arr[j], arr[i]];
    setProfile("contact_targets", { ...p.contact_targets, [type]: arr });
  };
  const toggleBucket = (type: string, b: string) => {
    const arr = p.contact_targets[type] || [];
    setProfile("contact_targets", { ...p.contact_targets, [type]: arr.includes(b) ? arr.filter((x) => x !== b) : [...arr, b] });
  };
  const num = (k: string) => (s[k] as number) ?? 0;
  const listSetting = (k: string) => (s[k] as string[]) || [];
  const toggleIn = (k: string, v: string) => {
    const arr = listSetting(k);
    setSetting(k, arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);
  };

  // plain render helpers (not components): a component defined here would remount on every keystroke
  const area = (k: keyof Profile, label: string, rows = 2) => (
    <label className="small">
      <div className="muted" style={{ marginBottom: 4 }}>{label}</div>
      <textarea key={k} rows={rows} defaultValue={((p[k] as string[]) || []).join(", ")} onBlur={(e) => setProfile(k, list(e.target.value))} style={{ width: "100%" }} />
    </label>
  );
  const numField = (k: string, label: string, help?: string, step = 1) => (
    <label key={k} className="small">
      <div className="muted" style={{ marginBottom: 4 }}>{label}</div>
      <input type="number" step={step} value={num(k)} onChange={(e) => setSetting(k, Number(e.target.value))} style={{ width: "100%" }} />
      {help && <div className="muted" style={{ marginTop: 2 }}>{help}</div>}
    </label>
  );

  return (
    <div className="grid">
      <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <h2>Finder settings</h2>
          <div className="sub" style={{ marginBottom: 0 }}>Saved to <code>data/enricher/profile.yaml</code> and <code>settings.local.yaml</code>. A running finder picks them up after a restart.</div>
        </div>
        <button className="btn primary" disabled={!dirty} onClick={save}>Save</button>
      </div>

      <div className="grid" style={{ gridTemplateColumns: "1fr 1fr", alignItems: "start" }}>
        <div className="card grid">
          <h2>What you are looking for</h2>
          {area("roles", "Roles")}
          {area("keywords_include", "Keywords to match")}
          {area("keywords_exclude", "Keywords to avoid")}
          {area("board_roles", "Internshala / Naukri search slugs")}
          {area("company_name_exclude", "Skip companies whose name contains")}
          <label className="small"><input type="checkbox" checked={p.include_no_opening_companies} onChange={(e) => setProfile("include_no_opening_companies", e.target.checked)} /> Include companies with no posted internship</label>
          {p.skills_profile ? (
            <div className="small muted">Skills profile from your resume: {(p.skills_profile.skills || []).slice(0, 12).join(", ")}…</div>
          ) : (
            <div className="warnbox">No skills profile yet: run <strong>Build skills profile from resume.pdf</strong> on the Find contacts page.</div>
          )}
        </div>

        <div className="card grid">
          <h2>Who to contact</h2>
          <label className="small" style={{ maxWidth: 240 }}>
            <div className="muted" style={{ marginBottom: 4 }}>People per company (max)</div>
            <input type="number" min={1} max={50} value={p.max_contacts_per_company} onChange={(e) => setProfile("max_contacts_per_company", Number(e.target.value))} />
          </label>
          {(["startup", "scaleup", "established"] as const).map((t) => (
            <div key={t}>
              <div className="small" style={{ fontWeight: 600, marginBottom: 6, textTransform: "capitalize" }}>{t}: in order of preference</div>
              {(p.contact_targets[t] || []).map((b, i) => (
                <div key={b} className="btn-row" style={{ marginBottom: 4 }}>
                  <span className="chip" style={{ minWidth: 230 }}>{i + 1}. {BUCKET_NAMES[b] || b}</span>
                  <button className="btn small ghost" onClick={() => move(t, i, -1)} disabled={i === 0}>↑</button>
                  <button className="btn small ghost" onClick={() => move(t, i, 1)} disabled={i === (p.contact_targets[t] || []).length - 1}>↓</button>
                  <button className="btn small ghost" onClick={() => toggleBucket(t, b)}>✕</button>
                </div>
              ))}
              <div className="btn-row">
                {p.buckets.filter((b) => !(p.contact_targets[t] || []).includes(b)).map((b) => (
                  <button key={b} className="btn small" onClick={() => toggleBucket(t, b)}>+ {BUCKET_NAMES[b] || b}</button>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="grid" style={{ gridTemplateColumns: "1fr 1fr", alignItems: "start" }}>
        <div className="card grid">
          <h2>Budgets and search</h2>
          <div className="form-grid">
            {numField("budgets.openai_monthly_usd", "OpenAI $ per month", "Hard cap; AI steps pause when reached.", 1)}
            {numField("search.max_queries_per_day", "DuckDuckGo searches per day", "Our own politeness cap.")}
            {numField("search.queries_per_company", "Searches per company")}
            {numField("search.brave_daily_max", "Brave searches per day", "Only if BRAVE_API_KEY is set.")}
            {numField("budgets.brave_monthly_queries", "Brave searches per month", "≤ 1,000 stays inside the free credit.")}
            {numField("people.max_pages_per_company", "Pages read per company")}
          </div>
          <label className="small">
            <div className="muted" style={{ marginBottom: 4 }}>Web search</div>
            <select value={String(s["search.provider"])} onChange={(e) => setSetting("search.provider", e.target.value)}>
              <option value="ddg">DuckDuckGo (+ Brave fallback if a key is set)</option>
              <option value="brave">Brave only</option>
              <option value="none">Off</option>
            </select>
          </label>
        </div>

        <div className="card grid">
          <h2>Proof and sources</h2>
          <div className="form-grid">
            {numField("proof.min_examples", "Examples needed to prove a format", "L3 needs at least this many agreeing named addresses.")}
            {numField("export.csv_every_min", "Rewrite the CSVs every (min)")}
          </div>
          <label className="small"><input type="checkbox" checked={!!s["proof.canary"]} onChange={(e) => setSetting("proof.canary", e.target.checked)} /> Canary per domain (send one first, the rest after it is delivered)</label>
          <label className="small">
            <div className="muted" style={{ marginBottom: 4 }}>SMTP checks</div>
            <select value={String(s["smtp.mode"])} onChange={(e) => setSetting("smtp.mode", e.target.value)}>
              <option value="auto">Automatic (only where port 25 works)</option>
              <option value="no_smtp">Never</option>
              <option value="smtp">Always try</option>
            </select>
          </label>
          <div className="small" style={{ fontWeight: 600 }}>Sources</div>
          <div className="btn-row">
            {Object.keys(SOURCE_NAMES).filter((k) => k !== "seed_csv").map((k) => (
              <label key={k} className="small" style={{ marginRight: 10 }}>
                <input type="checkbox" checked={listSetting("agents.sources").includes(k) && (!["internshala", "naukri"].includes(k) || listSetting("jobboards.enabled").includes(k))}
                  onChange={() => { toggleIn("agents.sources", k); if (["internshala", "naukri"].includes(k)) toggleIn("jobboards.enabled", k); }} /> {SOURCE_NAMES[k]}
              </label>
            ))}
          </div>
          <label className="small"><input type="checkbox" checked={!!s["ui.autostart_pipeline"]} onChange={(e) => setSetting("ui.autostart_pipeline", e.target.checked)} /> Start the finder automatically when this app starts</label>
        </div>
      </div>

      <div className="card">
        <h2>Workers per stage</h2>
        <div className="sub">Parallel workers inside each stage&apos;s agent. Web search stays at 1 (it is rate-limited anyway); 0 turns a stage off.</div>
        <div className="form-grid">
          {Object.keys(STAGE_NAMES).map((st) => numField(`concurrency.${st}`, STAGE_NAMES[st]))}
        </div>
      </div>
    </div>
  );
}
