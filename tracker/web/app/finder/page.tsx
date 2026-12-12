"use client";

import Link from "next/link";
import { useState } from "react";
import { useUI } from "@/components/Providers";
import { api } from "@/lib/api";
import { agentLabel, LEVELS, SOURCE_NAMES, STAGE_NAMES, useFinder } from "@/lib/finder";
import { ago, num } from "@/lib/format";

/** The contact finder's control room: start/stop, agents, queues, sources, budget, one-click actions. */
export default function Finder() {
  const { data: ov, error, reload } = useFinder(3000);
  const { toast, confirm, setActivityOpen } = useUI();
  const [busy, setBusy] = useState(false);

  const post = async (path: string, body: unknown, msg?: string) => {
    setBusy(true);
    try {
      await api(path, body);
      if (msg) toast(msg);
      reload();
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };

  const start = () => post("/api/enricher/start", {}, "Starting the finder: agents come up in a few seconds");
  const stop = async () => {
    if (await confirm({ title: "Stop the finder?", body: <p>Every agent finishes its current job and exits (a few seconds). Nothing is lost: unfinished work resumes on the next start.</p>, ok: "Stop" }))
      post("/api/enricher/stop", {}, "Stopping…");
  };
  const action = async (name: string, label: string) => {
    try {
      await api("/api/enricher/action", { name });
      setActivityOpen(true);
      toast(`${label}: running (see Activity)`);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  if (error && !ov) return <div className="errbox">Could not reach the finder: {error}</div>;
  if (!ov) return <div className="empty">Loading…</div>;

  const running = ov.running;
  const lv = ov.levels || {};
  const proven = ["L1", "L2", "L3", "L4"].reduce((a, k) => a + (lv[k] || 0), 0);
  const parked = (lv.L5 || 0) + (lv.L6 || 0);
  const b = ov.budget;
  const comp = ov.companies || {};
  const companiesTotal = Object.values(comp).reduce((a, n) => a + n, 0);
  const people = ov.people || {};
  const sheet = ov.sheet;

  return (
    <div className="grid">
      {/* ------------------------------------------------------------ control */}
      <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
        <div>
          <h2 style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span style={{ color: running ? "var(--good)" : "var(--text-3)" }}>●</span>
            Contact finder {running ? (ov.stopping ? "is stopping…" : "is running") : "is stopped"}
          </h2>
          <div className="sub" style={{ marginBottom: 0 }}>
            {running
              ? <>{(ov.agents || []).filter((a) => a.alive).length} agents alive · heartbeat {ago(ov.supervisor_heartbeat)} · keeps running if you close this window</>
              : ov.db ? <>Last stopped {ago(ov.supervisor_heartbeat) || "—"}. Unfinished work resumes when you start it.</> : <>Not started yet. Start it to import your contacts sheet and begin.</>}
          </div>
        </div>
        <div className="btn-row">
          {running ? (
            <>
              {ov.paused_all ? (
                <button className="btn" disabled={busy} onClick={() => post("/api/enricher/pause", { stage: "all", paused: false }, "Resumed")}>▶ Resume all</button>
              ) : (
                <button className="btn" disabled={busy} onClick={() => post("/api/enricher/pause", { stage: "all", paused: true }, "Paused: agents stop taking new work")}>❚❚ Pause all</button>
              )}
              <button className="btn danger" disabled={busy || ov.stopping} onClick={stop}>■ Stop</button>
            </>
          ) : (
            <button className="btn primary" disabled={busy} onClick={start}>▶ Start finder</button>
          )}
        </div>
      </div>

      {ov.paused_all && <div className="warnbox">All stages are paused: running agents take no new work until you resume.</div>}
      {ov.budget_note && <div className="warnbox">Budget cap reached earlier: {ov.budget_note}. AI steps wait until the cap allows.</div>}
      {ov.search_paused_until && new Date(ov.search_paused_until) > new Date() && (
        <div className="warnbox">Web search is paused until {new Date(ov.search_paused_until).toLocaleString()} (blocked or daily cap).</div>
      )}

      {/* ------------------------------------------------------------ tiles */}
      <div className="tiles" style={{ marginBottom: 0 }}>
        <Link className="tile" href="/finder/contacts/?view=verified">
          <div className="label">Verified contacts</div>
          <div className="value">{num(proven)}</div>
          <div className="foot">L1–L4 · {num(sheet?.rows || 0)} rows in the sheet</div>
        </Link>
        <Link className="tile" href="/finder/contacts/?view=waiting">
          <div className="label">Waiting for canary</div>
          <div className="value">{num(sheet?.status?.wait_canary || 0)}</div>
          <div className="foot">sent after the domain's first email is delivered</div>
        </Link>
        <Link className="tile" href="/finder/contacts/?view=parked">
          <div className="label">Parked (not provable yet)</div>
          <div className="value">{num(parked)}</div>
          <div className="foot">never sent</div>
        </Link>
        <div className="tile">
          <div className="label">Companies</div>
          <div className="value">{num(companiesTotal)}</div>
          <div className="foot">{num(comp.classified || 0)} classified · {num(comp.new || 0)} waiting · {num(comp.rejected || 0)} rejected</div>
        </div>
        <div className="tile">
          <div className="label">People</div>
          <div className="value">{num(Object.values(people).reduce((a, n) => a + n, 0))}</div>
          <div className="foot">{num(people.sheet || 0)} from your sheet · {num((people.site || 0) + (people.search || 0))} found online</div>
        </div>
        {b && (
          <div className="tile">
            <div className="label">OpenAI this month</div>
            <div className="value">${b.openai_month.toFixed(2)}</div>
            <div className="foot">of ${b.openai_cap.toFixed(0)} · today ${b.openai_today.toFixed(2)}</div>
          </div>
        )}
      </div>

      <div className="grid" style={{ gridTemplateColumns: "minmax(420px, 1.3fr) minmax(320px, 1fr)", alignItems: "start" }}>
        {/* ------------------------------------------------------------ stages */}
        <div className="card">
          <h2>Pipeline stages</h2>
          <div className="sub">Each stage is its own agent process. Pause one to stop it taking new work; the rest keep going.</div>
          <div className="table-wrap" style={{ boxShadow: "none" }}>
            <table>
              <thead>
                <tr><th>Stage</th><th className="tnum">Queued</th><th className="tnum">Running</th><th className="tnum">Retry</th><th className="tnum">Done</th><th className="tnum">Failed</th><th className="tnum">Last hour</th><th></th></tr>
              </thead>
              <tbody>
                {(ov.stages || []).map((s) => (
                  <tr key={s.stage} style={{ cursor: "default" }}>
                    <td>{STAGE_NAMES[s.stage] || s.stage}{s.paused && <span className="chip" style={{ marginLeft: 6, color: "var(--warn)" }}>paused</span>}</td>
                    <td className="tnum">{num(s.queued || 0)}</td>
                    <td className="tnum">{num(s.running || 0)}</td>
                    <td className="tnum">{num(s.failed || 0)}</td>
                    <td className="tnum">{num(s.done || 0)}</td>
                    <td className="tnum" style={{ color: s.dead ? "var(--bad)" : undefined }}>{num(s.dead || 0)}</td>
                    <td className="tnum">{num(s.done_1h)}</td>
                    <td>
                      {s.stage !== "discover" && (
                        <button className="btn small ghost" disabled={!ov.db} onClick={() => post("/api/enricher/pause", { stage: s.stage, paused: !s.paused }, s.paused ? "Resumed" : "Paused")}>
                          {s.paused ? "Resume" : "Pause"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="grid">
          {/* ------------------------------------------------------------ proof + budget */}
          <div className="card">
            <h2>Proof levels</h2>
            <div className="sub">Only L1–L4 reach the verified sheet. Port 25 is <strong style={{ color: ov.port25 === "open" ? "var(--good)" : "var(--warn)" }}>{ov.port25 || "unknown"}</strong> on this network{ov.port25 !== "open" ? " (no SMTP checks here; L4 needs a network that allows port 25)" : ""}.</div>
            <div className="btn-row">
              {Object.entries(LEVELS).map(([k, v]) => (
                <span key={k} className="chip" title={v.tip} style={v.ok ? { background: "var(--good-soft)", color: "var(--good)" } : undefined}>
                  {v.label}: {num(lv[k] || 0)}
                </span>
              ))}
            </div>
            {b && (
              <div className="kv" style={{ marginTop: 14 }}>
                <div className="k">Web search today</div><div>{num(b.ddg_today)} of {num(b.ddg_cap)} (DuckDuckGo)</div>
                <div className="k">Brave this month</div><div>{b.brave_key ? `${num(b.brave_month)} of ${num(b.brave_cap)} (free credit)` : "off (no BRAVE_API_KEY)"}</div>
                <div className="k">CSVs written</div><div>{ago(ov.last_csv) || "never"} · <code>{sheet?.path}</code></div>
              </div>
            )}
          </div>

          {/* ------------------------------------------------------------ AI models */}
          <div className="card">
            <h2>AI models</h2>
            <div className="sub">Tried in this order. If one times out, runs out of credit or hits the budget, the next one answers.</div>
            {(ov.llm || []).map((m, i) => (
              <div key={m.name} className="kv" style={{ gridTemplateColumns: "26px 1fr auto", alignItems: "center", marginBottom: 6 }}>
                <span className="muted">{i + 1}.</span>
                <div>
                  <strong>{m.name}</strong> <span className="muted small">{m.model}{m.free ? " · free" : ""}</span>
                  {m.down_until && <div className="small" style={{ color: "var(--warn)" }}>down until {new Date(m.down_until).toLocaleTimeString()}: {(m.down_reason || "").slice(0, 90)}</div>}
                  {!m.enabled && <div className="small muted">off (no API key)</div>}
                </div>
                <span className="small muted">{num(m.calls_today)} calls today</span>
              </div>
            ))}
          </div>

          {/* ------------------------------------------------------------ actions */}
          <div className="card">
            <h2>Actions</h2>
            <div className="sub">One-off jobs; their output appears in Activity.</div>
            <div className="btn-row">
              {Object.entries(ov.actions || {}).map(([k, label]) => (
                <button key={k} className="btn small" onClick={() => action(k, label)}>{label}</button>
              ))}
            </div>
          </div>
        </div>
      </div>

      {/* ------------------------------------------------------------ sources */}
      <div className="card">
        <h2>Sources</h2>
        <div className="sub">Each source runs on its own schedule. "Run now" queues it; it starts within seconds while the finder runs.</div>
        <div className="table-wrap" style={{ boxShadow: "none" }}>
          <table>
            <thead><tr><th>Source</th><th>Last run</th><th className="tnum">Items</th><th>State</th><th></th></tr></thead>
            <tbody>
              {(ov.sources || []).map((s) => (
                <tr key={s.name} style={{ cursor: "default" }}>
                  <td>{SOURCE_NAMES[s.name] || s.name}</td>
                  <td>{s.last_run ? ago(s.last_run) : "never"}</td>
                  <td className="tnum">{s.items ?? "–"}</td>
                  <td>
                    {!s.enabled ? <span className="muted">off</span>
                      : s.paused_until && new Date(s.paused_until) > new Date() ? <span style={{ color: "var(--warn)" }}>paused until {new Date(s.paused_until).toLocaleString()}</span>
                      : <span style={{ color: "var(--good)" }}>on</span>}
                  </td>
                  <td><button className="btn small ghost" disabled={!ov.db || !s.enabled} onClick={() => post("/api/enricher/discover", { source: s.name }, `${SOURCE_NAMES[s.name] || s.name} queued`)}>Run now</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* ------------------------------------------------------------ agents */}
      <div className="card">
        <h2>Agents</h2>
        <div className="sub">One process each, restarted automatically if one crashes or stops reporting.</div>
        <div className="table-wrap" style={{ boxShadow: "none" }}>
          <table>
            <thead><tr><th>Agent</th><th>Status</th><th className="tnum">Jobs done</th><th className="tnum">Errors</th><th className="tnum">Restarts</th><th>Last error</th></tr></thead>
            <tbody>
              {(ov.agents || []).length === 0 && <tr><td colSpan={6} className="empty">No agents yet: start the finder.</td></tr>}
              {(ov.agents || []).map((a) => (
                <tr key={a.name} style={{ cursor: "default" }}>
                  <td>{agentLabel(a.name)}</td>
                  <td><span style={{ color: a.alive ? "var(--good)" : "var(--text-3)" }}>●</span> {a.alive ? `running · ${a.beat_s}s ago` : a.status}</td>
                  <td className="tnum">{num(a.done)}</td>
                  <td className="tnum" style={{ color: a.errors ? "var(--bad)" : undefined }}>{num(a.errors)}</td>
                  <td className="tnum">{num(a.restarts)}</td>
                  <td className="small muted" style={{ maxWidth: 380 }}>{a.last_error || ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {(ov.errors || []).length > 0 && (
        <div className="card">
          <h2>Recent failures</h2>
          <div className="sub">Jobs retry by themselves with backoff; "failed" ones gave up after 5 tries (use Retry failed jobs).</div>
          <pre className="log" style={{ maxHeight: 260 }}>
            {(ov.errors || []).map((e) => `#${e.id} ${STAGE_NAMES[e.stage] || e.stage} ${e.entity_type}:${e.entity_id} [${e.status} ×${e.attempts}] ${(e.last_error || "").split("\n")[0]}`).join("\n")}
          </pre>
        </div>
      )}
    </div>
  );
}
