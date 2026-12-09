"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useLive, useUI } from "./Providers";

const SHOWN = 1500; // lines drawn; more makes the page sluggish on long runs

const PHASE: Record<string, string> = {
  starting: "Preparing",
  connecting: "Connecting to Gmail",
  writing: "Writing emails with AI",
  sending: "Sending",
  waiting: "Pausing between emails",
  done: "Finished",
  stopped: "Stopped",
  failed: "Failed",
};

function dur(sec: number): string {
  if (!isFinite(sec) || sec < 0) return "–";
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return m ? `${m}m ${s.toString().padStart(2, "0")}s` : `${s}s`;
}

function lineClass(l: string): string {
  if (l.includes("[ERROR]")) return "log-err";
  if (l.includes("[WARN]")) return "log-warn";
  if (/\] \[\d+\/\d+\]/.test(l) || /^\S+\s+\[\d+\/\d+\]/.test(l)) return "log-head";
  if (/Sent in|OK \(dry run|Status ->|Finished/.test(l)) return "log-ok";
  return "";
}

/** Live view of the current (or last) campaign: progress, counters and the full step-by-step log. */
export default function CampaignLog() {
  const { job } = useLive();
  const { toast } = useUI();
  const [now, setNow] = useState(Date.now());
  const [follow, setFollow] = useState(true);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!job?.running) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [job?.running]);

  useEffect(() => {
    if (follow && ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  }, [job?.total_lines, follow]);

  if (!job || job.kind !== "campaign") {
    return (
      <div className="card">
        <h2>Send log</h2>
        <div className="sub" style={{ marginBottom: 0 }}>
          Start a campaign (a dry run is fine) and every step shows up here live: which row is being written and
          sent, the subject, Gmail’s answer, sheet updates, pauses and errors.
        </div>
      </div>
    );
  }

  const p = job.progress || {};
  const total = p.total ?? 0;
  const done = p.done ?? 0;
  const pct = total ? (100 * done) / total : 0;
  const written = total ? (100 * (p.written ?? 0)) / total : 0;
  const elapsed = (now - new Date(job.started).getTime()) / 1000;
  const eta = done && job.running ? (elapsed / done) * (total - done) : NaN;
  const phase = job.running ? (job.stop_requested ? "Stopping after this email" : PHASE[p.phase || "starting"]) : job.error ? "Failed" : PHASE[p.phase || "done"] || "Finished";
  const tone = !job.running && (job.error || p.phase === "failed") ? "var(--bad)" : job.running ? "var(--accent)" : "var(--good)";

  return (
    <div className="card">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
        <div>
          <h2 style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {job.running && <span className="spinner" style={{ color: tone }} />}
            Send log <span className="chip" style={{ color: tone }}>{phase}</span>
          </h2>
          <div className="small muted">
            Started {new Date(job.started).toLocaleTimeString()}
            {job.running ? ` · running ${dur(elapsed)}` : ""}
            {job.running && done > 0 ? ` · about ${dur(eta)} left` : ""}
          </div>
        </div>
        <div className="btn-row">
          <button className="btn small" onClick={() => navigator.clipboard.writeText(job.lines.join("\n")).then(() => toast("Log copied"))}>
            Copy log
          </button>
          {job.running && (
            <button
              className="btn small danger"
              disabled={job.stop_requested}
              onClick={() => api("/api/job/stop", {}).then(() => toast("Stopping after the current email…"))}
            >
              Stop
            </button>
          )}
        </div>
      </div>

      <div className="progress" title={`${done} of ${total} processed, ${p.written ?? 0} written`}>
        <div className="progress-written" style={{ width: `${written}%` }} />
        <div className="progress-done" style={{ width: `${pct}%`, background: tone }} />
      </div>

      <div className="counters">
        <div><span className="n">{done}/{total}</span><span>processed</span></div>
        <div><span className="n" style={{ color: "var(--good)" }}>{p.sent ?? 0}</span><span>sent</span></div>
        <div><span className="n" style={{ color: (p.failed ?? 0) ? "var(--bad)" : undefined }}>{p.failed ?? 0}</span><span>failed</span></div>
        <div><span className="n">{Math.max(0, total - done)}</span><span>remaining</span></div>
        <div><span className="n">{p.written ?? 0}</span><span>emails written</span></div>
      </div>

      {job.running && p.current && (
        <div className="next" style={{ marginBottom: 10 }}>
          <strong>Now:</strong> sheet row {p.current.row} · {p.current.company} · {p.current.email} · style {p.current.variant}
        </div>
      )}

      <div
        className="log log-live"
        ref={ref}
        onScroll={(e) => {
          const el = e.currentTarget;
          setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
        }}
      >
        {job.lines.length > SHOWN && <div className="muted">… {job.total_lines - SHOWN} earlier lines hidden (Copy log has more)</div>}
        {job.lines.slice(-SHOWN).map((l, i) => (
          <div key={job.total_lines - Math.min(SHOWN, job.lines.length) + i} className={lineClass(l)}>{l}</div>
        ))}
      </div>
      {!follow && (
        <button className="btn small ghost" onClick={() => setFollow(true)} style={{ marginTop: 6 }}>
          ↓ Jump to latest
        </button>
      )}
      {job.error && <div className="errbox" style={{ marginTop: 10 }}>{job.error}</div>}
    </div>
  );
}
