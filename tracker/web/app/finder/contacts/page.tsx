"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { useUI } from "@/components/Providers";
import { api, qs } from "@/lib/api";
import { FinderContact, LEVELS } from "@/lib/finder";
import { num } from "@/lib/format";

const VIEWS = [
  { id: "verified", label: "Verified (L1–L4)" },
  { id: "waiting", label: "Waiting for canary" },
  { id: "parked", label: "Parked" },
  { id: "invalid", label: "Invalid" },
  { id: "suppressed", label: "Suppressed / duplicates" },
  { id: "all", label: "All" },
];

interface Resp { rows: FinderContact[]; total: number; counts: Record<string, number>; page: number; per: number }

export default function Page() {
  return (
    <Suspense fallback={<div className="empty">Loading…</div>}>
      <FoundContacts />
    </Suspense>
  );
}

function FoundContacts() {
  const params = useSearchParams();
  const [view, setView] = useState(params.get("view") || "verified");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Resp | null>(null);
  const { toast } = useUI();

  const load = useCallback(() => {
    api<Resp>(`/api/enricher/contacts${qs({ view, q: query, page })}`).then(setData).catch((e: Error) => toast(e.message, true));
  }, [view, query, page, toast]);
  useEffect(() => {
    load();
    const t = setInterval(load, 8000);
    return () => clearInterval(t);
  }, [load]);
  useEffect(() => {
    const t = setTimeout(() => {
      setQuery(q);
      setPage(1);
    }, 300);
    return () => clearTimeout(t);
  }, [q]);

  const act = async (id: number, action: "suppress" | "recheck") => {
    try {
      await api("/api/enricher/contact", { id, action });
      toast(action === "suppress" ? "Suppressed: never exported, withdrawn from the sheet on the next write" : "Queued for a new proof check");
      load();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const rows = data?.rows || [];
  return (
    <div>
      <div className="toolbar">
        <div className="seg">
          {VIEWS.map((v) => (
            <button key={v.id} className={view === v.id ? "on" : ""} onClick={() => { setView(v.id); setPage(1); }}>
              {v.label}
              {data?.counts && v.id in data.counts ? ` ${num(data.counts[v.id])}` : ""}
            </button>
          ))}
        </div>
        <input type="search" placeholder="Search name, email, company, title" value={q} onChange={(e) => setQ(e.target.value)} />
        <span className="muted small">{num(data?.total || 0)} contacts</span>
      </div>
      {view === "verified" && (
        <div className="small muted" style={{ marginBottom: 10 }}>
          These are in <code>sheets/Enriched_Contacts.csv</code>. Send them from <strong>Send emails</strong> or <strong>Scheduled</strong> with the
          sheet <strong>Enriched_Contacts</strong>: only rows with status <code>null</code> go out, so canaries go first automatically.
        </div>
      )}
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Person</th><th>Email</th><th>Company</th><th>Proof</th><th>Sources</th><th></th></tr>
          </thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan={6} className="empty">Nothing here yet.</td></tr>}
            {rows.map((r) => {
              const lvl = r.evidence_level ? LEVELS[r.evidence_level] : null;
              return (
                <tr key={r.id} style={{ cursor: "default" }}>
                  <td>
                    <div className="primary-line">{r.full_name || <span className="muted">(hiring inbox)</span>}</div>
                    <div className="secondary-line">{r.title || ""}{r.role_bucket ? ` · ${r.role_bucket}` : ""}</div>
                  </td>
                  <td>
                    <div className="primary-line" style={{ fontFamily: "Consolas, monospace", fontWeight: 500 }}>{r.email}</div>
                    <div className="secondary-line">{r.origin === "pattern_guess" ? "built from the company's format" : r.origin === "seed_db" ? "from your sheet" : r.origin}</div>
                  </td>
                  <td>
                    <div className="primary-line">{r.company}</div>
                    <div className="secondary-line">{r.domain}{r.company_type ? ` · ${r.company_type}` : ""}</div>
                  </td>
                  <td style={{ maxWidth: 360 }}>
                    <span className="chip" title={lvl?.tip} style={lvl?.ok ? { background: "var(--good-soft)", color: "var(--good)" } : r.state === "invalid" ? { background: "var(--bad-soft)", color: "var(--bad)" } : undefined}>
                      {lvl?.label || r.state}
                    </span>
                    {r.canary === 1 && <span className="chip" style={{ marginLeft: 4 }} title="Send this one first for its domain">canary</span>}
                    {r.canary === 0 && <span className="chip" style={{ marginLeft: 4 }} title="Becomes sendable once the domain's canary is delivered">waits for canary</span>}
                    <div className="secondary-line" style={{ marginTop: 4 }}>{r.export_blocked ? `${r.export_blocked} · ` : ""}{r.evidence_detail || ""}</div>
                  </td>
                  <td className="small">
                    {r.person_source?.startsWith("http") ? <a href={r.person_source} target="_blank" rel="noreferrer">person</a>
                      : r.person_source ? <span className="muted">{r.person_source.replace(/^sheet:/, "")}</span> : null}
                    {r.origin_url?.startsWith("http") && <> · <a href={r.origin_url} target="_blank" rel="noreferrer">email</a></>}
                  </td>
                  <td>
                    <div className="btn-row">
                      {["ready", "exported", "parked"].includes(r.state) && <button className="btn small ghost" onClick={() => act(r.id, "recheck")}>Re-check</button>}
                      {r.state !== "suppressed" && <button className="btn small ghost" onClick={() => act(r.id, "suppress")}>Suppress</button>}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {data && data.total > data.per && (
        <div className="pager">
          <span>Page {page} of {Math.ceil(data.total / data.per)}</span>
          <div className="btn-row">
            <button className="btn small" disabled={page <= 1} onClick={() => setPage(page - 1)}>‹ Prev</button>
            <button className="btn small" disabled={page * data.per >= data.total} onClick={() => setPage(page + 1)}>Next ›</button>
          </div>
        </div>
      )}
    </div>
  );
}
