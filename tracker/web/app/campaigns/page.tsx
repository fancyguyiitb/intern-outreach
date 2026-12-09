"use client";

import { useEffect, useState } from "react";
import { useApi, useLive, useUI } from "@/components/Providers";
import { api, qs } from "@/lib/api";
import { num } from "@/lib/format";
import type { Style } from "@/lib/types";
import CampaignLog from "@/components/CampaignLog";

type Mode = "dry" | "test" | "live";
type Kind = "send" | "followup";

export default function Campaigns() {
  const { settings, job } = useLive();
  const { toast, confirm } = useUI();
  const { data: eligible } = useApi<Record<string, Record<Kind, number>>>("/api/eligible");

  const [sheet, setSheet] = useState("");
  const [kind, setKind] = useState<Kind>("send");
  const [limit, setLimit] = useState(25);
  const [startRow, setStartRow] = useState<number | "">("");
  const [days, setDays] = useState<number | "">("");
  const [subject, setSubject] = useState("");
  const [mode, setMode] = useState<Mode>("dry");
  const [preview, setPreview] = useState<{ subject: string; html: string } | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [style, setStyle] = useState("mix");
  const { data: styles } = useApi<Style[]>("/api/styles");
  const enabled = (styles || []).filter((s) => s.enabled);
  const ai = style !== "original";

  useEffect(() => {
    if (settings && !sheet) setSheet(settings.sheets[0] || "");
  }, [settings, sheet]);
  useEffect(() => {
    if (settings) setSubject(kind === "send" ? settings.default_subject : settings.followup_subject);
    if (settings && days === "") setDays(settings.followup_after_days);
  }, [kind, settings]); // eslint-disable-line react-hooks/exhaustive-deps

  const { data: plan } = useApi<{ available: number; targets: { row: number; name: string; company: string; email: string }[] }>(
    sheet
      ? `/api/targets${qs({ sheet, mode: kind, limit, start_row: startRow, followup_days: kind === "followup" ? days : undefined })}`
      : null,
  );
  const available = plan?.available ?? eligible?.[sheet]?.[kind] ?? 0;
  const targets = plan?.targets || [];
  const count = targets.length;
  const first = targets[0]?.row;
  const last = targets[targets.length - 1]?.row;

  const previewStyle = style === "mix" ? enabled.find((s) => s.key !== "original")?.key || "original" : style;
  const showPreview = async (key = previewStyle) => {
    setPreviewing(true);
    try {
      setPreview(await api(`/api/preview${qs({ mode: kind, sheet, style: key })}`));
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setPreviewing(false);
    }
  };

  const start = async () => {
    if (mode !== "dry") {
      const ok = await confirm({
        title: mode === "live" ? `Send ${count} real emails (sheet rows ${first}–${last})?` : `Send ${count} test emails?`,
        body:
          mode === "live" ? (
            <p>
              {count} {kind === "send" ? "first emails (resume attached)" : "follow-ups"} go from <strong>{settings?.gmail}</strong> to
              real recipients in <strong>{sheet}</strong>, with subject “{subject}”. Each row’s Status is updated in the sheet as it goes.
            </p>
          ) : (
            <p>All {count} emails go to <strong>{settings?.test_email}</strong>. No status changes.</p>
          ),
        ok: mode === "live" ? "Send for real" : "Send tests",
        danger: mode === "live",
      });
      if (!ok) return;
    }
    try {
      await api("/api/campaign", {
        sheet, mode: kind, limit: count, live: mode !== "dry", test: mode === "test", subject, style,
        start_row: startRow || undefined,
        followup_days: kind === "followup" ? days : undefined,
      });
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const outdated = /in-office|summer/i.test(subject);

  return (
    <div className="grid" style={{ gridTemplateColumns: "minmax(380px, 560px) 1fr", alignItems: "start" }}>
      <div className="card">
        <h2>New campaign</h2>
        <div className="sub">
          Uses the emailer’s templates (<code>emailer/templates/*.md</code>) and pacing. Only “Not contacted” rows get the first
          email and only “Emailed” rows get a follow-up, so bounced, blocked, replied and dead-end contacts are always skipped.
        </div>

        <div className="form-grid">
          <label className="field">
            Sheet
            <select value={sheet} onChange={(e) => setSheet(e.target.value)}>
              {settings?.sheets.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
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
            <input
              type="number" min={2} placeholder="2 (top of the sheet)" value={startRow}
              onChange={(e) => setStartRow(e.target.value === "" ? "" : Number(e.target.value))}
            />
          </label>
          {kind === "followup" && (
            <label className="field">
              Only if first email is older than (days)
              <input type="number" min={0} value={days} onChange={(e) => setDays(e.target.value === "" ? "" : Number(e.target.value))} />
            </label>
          )}
        </div>
        <div className="small" style={{ margin: "8px 0 6px" }}>
          {count ? (
            <>
              This run emails <strong>{num(count)}</strong> contacts:{" "}
              <strong>sheet rows {first}–{last}</strong> of {sheet}.csv
              {last && first && last - first + 1 > count ? (
                <span className="muted"> ({num(last - first + 1 - count)} rows in between are skipped: already emailed, bounced, dead end or duplicate)</span>
              ) : null}
            </>
          ) : (
            <span className="muted">No contacts ready{startRow ? ` from row ${startRow}` : ""}.</span>
          )}
          <span className="muted"> · {num(available)} ready in total{startRow ? ` from row ${startRow}` : ""}.</span>
        </div>
        {count > 0 && (
          <details style={{ marginBottom: 12 }}>
            <summary className="small" style={{ cursor: "pointer", color: "var(--accent)" }}>Show the {num(count)} recipients</summary>
            <div className="table-wrap" style={{ maxHeight: 260, marginTop: 6 }}>
              <table>
                <thead><tr><th>Row</th><th>Company</th><th>Name</th><th>Email</th></tr></thead>
                <tbody>
                  {targets.map((t) => (
                    <tr key={t.email} style={{ cursor: "default" }}>
                      <td className="tnum">{t.row}</td><td>{t.company}</td><td>{t.name}</td><td className="small">{t.email}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}

        <label className="field" style={{ marginBottom: 6 }}>
          Writing style
          <select value={style} onChange={(e) => setStyle(e.target.value)}>
            <option value="mix">Mix: rotate all {enabled.length} enabled styles (A/B test)</option>
            {(styles || []).map((s) => (
              <option key={s.key} value={s.key} disabled={!s.enabled}>
                {s.name}{s.key === "original" ? " (template as-is, the control group)" : ""}{s.enabled ? "" : " (disabled)"}
              </option>
            ))}
          </select>
        </label>
        <div className="small muted" style={{ marginBottom: 12 }}>
          {ai
            ? <>Each email and subject is written fresh by AI from your template and resume, in the contact’s style. Your signature and resume link are added unchanged. {kind === "followup" ? "Follow-ups keep the style of the contact’s first email. " : ""}Styles live in <code>emailer/styles.json</code>.</>
            : "Every contact gets the template unchanged with the subject below."}
          {style === "mix" && enabled.length > 0 && <> Rotating: {enabled.map((s) => s.name).join(" · ")}.</>}
        </div>

        <label className="field" style={{ marginBottom: 6 }}>
          {ai ? "Subject for the “Original template” style" : "Subject"}
          <input type="text" value={subject} onChange={(e) => setSubject(e.target.value)} />
        </label>
        {outdated && (style === "original" || style === "mix") && (
          <div className="warnbox" style={{ marginBottom: 10 }}>
            This subject mentions “summer” / “in-office”, but the template now asks for a remote, 6+ month internship from January.
            Edit it here, or set <code>DEFAULT_SUBJECT</code> / <code>FOLLOWUP_SUBJECT</code> in <code>.env</code>.
          </div>
        )}

        <div className="field" style={{ marginBottom: 12 }}>
          <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-2)" }}>Mode</span>
          <div className="radio-cards">
            {(
              [
                ["dry", "Dry run", "Nothing is sent"],
                ["test", "Test", `All to ${settings?.test_email || "TEST_EMAIL"}`],
                ["live", "Live", "Real recipients"],
              ] as [Mode, string, string][]
            ).map(([m, t, d]) => (
              <div key={m} className={`radio-card ${mode === m ? "on" : ""} ${m === "live" ? "live" : ""}`} onClick={() => setMode(m)}>
                <strong>{t}</strong>
                <span>{d}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="btn-row">
          <button className="btn" onClick={() => showPreview()} disabled={previewing}>
            {previewing ? "Writing…" : ai ? "Preview a sample" : "Preview email"}
          </button>
          <button className={`btn ${mode === "live" ? "danger" : "primary"}`} onClick={start} disabled={!count || !!job?.running || !subject.trim()}>
            {job?.running ? "Busy…" : mode === "live" ? `Send ${count} emails` : mode === "test" ? `Send ${count} tests` : `Dry run ${count}`}
          </button>
        </div>
        {job?.running && <div className="small muted" style={{ marginTop: 8 }}>A {job.kind} job is running: see Activity.</div>}

        <hr style={{ border: 0, borderTop: "1px solid var(--border)", margin: "18px 0 12px" }} />
        <div className="small muted">
          Prefer the terminal? <code>email.bat</code> runs the original emailer on its own (asks for a row range and a mode);
          <code> email.bat --startups</code> for the startup sheet. Statuses it writes show up here on the next refresh.
        </div>
      </div>

      <div className="grid" style={{ alignContent: "start" }}>
      <CampaignLog />
      <div className="card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <h2>Preview</h2>
          {ai && (
            <div className="btn-row">
              {enabled.map((s) => (
                <button key={s.key} className="btn small" disabled={previewing} onClick={() => showPreview(s.key)}>{s.name}</button>
              ))}
            </div>
          )}
        </div>
        <div className="sub">
          {preview
            ? <>Subject: <strong>{style === "original" ? subject || preview.subject : preview.subject}</strong>{ai ? " · AI samples differ on every click" : ""}</>
            : "Render the email for the first contact this run would email."}
        </div>
        {preview && <iframe className="preview-frame" srcDoc={preview.html} title="Email preview" />}
      </div>
      </div>
    </div>
  );
}
