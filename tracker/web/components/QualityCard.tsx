"use client";

import { useRouter } from "next/navigation";
import { BarChart } from "@/components/Charts";
import { useApi, useUI } from "@/components/Providers";
import { num } from "@/lib/format";

interface QRow {
  sent: number; good: number; bad_address: number; blocked: number; other: number; pending: number; unknown: number;
  settled: number; accuracy: number | null; delivery_rate: number | null;
}
interface Quality {
  settle_days: number;
  overall: QRow;
  by_sheet: (QRow & { sheet: string })[];
  weekly: (QRow & { week: string })[];
  by_level: (QRow & { key: string; name: string })[];
  by_origin: (QRow & { key: string; name: string })[];
  worst_domains: (QRow & { domain: string })[];
}

const SEG = [
  { k: "good", label: "Real (delivered / replied)", color: "var(--good)", delivery: "delivered" },
  { k: "bad_address", label: "Didn't exist", color: "var(--bad)", delivery: "bounced_not_found" },
  { k: "blocked", label: "Blocked by company filter", color: "var(--warn)", delivery: "bounced_blocked" },
  { k: "other", label: "Other bounce", color: "var(--violet)", delivery: "bounced_other" },
  { k: "pending", label: "Too recent to tell", color: "var(--gray-soft)", delivery: "" },
  { k: "unknown", label: "Not found in Gmail", color: "var(--text-3)", delivery: "sent_unseen" },
] as const;

const pc = (x: number | null) => (x === null ? "–" : `${Math.round(x * 1000) / 10}%`);
const tone = (x: number | null) => (x === null ? undefined : x >= 0.9 ? "var(--good)" : x >= 0.75 ? "var(--warn)" : "var(--bad)");

/** A stacked bar: how every sent address of one group ended up. */
function Stack({ r, onPick }: { r: QRow; onPick?: (delivery: string) => void }) {
  const { tip } = useUI();
  if (!r.sent) return null;
  return (
    <div style={{ display: "flex", height: 12, borderRadius: 6, overflow: "hidden", background: "var(--surface-2)", minWidth: 140 }}>
      {SEG.map((s) => {
        const v = r[s.k as keyof QRow] as number;
        if (!v) return null;
        return (
          <div
            key={s.k}
            style={{ width: `${(v / r.sent) * 100}%`, background: s.color, cursor: onPick && s.delivery ? "pointer" : "default" }}
            onClick={() => onPick && s.delivery && onPick(s.delivery)}
            onMouseMove={(e) => tip(e, <><strong>{s.label}</strong><div>{num(v)} of {num(r.sent)} ({Math.round((v / r.sent) * 100)}%)</div></>)}
            onMouseLeave={() => tip(null)}
          />
        );
      })}
    </div>
  );
}

function Table<R extends QRow>({ rows, nameOf, onPick }: { rows: R[]; nameOf: (r: R) => string; onPick?: (r: R, delivery: string) => void }) {
  return (
    <table>
      <thead>
        <tr>
          <th>List</th><th className="tnum">Sent</th><th className="tnum">Real</th><th className="tnum">Didn&apos;t exist</th>
          <th className="tnum">Blocked</th><th className="tnum">Waiting</th><th className="tnum">Accuracy</th><th style={{ width: "28%" }}>Outcome</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={nameOf(r)} style={{ cursor: onPick ? "pointer" : "default" }} onClick={() => onPick && onPick(r, "")}>
            <td>{nameOf(r)}</td>
            <td className="tnum">{num(r.sent)}</td>
            <td className="tnum" style={{ color: "var(--good)" }}>{num(r.good)}</td>
            <td className="tnum" style={{ color: r.bad_address ? "var(--bad)" : undefined }}>{num(r.bad_address)}</td>
            <td className="tnum">{num(r.blocked)}</td>
            <td className="tnum muted">{num(r.pending)}</td>
            <td className="tnum" style={{ fontWeight: 700, color: tone(r.accuracy) }}>{pc(r.accuracy)}</td>
            <td onClick={(e) => e.stopPropagation()}><Stack r={r} onPick={onPick ? (d) => onPick(r, d) : undefined} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function QualityCard() {
  const { data: q } = useApi<Quality>("/api/quality");
  const router = useRouter();
  if (!q || !q.overall.sent) return null;
  const o = q.overall;
  const goSheet = (sheet: string, delivery: string) =>
    router.push(`/contacts/?view=all&sheet=${encodeURIComponent(sheet)}${delivery ? `&delivery=${delivery}` : ""}`);
  const weekLabel = (w: string) => new Date(w).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  const weeks = q.weekly.filter((w) => w.settled > 0);

  return (
    <div className="card" style={{ marginBottom: 14 }}>
      <h2>Are the emails real?</h2>
      <div className="sub">
        Every address you emailed, by what happened to it. <strong>Accuracy</strong> = real ÷ (real + didn&apos;t exist): the quality of the
        list itself. Blocked bounces (a company filter refused you) don&apos;t count against the list, and emails sent in the last {q.settle_days} days
        wait until a bounce could have arrived. Click a list or a bar segment to see those contacts.
      </div>

      <div className="tiles" style={{ marginBottom: 12 }}>
        <div className="tile" style={{ cursor: "default" }}>
          <div className="label">Address accuracy</div>
          <div className="value" style={{ color: tone(o.accuracy) }}>{pc(o.accuracy)}</div>
          <div className="foot">{num(o.good)} real · {num(o.bad_address)} didn&apos;t exist</div>
        </div>
        <div className="tile" style={{ cursor: "default" }}>
          <div className="label">Delivery rate</div>
          <div className="value" style={{ color: tone(o.delivery_rate) }}>{pc(o.delivery_rate)}</div>
          <div className="foot">incl. {num(o.blocked)} blocked · {num(o.other)} other bounces</div>
        </div>
        <div className="tile" style={{ cursor: "default" }}>
          <div className="label">Waiting to settle</div>
          <div className="value">{num(o.pending)}</div>
          <div className="foot">sent in the last {q.settle_days} days</div>
        </div>
      </div>

      <div className="btn-row small" style={{ marginBottom: 8 }}>
        {SEG.map((s) => <span key={s.k}><span className="swatch" style={{ background: s.color }} /> {s.label}</span>)}
      </div>

      <div className="table-wrap" style={{ boxShadow: "none" }}>
        <Table rows={q.by_sheet} nameOf={(r) => String(r.sheet)} onPick={(r, d) => goSheet(String(r.sheet), d)} />
      </div>

      {q.by_level.length > 0 && (
        <>
          <h2 style={{ marginTop: 20 }}>Contact finder: by proof level</h2>
          <div className="sub">How the finder&apos;s verified sheet holds up once emailed. If a level&apos;s accuracy is low, raise the bar in Finder settings.</div>
          <div className="table-wrap" style={{ boxShadow: "none" }}>
            <Table rows={q.by_level} nameOf={(r) => String(r.name)} />
          </div>
          <div className="table-wrap" style={{ boxShadow: "none", marginTop: 10 }}>
            <Table rows={q.by_origin} nameOf={(r) => String(r.name)} />
          </div>
        </>
      )}

      <div className="grid two" style={{ marginTop: 20, alignItems: "start" }}>
        <div>
          <h2>Accuracy by week sent</h2>
          <div className="sub">Share of settled addresses that were real, by the week of the first email.</div>
          {weeks.length ? (
            <BarChart
              color="var(--good)"
              height={130}
              labelEvery={Math.max(1, Math.ceil(weeks.length / 8))}
              data={weeks.map((w) => ({
                label: weekLabel(w.week),
                value: Math.round((w.accuracy || 0) * 100),
                tip: <><strong>Week of {weekLabel(w.week)}</strong><div>{pc(w.accuracy)} real · {num(w.good)} real, {num(w.bad_address)} didn&apos;t exist, {num(w.pending)} waiting</div></>,
              }))}
            />
          ) : <div className="muted small">Nothing settled yet.</div>}
        </div>
        <div>
          <h2>Domains with the most dead addresses</h2>
          <div className="sub">Usually a wrong email format, or people who left.</div>
          {q.worst_domains.length ? (
            <table>
              <thead><tr><th>Domain</th><th className="tnum">Sent</th><th className="tnum">Didn&apos;t exist</th><th className="tnum">Accuracy</th></tr></thead>
              <tbody>
                {q.worst_domains.map((d) => (
                  <tr key={d.domain} style={{ cursor: "default" }}>
                    <td>{d.domain}</td><td className="tnum">{num(d.sent)}</td>
                    <td className="tnum" style={{ color: "var(--bad)" }}>{num(d.bad_address)}</td>
                    <td className="tnum" style={{ color: tone(d.accuracy) }}>{pc(d.accuracy)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <div className="muted small">No dead addresses so far.</div>}
        </div>
      </div>
    </div>
  );
}
