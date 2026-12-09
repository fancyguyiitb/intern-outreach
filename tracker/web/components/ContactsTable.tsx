"use client";

import { useEffect, useMemo, useState } from "react";
import { api, qs } from "@/lib/api";
import { DELIVERY, STATUS_LABEL, fmtDate, num } from "@/lib/format";
import type { ContactList, Style } from "@/lib/types";
import { CategoryChip, DeliveryChip, StatusChip } from "./Chips";
import { useApi, useLive, useUI } from "./Providers";

export const VIEWS: { key: string; label: string }[] = [
  { key: "all", label: "All" },
  { key: "not_contacted", label: "Not contacted" },
  { key: "awaiting_followup", label: "Awaiting follow-up" },
  { key: "cold", label: "Gone cold" },
  { key: "replies", label: "Replied" },
  { key: "positive", label: "Positive" },
  { key: "bounced", label: "Bounced / blocked" },
  { key: "dead", label: "Dead ends" },
];

const VIEW_HELP: Record<string, string> = {
  cold: "Follow-up sent and no reply after the cold window. Usually safe to mark them all as dead ends.",
  awaiting_followup: "First email sent, no reply, no follow-up yet.",
  bounced: "The address bounced or the company's firewall / mail filter rejected it. Never emailed again.",
  dead: "Dead ends and bounced: excluded from every campaign.",
};

interface Filters {
  view: string;
  q: string;
  status: string;
  sheet: string;
  delivery: string;
  category: string;
  variant: string;
  sort: string;
  dir: string;
  page: number;
}

const EMPTY: Filters = { view: "all", q: "", status: "", sheet: "", delivery: "", category: "", variant: "", sort: "", dir: "", page: 0 };

export default function ContactsTable({ fixedView, showViews = true }: { fixedView?: string; showViews?: boolean }) {
  const { settings, stats } = useLive();
  const { openContact, toast, confirm } = useUI();
  const [f, setF] = useState<Filters>({ ...EMPTY, view: fixedView || "all" });
  const [qInput, setQInput] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());

  // initial filters from the URL (?view=cold&delivery=bounced_blocked), e.g. from a dashboard tile
  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const init: Partial<Filters> = {};
    for (const k of Object.keys(EMPTY) as (keyof Filters)[]) {
      const v = p.get(k);
      if (v !== null) (init as Record<string, unknown>)[k] = k === "page" ? Number(v) : v;
    }
    if (Object.keys(init).length) {
      setF((old) => ({ ...old, ...init, view: fixedView || init.view || old.view }));
      if (init.q) setQInput(init.q);
    }
  }, [fixedView]);

  // debounce the search box
  useEffect(() => {
    const t = setTimeout(() => setF((old) => (old.q === qInput ? old : { ...old, q: qInput, page: 0 })), 250);
    return () => clearTimeout(t);
  }, [qInput]);

  // keep the URL shareable / reload-safe
  useEffect(() => {
    if (fixedView) return;
    const { page, ...rest } = f;
    const url = `${window.location.pathname}${qs({ ...rest, page: page || undefined, view: f.view === "all" ? undefined : f.view })}`;
    window.history.replaceState(null, "", url);
  }, [f, fixedView]);

  const path = `/api/contacts${qs({ ...f, page: f.page || undefined })}`;
  const { data, error, loading } = useApi<ContactList>(path);
  const { data: styles } = useApi<Style[]>("/api/styles");

  const set = (patch: Partial<Filters>) => {
    setF((old) => ({ ...old, page: 0, ...patch }));
    setSelected(new Set());
  };

  const sortBy = (key: string) =>
    set({ sort: key, dir: f.sort === key && f.dir !== "desc" ? "desc" : "asc", page: f.page });

  const rows = data?.rows || [];
  const allOnPage = rows.length > 0 && rows.every((r) => selected.has(r.email));
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  const bulk = async (status: string, scope: "selected" | "all") => {
    const n = scope === "selected" ? selected.size : data?.total || 0;
    const ok = await confirm({
      title: `Mark ${num(n)} contacts as ${STATUS_LABEL[status]}?`,
      body: (
        <p>
          The Status column in the sheets is updated too.
          {status === "dead_end" || status === "bounced" ? " They will never be emailed again by any campaign." : ""}
        </p>
      ),
      ok: "Change status",
      danger: status === "dead_end",
    });
    if (!ok) return;
    try {
      const body = scope === "selected" ? { emails: [...selected], status } : { filter: f, status };
      const r = await api<{ changed: number; errors: string[] }>("/api/status", body);
      setSelected(new Set());
      r.errors.length ? toast(r.errors.join("; "), true) : toast(`${num(r.changed)} contacts marked ${STATUS_LABEL[status]}`);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const viewCounts = useMemo<Record<string, number | undefined>>(
    () =>
      stats
        ? {
            all: stats.total,
            not_contacted: stats.not_contacted,
            awaiting_followup: stats.awaiting_followup,
            cold: stats.cold,
            replies: stats.replied,
            positive: stats.positive,
            bounced: Object.entries(stats.delivery).filter(([k]) => k.startsWith("bounced")).reduce((a, [, v]) => a + v, 0),
            dead: stats.dead_end + stats.bounced,
          }
        : {},
    [stats],
  );

  const sortMark = (k: string) => (f.sort === k ? (f.dir === "desc" ? " ↓" : " ↑") : "");

  return (
    <div>
      {showViews && !fixedView && (
        <div className="toolbar">
          <div className="seg">
            {VIEWS.map((v) => (
              <button key={v.key} className={f.view === v.key ? "on" : ""} onClick={() => set({ view: v.key })}>
                {v.label}
                {viewCounts[v.key] !== undefined ? <span className="muted"> {num(viewCounts[v.key])}</span> : null}
              </button>
            ))}
          </div>
        </div>
      )}
      {VIEW_HELP[f.view] && !fixedView && <div className="muted small" style={{ margin: "-4px 0 10px" }}>{VIEW_HELP[f.view]}</div>}

      <div className="toolbar">
        <input type="search" placeholder="Search name, company, email, reply…" value={qInput} onChange={(e) => setQInput(e.target.value)} />
        <select value={f.status} onChange={(e) => set({ status: e.target.value })}>
          <option value="">Any status</option>
          {(settings?.statuses || Object.keys(STATUS_LABEL)).map((s) => (
            <option key={s} value={s}>{STATUS_LABEL[s] || s}</option>
          ))}
        </select>
        <select value={f.delivery} onChange={(e) => set({ delivery: e.target.value })}>
          <option value="">Any delivery</option>
          <option value="bounced">Any bounce</option>
          {Object.entries(DELIVERY).map(([k, v]) => (
            <option key={k} value={k}>{v.label}</option>
          ))}
        </select>
        <select value={f.sheet} onChange={(e) => set({ sheet: e.target.value })}>
          <option value="">All sheets</option>
          {settings?.sheets.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        {styles && styles.length > 0 && (
          <select value={f.variant} onChange={(e) => set({ variant: e.target.value })}>
            <option value="">Any email style</option>
            {styles.map((s) => <option key={s.key} value={s.key}>{s.name}</option>)}
          </select>
        )}
        {(f.status || f.delivery || f.sheet || f.q || f.category || f.variant) && (
          <button className="btn ghost small" onClick={() => { setQInput(""); set({ ...EMPTY, view: f.view }); }}>
            Clear filters
          </button>
        )}
        <span className="muted small" style={{ marginLeft: "auto" }}>
          {loading ? "Loading…" : data ? `${num(data.total)} contacts` : ""}
        </span>
      </div>

      {(selected.size > 0 || (f.view === "cold" && (data?.total || 0) > 0)) && (
        <div className="bulkbar">
          {selected.size > 0 ? (
            <>
              <strong>{selected.size} selected</strong>
              <span className="muted small">Mark as:</span>
              {["dead_end", "interested", "interviewing", "replied", "email_sent", "null"].map((s) => (
                <button key={s} className="btn small" onClick={() => bulk(s, "selected")}>{STATUS_LABEL[s]}</button>
              ))}
              <button className="btn small ghost" onClick={() => setSelected(new Set())}>Clear</button>
            </>
          ) : (
            <>
              <span>{num(data?.total)} contacts went cold (no reply {settings?.cold_days ?? 14}+ days after the follow-up).</span>
              <button className="btn small danger" onClick={() => bulk("dead_end", "all")}>Mark all as dead ends</button>
            </>
          )}
        </div>
      )}

      {error && <div className="errbox">{error}</div>}

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th style={{ width: 30 }} onClick={(e) => e.stopPropagation()}>
                <input
                  type="checkbox"
                  checked={allOnPage}
                  onChange={() => {
                    const s = new Set(selected);
                    rows.forEach((r) => (allOnPage ? s.delete(r.email) : s.add(r.email)));
                    setSelected(s);
                  }}
                />
              </th>
              <th onClick={() => sortBy("company")}>Contact{sortMark("company")}</th>
              <th onClick={() => sortBy("status")}>Status{sortMark("status")}</th>
              <th>Delivery</th>
              <th onClick={() => sortBy("last_sent_at")}>Emailed{sortMark("last_sent_at")}</th>
              <th onClick={() => sortBy("last_reply_at")}>Reply{sortMark("last_reply_at")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.email} className={r.needs_action ? "unread" : ""} onClick={() => openContact(r.email)}>
                <td onClick={(e) => e.stopPropagation()}>
                  <input
                    type="checkbox"
                    checked={selected.has(r.email)}
                    onChange={() => {
                      const s = new Set(selected);
                      s.has(r.email) ? s.delete(r.email) : s.add(r.email);
                      setSelected(s);
                    }}
                  />
                </td>
                <td>
                  <div className="primary-line">{r.company || "—"}</div>
                  <div className="secondary-line">
                    {r.name ? `${r.name} · ` : ""}
                    {r.email}
                  </div>
                </td>
                <td>
                  <StatusChip status={r.status} />
                  {r.status_source === "manual" && <div className="secondary-line">set by you</div>}
                  {r.csv_pending ? <div className="secondary-line" style={{ color: "var(--warn)" }}>sheet locked, will retry</div> : null}
                </td>
                <td>
                  <DeliveryChip value={r.delivery} detail={r.delivery_detail} />
                </td>
                <td className="tnum">
                  {r.sent_count ? (
                    <>
                      <div>{r.sent_count}×</div>
                      <div className="secondary-line">{fmtDate(r.last_sent_at)}</div>
                      {r.variant && <div className="secondary-line">style: {styles?.find((s) => s.key === r.variant)?.name || r.variant}</div>}
                    </>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
                <td className="summary">
                  {r.category && (
                    <div style={{ marginBottom: 3 }}>
                      <CategoryChip category={r.category} sentiment={r.sentiment} />{" "}
                      <span className="secondary-line">{fmtDate(r.last_reply_at)}</span>
                    </div>
                  )}
                  {r.summary || (r.reply_count ? `${r.reply_count} repl${r.reply_count > 1 ? "ies" : "y"}, not analyzed` : "")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && rows.length === 0 && (
          <div className="empty">
            {fixedView === "needs_action" ? "Inbox zero: no replies are waiting for you." : "No contacts match."}
          </div>
        )}
      </div>

      {data && data.total > data.page_size && (
        <div className="pager">
          <span>
            {num(f.page * data.page_size + 1)}–{num(Math.min(data.total, (f.page + 1) * data.page_size))} of {num(data.total)}
          </span>
          <div className="btn-row">
            <button className="btn small" disabled={f.page === 0} onClick={() => setF({ ...f, page: f.page - 1 })}>← Prev</button>
            <span>Page {f.page + 1} / {pages}</span>
            <button className="btn small" disabled={f.page + 1 >= pages} onClick={() => setF({ ...f, page: f.page + 1 })}>Next →</button>
          </div>
        </div>
      )}
    </div>
  );
}
