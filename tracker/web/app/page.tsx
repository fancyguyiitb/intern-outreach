"use client";

import { useRouter } from "next/navigation";
import { BarChart, HBars } from "@/components/Charts";
import { CategoryChip, StatusChip } from "@/components/Chips";
import { useLive, useUI } from "@/components/Providers";
import QualityCard from "@/components/QualityCard";
import StylesCard from "@/components/StylesCard";
import { CATEGORY_LABEL, DELIVERY, ago, fmtDate, num, pct } from "@/lib/format";

export default function Dashboard() {
  const { stats: s, settings, connected } = useLive();
  const { openContact } = useUI();
  const router = useRouter();
  if (!s)
    return (
      <div className="card" style={{ maxWidth: 560 }}>
        <h2>{connected ? "Loading your data…" : "Connecting to the tracker API…"}</h2>
        <div className="sub" style={{ marginBottom: 0 }}>
          {connected
            ? "First load reads both sheets; this takes a second."
            : "The UI needs the Python API on port 8765 (the “Outreach API” window that start.bat opens). It retries by itself."}
        </div>
      </div>
    );

  const go = (params: string) => router.push(`/contacts/?${params}`);
  const bounced = Object.entries(s.delivery).filter(([k]) => k.startsWith("bounced")).reduce((a, [, v]) => a + v, 0);
  const blocked = s.delivery.bounced_blocked || 0;
  const delivered = s.contacted - bounced;

  const weekLabel = (w: string) => new Date(w).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  const every = Math.max(1, Math.ceil(s.weekly.length / 9));

  const tiles = [
    { label: "Contacted", value: num(s.contacted), foot: `of ${num(s.total)} in the sheets`, go: "view=all&status=" },
    { label: "Reply rate", value: pct(s.human_replied, s.contacted), foot: `${num(s.human_replied)} people replied`, go: "view=replies" },
    { label: "Positive", value: num(s.positive), foot: `${num(s.interviewing)} interviewing · ${num(s.offer)} offers`, go: "view=positive" },
    { label: "Needs reply", value: num(s.needs_action), foot: "waiting for you", go: null, href: "/inbox/" },
    { label: "Awaiting follow-up", value: num(s.awaiting_followup), foot: "first email, no reply", go: "view=awaiting_followup" },
    { label: "Gone cold", value: num(s.cold), foot: `no reply ${settings?.cold_days ?? 14}d after follow-up`, go: "view=cold" },
    { label: "Bounced / blocked", value: num(bounced), foot: `${num(blocked)} blocked by company firewall`, go: "view=bounced" },
    { label: "Dead ends", value: num(s.dead_end), foot: "said no / left / asked to stop", go: "view=dead&status=dead_end" },
  ];

  const funnel = [
    { key: "contacted", name: "Emailed", value: s.contacted, params: "view=all" },
    { key: "delivered", name: "Delivered (no bounce)", value: delivered, params: "delivery=delivered" },
    { key: "replied", name: "Replied (a person)", value: s.human_replied, params: "view=replies" },
    { key: "positive", name: "Positive", value: s.positive, params: "view=positive" },
    { key: "interviewing", name: "Interviewing", value: s.interviewing + s.offer, params: "status=interviewing" },
    { key: "offer", name: "Offer", value: s.offer, params: "status=offer" },
  ];

  const deliveryOrder = ["delivered", "replied", "bounced_not_found", "bounced_blocked", "bounced_unreachable", "bounced_mailbox_full", "bounced_other", "delayed", "sent_unseen"];

  return (
    <>
      <div className="tiles">
        {tiles.map((t) => (
          <div key={t.label} className="tile" onClick={() => (t.href ? router.push(t.href) : t.go && go(t.go))}>
            <div className="label">{t.label}</div>
            <div className="value">{t.value}</div>
            <div className="foot">{t.foot}</div>
          </div>
        ))}
      </div>

      <QualityCard />

      <StylesCard rows={s.variants || []} />

      <div className="grid two" style={{ marginBottom: 14 }}>
        <div className="card">
          <h2>Activity per week</h2>
          <div className="sub">Emails you sent and replies you got, from Gmail. Separate scales: replies are a much smaller number.</div>
          <div className="chart-title"><span className="swatch" style={{ background: "var(--series-1)" }} />Emails sent</div>
          <BarChart
            color="var(--series-1)"
            labelEvery={every}
            height={140}
            data={s.weekly.map((w) => ({
              label: weekLabel(w.week),
              value: w.out,
              tip: <><strong>Week of {weekLabel(w.week)}</strong><div>{num(w.out)} emails sent</div></>,
            }))}
          />
          <div className="chart-title" style={{ marginTop: 10 }}><span className="swatch" style={{ background: "var(--series-2)" }} />Replies received</div>
          <BarChart
            color="var(--series-2)"
            labelEvery={every}
            height={110}
            data={s.weekly.map((w) => ({
              label: weekLabel(w.week),
              value: w.in,
              tip: <><strong>Week of {weekLabel(w.week)}</strong><div>{num(w.in)} replies</div></>,
            }))}
          />
        </div>

        <div className="card">
          <h2>Funnel</h2>
          <div className="sub">Share of everyone emailed. Click a row to see those contacts.</div>
          <HBars
            max={s.contacted}
            items={funnel.map((f) => ({
              key: f.key, name: f.name, value: f.value, of: s.contacted, onClick: () => go(f.params),
            }))}
          />
          <h2 style={{ marginTop: 22 }}>What happened to the emails</h2>
          <div className="sub">Every contacted address, by delivery outcome. Bounced and blocked addresses are never emailed again.</div>
          <HBars
            max={s.contacted}
            items={deliveryOrder
              .filter((k) => s.delivery[k])
              .map((k) => ({
                key: k,
                name: `${DELIVERY[k]?.icon ?? ""} ${DELIVERY[k]?.label ?? k}`,
                value: s.delivery[k],
                of: s.contacted,
                color: k.startsWith("bounced") ? "var(--bad)" : k === "delivered" ? "var(--good)" : k === "replied" ? "var(--teal)" : "var(--warn)",
                onClick: () => go(`delivery=${k}`),
              }))}
          />
        </div>
      </div>

      <div className="grid two">
        <div className="card">
          <h2>Latest replies</h2>
          <div className="sub">Click to open the conversation.</div>
          {s.recent.length === 0 && <div className="muted">No replies yet. Sync Gmail to pull them in.</div>}
          <div className="hbars">
            {s.recent.map((r) => (
              <div key={r.email} className="hbar" style={{ gridTemplateColumns: "1fr auto" }} onClick={() => openContact(r.email)}>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600 }}>
                    {r.needs_action ? <span style={{ color: "var(--accent)" }}>● </span> : null}
                    {r.company} <span className="muted small">· {r.name || r.email}</span>
                  </div>
                  <div className="small muted" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.summary}</div>
                </div>
                <div style={{ textAlign: "right" }}>
                  <CategoryChip category={r.category} sentiment={r.sentiment} />
                  <div className="small muted">{fmtDate(r.last_reply_at)}</div>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="card">
          <h2>Reply types</h2>
          <div className="sub">How the AI classified every reply.</div>
          {s.categories.length ? (
            <HBars
              items={s.categories.map((c) => ({
                key: c.category, name: CATEGORY_LABEL[c.category] || c.category, value: c.n,
                onClick: () => go(`category=${c.category}`),
              }))}
            />
          ) : (
            <div className="muted">Nothing analyzed yet.</div>
          )}
          <h2 style={{ marginTop: 22 }}>By sheet</h2>
          <table style={{ marginTop: 6 }}>
            <thead>
              <tr><th>Sheet</th><th>Contacts</th><th>Emailed</th><th>Replied</th><th>Positive</th></tr>
            </thead>
            <tbody>
              {s.by_sheet.map((b) => (
                <tr key={b.sheet} onClick={() => go(`sheet=${b.sheet}`)}>
                  <td>{b.sheet}</td>
                  <td className="tnum">{num(b.total)}</td>
                  <td className="tnum">{num(b.contacted)}</td>
                  <td className="tnum">{num(b.replied)} <span className="muted small">{pct(b.replied, b.contacted)}</span></td>
                  <td className="tnum">{num(b.positive)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="btn-row" style={{ marginTop: 14 }}>
            {Object.entries(s.by_status).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
              <span key={k} onClick={() => go(`status=${k}`)} style={{ cursor: "pointer" }}>
                <StatusChip status={k} /> <span className="small tnum">{num(v)}</span>
              </span>
            ))}
          </div>
          <div className="small muted" style={{ marginTop: 12 }}>Sheets imported {ago(s.imported_at)}.</div>
        </div>
      </div>
    </>
  );
}
