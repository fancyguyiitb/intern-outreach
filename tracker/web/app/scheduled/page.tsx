"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useApi, useLive, useUI } from "@/components/Providers";
import { api, qs } from "@/lib/api";
import { num } from "@/lib/format";
import type { Batch, BatchDetail, BatchEmail, BatchStatus, Style } from "@/lib/types";

type Mode = "dry" | "test" | "live";
type Kind = "send" | "followup";

const MIN_GAP_DEFAULT = 20;

const STATUS: Record<BatchStatus, { label: string; color: string }> = {
  preparing: { label: "Writing drafts", color: "var(--accent)" },
  ready: { label: "Drafts ready, not scheduled", color: "var(--warn)" },
  scheduled: { label: "Scheduled", color: "var(--accent)" },
  sending: { label: "Sending", color: "var(--good)" },
  paused: { label: "Paused", color: "var(--warn)" },
  done: { label: "Done", color: "var(--good)" },
  cancelled: { label: "Cancelled", color: "var(--text-3)" },
};

const EMAIL_STATUS: Record<string, { label: string; color?: string }> = {
  pending: { label: "Writing…" },
  written: { label: "Waiting", color: "var(--accent)" },
  sent: { label: "Sent", color: "var(--good)" },
  failed: { label: "Failed", color: "var(--bad)" },
  skipped: { label: "Skipped", color: "var(--warn)" },
  cancelled: { label: "Removed", color: "var(--text-3)" },
};

/* ------------------------------------------------------------------ time helpers */

/** "YYYY-MM-DDTHH:mm" in local time, for <input type="datetime-local"> */
function localInput(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

function tomorrowAt(h: number): string {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  d.setHours(h, 0, 0, 0);
  return localInput(d);
}

function when(iso: string | null | undefined, seconds = false): string {
  if (!iso) return "–";
  const d = new Date(iso);
  const today = new Date();
  const tmr = new Date();
  tmr.setDate(today.getDate() + 1);
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) });
  if (d.toDateString() === today.toDateString()) return `today ${t}`;
  if (d.toDateString() === tmr.toDateString()) return `tomorrow ${t}`;
  return `${d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })} ${t}`;
}

function span(sec: number): string {
  if (!isFinite(sec)) return "–";
  const neg = sec < 0;
  sec = Math.abs(sec);
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  const out = d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
  return neg ? `-${out}` : out;
}

function useNow(active = true) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

/** What a schedule will look like: first/last send and the average gap between emails. */
function Plan({ start, windowMin, n, minGap }: { start: string; windowMin: number; n: number; minGap: number }) {
  if (!n || !start) return null;
  const s = new Date(start);
  const tight = (windowMin * 60) / n < minGap;
  const w = Math.max(windowMin, (n * minGap) / 60);
  const end = new Date(s.getTime() + w * 60_000);
  const gap = (w * 60) / n;
  const past = s.getTime() < Date.now() - 60_000;
  return (
    <div className="small" style={{ margin: "4px 0 10px" }}>
      {n} emails from <strong>{when(s.toISOString())}</strong> to about <strong>{when(end.toISOString())}</strong>, one every{" "}
      <strong>~{gap >= 90 ? `${(gap / 60).toFixed(1)} min` : `${Math.round(gap)}s`}</strong> on average, each at a random moment in
      its slot (never closer than {minGap}s).
      {tight && <div className="warnbox" style={{ marginTop: 6 }}>That window is too tight: it is stretched to {w.toFixed(0)} min so emails stay at least {minGap}s apart.</div>}
      {past && <div className="warnbox" style={{ marginTop: 6 }}>This time is in the past: sending starts right away (still spaced out).</div>}
      {n > 400 && <div className="warnbox" style={{ marginTop: 6 }}>Gmail allows roughly 500 emails a day from a personal account. Split this into days to be safe.</div>}
    </div>
  );
}

/* ------------------------------------------------------------------ page */

export default function Scheduled() {
  const { data: batches } = useApi<Batch[]>("/api/batches");
  const [selected, setSelected] = useState<number | null>(null);

  useEffect(() => {
    if (selected === null && batches?.length) {
      const active = batches.find((b) => !["done", "cancelled"].includes(b.status));
      setSelected((active || batches[0]).id);
    }
  }, [batches, selected]);

  return (
    <div className="grid" style={{ alignItems: "start" }}>
      <div className="grid" style={{ gridTemplateColumns: "minmax(380px, 560px) 1fr", alignItems: "start" }}>
        <NewBatch onCreated={setSelected} />
        <BatchList batches={batches} selected={selected} onSelect={setSelected} />
      </div>
      {selected !== null && <BatchView key={selected} id={selected} />}
    </div>
  );
}

/* ------------------------------------------------------------------ create */

function NewBatch({ onCreated }: { onCreated: (id: number) => void }) {
  const { settings } = useLive();
  const { toast, confirm } = useUI();
  const [sheet, setSheet] = useState("");
  const [kind, setKind] = useState<Kind>("send");
  const [limit, setLimit] = useState(150);
  const [startRow, setStartRow] = useState<number | "">("");
  const [days, setDays] = useState<number | "">("");
  const [style, setStyle] = useState("mix");
  const [subject, setSubject] = useState("");
  const [mode, setMode] = useState<Mode>("live");
  const [when_, setWhen] = useState<"now" | "later" | "drafts">("later");
  const schedule = when_ !== "drafts";
  const [at, setAt] = useState(tomorrowAt(9));
  const [windowMin, setWindowMin] = useState<number>(150);
  const [windowTouched, setWindowTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const { data: styles } = useApi<Style[]>("/api/styles");
  const enabled = (styles || []).filter((s) => s.enabled);

  useEffect(() => {
    if (settings && !sheet) setSheet(settings.sheets[0] || "");
  }, [settings, sheet]);
  useEffect(() => {
    if (settings) setSubject(kind === "send" ? settings.default_subject : settings.followup_subject);
    if (settings && days === "") setDays(settings.followup_after_days);
  }, [kind, settings]); // eslint-disable-line react-hooks/exhaustive-deps

  const { data: plan } = useApi<{ available: number; targets: { row: number; name: string; company: string; email: string }[] }>(
    sheet ? `/api/targets${qs({ sheet, mode: kind, limit, start_row: startRow, followup_days: kind === "followup" ? days : undefined })}` : null,
  );
  const targets = plan?.targets || [];
  const count = targets.length;
  const first = targets[0]?.row;
  const last = targets[targets.length - 1]?.row;

  useEffect(() => {
    if (!windowTouched && count) setWindowMin(count); // ~1 email a minute by default
  }, [count, windowTouched]);

  const create = async () => {
    const startIso = when_ === "now" ? new Date().toISOString() : schedule ? new Date(at).toISOString() : undefined;
    if (mode !== "dry") {
      const ok = await confirm({
        title: mode === "live" ? `Schedule ${count} real emails?` : `Schedule ${count} test emails?`,
        body: (
          <>
            <p>
              The AI writes all {count} drafts now (sheet rows {first}–{last} of {sheet}). You can read, edit or remove any of them before
              they go.
            </p>
            {schedule ? (
              <p>
                {mode === "live" ? <>They then go to the <strong>real recipients</strong></> : <>They then go to <strong>{settings?.test_email}</strong></>}{" "}
                {when_ === "now" ? <>starting <strong>as soon as the first drafts are written</strong></> : <>from <strong>{when(startIso)}</strong></>}, spread over about {Math.round(windowMin)} min. Keep this computer on with the tracker running.
              </p>
            ) : (
              <p>Nothing is sent until you pick a time.</p>
            )}
          </>
        ),
        ok: when_ === "now" ? (mode === "live" ? "Start sending" : "Start tests") : schedule ? (mode === "live" ? "Write & schedule" : "Write & schedule tests") : "Write drafts",
        danger: mode === "live" && schedule,
      });
      if (!ok) return;
    }
    setBusy(true);
    try {
      const r = await api<{ id: number }>("/api/batch/create", {
        sheet, kind, limit: count, style, subject, mode, confirm: true,
        start_row: startRow || undefined, followup_days: kind === "followup" ? days : undefined,
        scheduled_at: startIso, window_min: schedule ? windowMin : undefined,
      });
      toast(when_ === "now" ? `Started: writing and sending ${count} emails…` : `Batch created: writing ${count} drafts…`);
      onCreated(r.id);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card">
      <h2>New batch</h2>
      <div className="sub">
        Write every email now (AI, 4 at a time), sleep on it, and let them send themselves at the time you pick, spread out with
        random gaps so Gmail never sees a burst.
      </div>

      <div className="form-grid">
        <label className="field">
          Sheet
          <select value={sheet} onChange={(e) => setSheet(e.target.value)}>
            {settings?.sheets.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="field">
          Email
          <select value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
            <option value="send">First email (with resume)</option>
            <option value="followup">Follow-up</option>
          </select>
        </label>
        <label className="field">
          How many
          <input type="number" min={1} value={limit} onChange={(e) => setLimit(Number(e.target.value))} />
        </label>
        <label className="field">
          Start from sheet row
          <input type="number" min={2} placeholder="2 (top of the sheet)" value={startRow}
            onChange={(e) => setStartRow(e.target.value === "" ? "" : Number(e.target.value))} />
        </label>
        {kind === "followup" && (
          <label className="field">
            Only if first email is older than (days)
            <input type="number" min={0} value={days} onChange={(e) => setDays(e.target.value === "" ? "" : Number(e.target.value))} />
          </label>
        )}
      </div>
      <div className="small" style={{ margin: "8px 0 12px" }}>
        {count ? (
          <>This batch takes <strong>{num(count)}</strong> contacts: <strong>sheet rows {first}–{last}</strong> of {sheet}.csv
            <span className="muted"> · {num(plan?.available ?? 0)} ready in total. Contacts already in another batch are left out.</span></>
        ) : (
          <span className="muted">No contacts ready{startRow ? ` from row ${startRow}` : ""}.</span>
        )}
      </div>

      <label className="field" style={{ marginBottom: 6 }}>
        Writing style
        <select value={style} onChange={(e) => setStyle(e.target.value)}>
          <option value="mix">Mix: rotate all {enabled.length} enabled styles (A/B test)</option>
          {(styles || []).map((s) => (
            <option key={s.key} value={s.key} disabled={!s.enabled}>
              {s.name}{s.key === "original" ? " (template as-is)" : ""}{s.enabled ? "" : " (disabled)"}
            </option>
          ))}
        </select>
      </label>
      <label className="field" style={{ marginBottom: 12 }}>
        {style === "original" ? "Subject" : "Subject for the “Original template” style"}
        <input type="text" value={subject} onChange={(e) => setSubject(e.target.value)} />
      </label>

      <div className="field" style={{ marginBottom: 12 }}>
        <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-2)" }}>Mode</span>
        <div className="radio-cards">
          {([
            ["dry", "Dry run", "Nothing is sent"],
            ["test", "Test", `All to ${settings?.test_email || "TEST_EMAIL"}`],
            ["live", "Live", "Real recipients"],
          ] as [Mode, string, string][]).map(([m, t, d]) => (
            <div key={m} className={`radio-card ${mode === m ? "on" : ""} ${m === "live" ? "live" : ""}`} onClick={() => setMode(m)}>
              <strong>{t}</strong>
              <span>{d}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="field" style={{ marginBottom: 6 }}>
        <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-2)" }}>When</span>
        <div className="seg" style={{ alignSelf: "start" }}>
          <button className={when_ === "now" ? "on" : ""} onClick={() => setWhen("now")}>Start sending now</button>
          <button className={when_ === "later" ? "on" : ""} onClick={() => setWhen("later")}>At a set time</button>
          <button className={when_ === "drafts" ? "on" : ""} onClick={() => setWhen("drafts")}>Only write drafts</button>
        </div>
      </div>
      {schedule && (
        <>
          <div className="form-grid">
            {when_ === "later" && (
              <label className="field">
                Start sending at
                <input type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} />
              </label>
            )}
            <label className="field">
              Spread over (minutes)
              <input type="number" min={1} value={windowMin}
                onChange={(e) => { setWindowTouched(true); setWindowMin(Number(e.target.value) || 1); }} />
            </label>
          </div>
          <Plan start={when_ === "now" ? localInput(new Date()) : at} windowMin={windowMin} n={count} minGap={MIN_GAP_DEFAULT} />
          {when_ === "now" && (
            <div className="small muted" style={{ marginBottom: 8 }}>
              Sending starts as soon as the first drafts are written, while the AI keeps writing the rest in the background.
            </div>
          )}
        </>
      )}

      <div className="btn-row" style={{ marginTop: 6 }}>
        <button className={`btn ${mode === "live" && schedule ? "danger" : "primary"}`} onClick={create}
          disabled={busy || !count || !subject.trim() || (when_ === "later" && !at)}>
          {busy ? "Creating…" : when_ === "now" ? `Start sending ${count} now` : schedule ? `Write ${count} drafts & schedule` : `Write ${count} drafts`}
        </button>
      </div>
      <div className="small muted" style={{ marginTop: 10 }}>
        Keep the computer on and the tracker running until the batch is done: while a batch waits or sends, the tracker stops
        Windows from going to sleep on its own (closing the lid or shutting down still stops it). If it was off at send time, it
        carries on when you start it again, still spaced out. Gmail’s daily limit pauses the batch until you resume it.
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ list */

function BatchList({ batches, selected, onSelect }: { batches: Batch[] | null; selected: number | null; onSelect: (id: number) => void }) {
  const now = useNow(!!batches?.some((b) => b.status === "scheduled"));
  return (
    <div className="card">
      <h2>Batches</h2>
      {!batches?.length ? (
        <div className="sub" style={{ marginBottom: 0 }}>No batches yet. Create one on the left: a dry run is a safe way to try it.</div>
      ) : (
        <div style={{ display: "grid", gap: 8 }}>
          {batches.map((b) => {
            const c = b.counts;
            const st = STATUS[b.status];
            const pct = c.total ? (100 * (c.sent + c.failed + c.skipped)) / c.total : 0;
            const wpct = c.total ? (100 * (c.total - c.pending)) / c.total : 0;
            const startIn = b.scheduled_at ? (new Date(b.scheduled_at).getTime() - now) / 1000 : NaN;
            return (
              <div key={b.id} onClick={() => onSelect(b.id)} className="tile"
                style={{ cursor: "pointer", padding: "10px 12px", outline: selected === b.id ? "2px solid var(--accent)" : undefined }}>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "baseline" }}>
                  <strong style={{ fontSize: 13 }}>#{b.id} · {b.name}</strong>
                  <span className="chip" style={{ color: st.color }}>{st.label}</span>
                </div>
                <div className="small muted" style={{ marginTop: 2 }}>
                  {b.mode === "live" ? "Live" : b.mode === "test" ? "Test" : "Dry run"} · {b.style} ·{" "}
                  {b.status === "scheduled" && b.scheduled_at
                    ? startIn > 0 ? <>starts {when(b.scheduled_at)} (in {span(startIn)})</> : <>starting…</>
                    : b.status === "sending" && b.next_at ? <>next {when(b.next_at, true)}</>
                    : b.status === "done" ? <>finished {when(b.last_sent_at)}</>
                    : <>created {when(b.created_at)}</>}
                </div>
                <div className="progress" style={{ margin: "8px 0 4px" }}>
                  <div className="progress-written" style={{ width: `${wpct}%` }} />
                  <div className="progress-done" style={{ width: `${pct}%`, background: st.color }} />
                </div>
                <div className="small muted">
                  {c.total - c.pending}/{c.total} written · {c.sent} sent
                  {c.failed ? ` · ${c.failed} failed` : ""}{c.skipped ? ` · ${c.skipped} skipped` : ""}{c.cancelled ? ` · ${c.cancelled} removed` : ""}
                </div>
                {b.note && b.status === "paused" && <div className="small" style={{ color: "var(--warn)", marginTop: 4 }}>{b.note}</div>}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ detail */

function lineClass(l: string): string {
  if (l.includes("[ERROR]")) return "log-err";
  if (l.includes("[WARN]") || l.startsWith("Skipped")) return "log-warn";
  if (/^(Sent|Dry run, not sent:|Done:|All \d+ drafts)/.test(l)) return "log-ok";
  if (/^(Scheduled|Sending started|Resumed|Created)/.test(l)) return "log-head";
  return "";
}

function BatchView({ id }: { id: number }) {
  const { version, jobVersion } = useLive();
  const { toast, confirm } = useUI();
  const [b, setB] = useState<BatchDetail | null>(null);
  const [log, setLog] = useState<BatchDetail["log"]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [resched, setResched] = useState(false);
  const [at, setAt] = useState(tomorrowAt(9));
  const [windowMin, setWindowMin] = useState(60);
  const [follow, setFollow] = useState(true);
  const logRef = useRef<HTMLDivElement>(null);
  const lastId = useRef(0);
  const busy = useRef(false);
  const again = useRef(false);

  // the batch + only the log lines we do not have yet, on every data or log change
  useEffect(() => {
    if (version < 1_000_000) return;
    const pull = async () => {
      if (busy.current) {
        again.current = true;
        return;
      }
      busy.current = true;
      try {
        const d = await api<BatchDetail>(`/api/batch${qs({ id, since: lastId.current })}`);
        setB(d);
        if (d.log.length) {
          lastId.current = d.log[d.log.length - 1].id;
          setLog((old) => old.concat(d.log).slice(-3000));
        }
      } catch (e) {
        toast((e as Error).message, true);
      } finally {
        busy.current = false;
        if (again.current) {
          again.current = false;
          pull();
        }
      }
    };
    pull();
  }, [id, version, jobVersion, toast]);

  useEffect(() => {
    if (follow && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [log.length, follow]);

  const now = useNow(!!b && ["scheduled", "sending", "preparing"].includes(b.status));
  if (!b) return <div className="card"><div className="muted">Loading batch…</div></div>;

  const c = b.counts;
  const st = STATUS[b.status];
  const remaining = c.written + c.pending + c.failed;
  const finished = b.status === "done" || b.status === "cancelled";
  const waiting = b.emails.filter((e) => e.status === "written" && e.send_at).map((e) => e.send_at as string).sort();
  const nextAt = waiting[0];
  const lastAt = waiting[waiting.length - 1];

  const act = async (what: string, extra: Record<string, unknown> = {}, msg?: string) => {
    try {
      await api(`/api/batch/${what}`, { id, ...extra });
      if (msg) toast(msg);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const doCancel = async () => {
    const ok = await confirm({
      title: `Cancel batch #${id}?`,
      body: <p>The {remaining} unsent emails are dropped and their contacts become free for other campaigns. Emails already sent stay sent.</p>,
      ok: "Cancel batch",
      danger: true,
    });
    if (ok) act("cancel", {}, "Batch cancelled");
  };

  const doSchedule = async () => {
    const iso = new Date(at).toISOString();
    if (b.mode === "live") {
      const ok = await confirm({
        title: `Send ${remaining} real emails from ${when(iso)}?`,
        body: <p>Spread over about {windowMin} min to the real recipients in {b.sheet}. You can pause or cancel any time before they go.</p>,
        ok: "Schedule",
        danger: true,
      });
      if (!ok) return;
    }
    await act("schedule", { scheduled_at: iso, window_min: windowMin }, "Scheduled");
    setResched(false);
  };

  const doSendNow = async () => {
    const ok = await confirm({
      title: `Start sending ${remaining} emails now?`,
      body: (
        <p>
          {b.mode === "live" ? "Real recipients. " : b.mode === "test" ? `All to the test address. ` : "Dry run: nothing is actually sent. "}
          First one in about 15 seconds, then spread over {Math.round(b.window_min || remaining)} min with random gaps.
        </p>
      ),
      ok: "Start now",
      danger: b.mode === "live",
    });
    if (ok) act("send_now", {}, "Starting in ~15s");
  };

  const startIn = b.scheduled_at ? (new Date(b.scheduled_at).getTime() - now) / 1000 : NaN;
  const pct = c.total ? (100 * (c.sent + c.failed + c.skipped)) / c.total : 0;
  const wpct = c.total ? (100 * (c.total - c.pending)) / c.total : 0;

  return (
    <div className="card">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap" }}>
        <div>
          <h2 style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {["preparing", "sending"].includes(b.status) && <span className="spinner" style={{ color: st.color }} />}
            Batch #{b.id} · {b.name} <span className="chip" style={{ color: st.color }}>{st.label}</span>
          </h2>
          <div className="small muted">
            {b.mode === "live" ? <strong style={{ color: "var(--bad)" }}>LIVE</strong> : b.mode === "test" ? "Test (to your test address)" : "Dry run (nothing is sent)"}
            {" · "}{b.kind === "send" ? "first emails, resume attached" : "follow-ups"} · style {b.style}
            {b.scheduled_at && <> · start {when(b.scheduled_at)}{b.window_min ? `, over ${Math.round(b.window_min)} min` : ""}</>}
          </div>
        </div>
        {!finished && (
          <div className="btn-row">
            {b.status !== "preparing" && b.status !== "sending" && (
              <button className="btn small" onClick={() => { setResched((v) => !v); if (b.scheduled_at) setAt(localInput(new Date(b.scheduled_at))); setWindowMin(Math.round(b.window_min || remaining || 1)); }}>
                {b.scheduled_at ? "Reschedule" : "Schedule"}
              </button>
            )}
            {["ready", "scheduled", "paused"].includes(b.status) && c.written > 0 && (
              <button className="btn small" onClick={doSendNow}>Send now</button>
            )}
            {["scheduled", "sending", "ready"].includes(b.status) && (
              <button className="btn small" onClick={() => act("pause", {}, "Paused")}>Pause</button>
            )}
            {b.status === "paused" && <button className="btn small primary" onClick={() => act("resume", {}, "Resumed")}>Resume</button>}
            <button className="btn small danger" onClick={doCancel}>Cancel batch</button>
          </div>
        )}
      </div>

      {b.note && b.status === "paused" && <div className="warnbox" style={{ marginTop: 10 }}>{b.note}</div>}
      {b.status === "ready" && !resched && (
        <div className="warnbox" style={{ marginTop: 10 }}>All drafts are written. Pick a time with <strong>Schedule</strong>, or <strong>Send now</strong>.</div>
      )}

      {resched && (
        <div className="card" style={{ marginTop: 10, background: "var(--bg)" }}>
          <div className="form-grid">
            <label className="field">
              Start sending at
              <input type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} />
            </label>
            <label className="field">
              Spread over (minutes)
              <input type="number" min={1} value={windowMin} onChange={(e) => setWindowMin(Number(e.target.value) || 1)} />
            </label>
          </div>
          <Plan start={at} windowMin={windowMin} n={remaining} minGap={b.min_gap} />
          <div className="btn-row">
            <button className={`btn ${b.mode === "live" ? "danger" : "primary"}`} onClick={doSchedule}>Save schedule</button>
            <button className="btn" onClick={() => setResched(false)}>Close</button>
          </div>
        </div>
      )}

      <div className="progress" style={{ marginTop: 12 }} title={`${c.total - c.pending} of ${c.total} written, ${c.sent} sent`}>
        <div className="progress-written" style={{ width: `${wpct}%` }} />
        <div className="progress-done" style={{ width: `${pct}%`, background: st.color }} />
      </div>
      <div className="counters">
        <div><span className="n">{c.total - c.pending}/{c.total}</span><span>drafts written</span></div>
        <div><span className="n" style={{ color: "var(--good)" }}>{c.sent}</span><span>{b.mode === "dry" ? "done (dry)" : "sent"}</span></div>
        <div><span className="n">{c.written}</span><span>waiting</span></div>
        <div><span className="n" style={{ color: c.failed ? "var(--bad)" : undefined }}>{c.failed}</span><span>failed</span></div>
        <div><span className="n" style={{ color: c.skipped ? "var(--warn)" : undefined }}>{c.skipped}</span><span>skipped</span></div>
        <div>
          <span className="n">
            {b.status === "scheduled" && isFinite(startIn) ? (startIn > 0 ? span(startIn) : "now")
              : b.status === "sending" && nextAt ? span((new Date(nextAt).getTime() - now) / 1000)
              : "–"}
          </span>
          <span>{b.status === "scheduled" ? "until start" : b.status === "sending" ? "until next" : "timer"}</span>
        </div>
      </div>
      {nextAt && !finished && (
        <div className="small muted" style={{ marginBottom: 10 }}>
          Next email {when(nextAt, true)} · last one by {when(lastAt, true)}
        </div>
      )}

      <div className="grid" style={{ gridTemplateColumns: "minmax(0, 3fr) minmax(0, 2fr)", alignItems: "start" }}>
        <div>
          <div className="chart-title" style={{ marginBottom: 6 }}>Emails ({b.emails.length}) · click one to read or edit it</div>
          <div className="table-wrap" style={{ maxHeight: 520 }}>
            <table>
              <thead><tr><th>Row</th><th>Company / name</th><th>Style</th><th>Subject</th><th>Sends</th><th>Status</th></tr></thead>
              <tbody>
                {b.emails.map((e) => {
                  const s = EMAIL_STATUS[e.status] || { label: e.status };
                  return (
                    <tr key={e.id} onClick={() => e.status !== "pending" && setOpen(e.id)} style={{ cursor: e.status === "pending" ? "default" : "pointer" }}>
                      <td className="tnum">{e.row}</td>
                      <td>
                        <div className="primary-line">{e.company || "–"}</div>
                        <div className="secondary-line">{e.name || e.contact_email}</div>
                      </td>
                      <td className="small">{e.variant}</td>
                      <td className="small" style={{ maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{e.subject || <span className="muted">…</span>}</td>
                      <td className="small tnum" style={{ whiteSpace: "nowrap" }}>{e.sent_at ? when(e.sent_at, true) : e.send_at ? when(e.send_at, true) : "–"}</td>
                      <td className="small" style={{ color: s.color, whiteSpace: "nowrap" }} title={e.error || undefined}>{s.label}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div className="chart-title" style={{ marginBottom: 6 }}>Log</div>
            <button className="btn small ghost" onClick={() => navigator.clipboard.writeText(log.map((l) => `${l.ts}  ${l.line}`).join("\n")).then(() => toast("Log copied"))}>Copy</button>
          </div>
          <div className="log log-live" ref={logRef} style={{ maxHeight: 520 }}
            onScroll={(ev) => { const el = ev.currentTarget; setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 40); }}>
            {log.map((l) => (
              <div key={l.id} className={lineClass(l.line.trim())}><span className="muted">{l.ts}</span>  {l.line}</div>
            ))}
          </div>
        </div>
      </div>

      {open !== null && <EmailEditor id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

/* ------------------------------------------------------------------ one email */

function EmailEditor({ id, onClose }: { id: number; onClose: () => void }) {
  const { toast, confirm } = useUI();
  const [e, setE] = useState<BatchEmail | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [tab, setTab] = useState<"preview" | "edit">("preview");
  const [busy, setBusy] = useState<string | null>(null);

  const load = async (fresh?: BatchEmail) => {
    const d = fresh || (await api<BatchEmail>(`/api/batch_email?id=${id}`));
    setE(d);
    setSubject(d.subject || "");
    setBody(d.body || "");
  };
  useEffect(() => {
    load().catch((x: Error) => toast(x.message, true));
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  const editable = e && (e.status === "written" || e.status === "failed");
  const dirty = e && (subject !== (e.subject || "") || body !== (e.body || ""));

  const run = async (what: string, fn: () => Promise<void>) => {
    setBusy(what);
    try {
      await fn();
    } catch (x) {
      toast((x as Error).message, true);
    } finally {
      setBusy(null);
    }
  };

  const save = () => run("save", async () => {
    await api("/api/batch_email/update", { id, subject, body });
    await load();
    setTab("preview");
    toast("Draft saved");
  });
  const rewrite = () => run("rewrite", async () => {
    await load(await api<BatchEmail>("/api/batch_email/regenerate", { id }));
    toast("Rewritten");
  });
  const remove = async () => {
    const ok = await confirm({ title: "Remove this email from the batch?", body: <p>It will not be sent. The contact stays “Not contacted” and can go in a later campaign.</p>, ok: "Remove", danger: true });
    if (ok) run("remove", async () => {
      await api("/api/batch_email/skip", { id });
      toast("Removed from the batch");
      onClose();
    });
  };

  const words = useMemo(() => (body.trim() ? body.trim().split(/\s+/).length : 0), [body]);

  return (
    <div className="modal-wrap" onClick={onClose}>
      <div className="modal" onClick={(ev) => ev.stopPropagation()} style={{ width: "min(860px, 94vw)", maxWidth: "none", maxHeight: "92vh", overflow: "auto" }}>
        {!e ? (
          <div className="muted">Loading…</div>
        ) : (
          <>
            <h3 style={{ marginBottom: 2 }}>Row {e.row} · {e.company || "–"} · {e.name || "–"}</h3>
            <div className="small muted" style={{ marginBottom: 10 }}>
              {e.contact_email} · style {e.variant} · {EMAIL_STATUS[e.status]?.label || e.status}
              {e.send_at && e.status === "written" ? ` · sends ${when(e.send_at, true)}` : ""}
              {e.sent_at ? ` · sent ${when(e.sent_at, true)}` : ""}
            </div>
            {e.error && <div className={e.status === "failed" ? "errbox" : "warnbox"} style={{ marginBottom: 10 }}>{e.error}</div>}

            <label className="field" style={{ marginBottom: 8 }}>
              Subject
              <input type="text" value={subject} disabled={!editable} onChange={(x) => setSubject(x.target.value)} />
            </label>
            <div className="seg" style={{ marginBottom: 8 }}>
              <button className={tab === "preview" ? "on" : ""} onClick={() => setTab("preview")}>Preview</button>
              <button className={tab === "edit" ? "on" : ""} onClick={() => setTab("edit")} disabled={!editable}>Edit text</button>
            </div>
            {tab === "preview" ? (
              dirty ? <div className="warnbox">Unsaved edits: save to update the preview.</div>
                : e.html ? <iframe className="preview-frame" srcDoc={e.html} title="Email preview" /> : <div className="muted">No draft yet.</div>
            ) : (
              <>
                <textarea value={body} onChange={(x) => setBody(x.target.value)} style={{ width: "100%", minHeight: 360, fontFamily: "inherit" }} />
                <div className="small muted">{words} words · Markdown: blank line = new paragraph, **bold**, “- ” for bullets.</div>
              </>
            )}

            <div className="modal-actions" style={{ justifyContent: "space-between" }}>
              <div className="btn-row">
                {editable && <button className="btn danger" onClick={remove} disabled={!!busy}>Remove from batch</button>}
                {editable && e.variant !== "original" && (
                  <button className="btn" onClick={rewrite} disabled={!!busy}>{busy === "rewrite" ? "Rewriting…" : "Rewrite with AI"}</button>
                )}
              </div>
              <div className="btn-row">
                <button className="btn" onClick={onClose}>Close</button>
                {editable && <button className="btn primary" onClick={save} disabled={!dirty || !!busy}>{busy === "save" ? "Saving…" : "Save"}</button>}
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
