"use client";

import { useEffect, useState } from "react";
import { api, qs } from "@/lib/api";
import { CATEGORY_LABEL, STATUS_LABEL, delivery, fmtDate } from "@/lib/format";
import type { ContactDetail, Message } from "@/lib/types";
import { CategoryChip, DeliveryChip, StatusChip } from "./Chips";
import { useApi, useLive, useUI } from "./Providers";

const SOURCE: Record<string, string> = { csv: "from the sheet", auto: "set by AI / Gmail sync", manual: "set by you" };
const BOUNCE_KIND: Record<string, string> = {
  not_found: "Address doesn't exist",
  blocked: "Blocked by company firewall / filter",
  unreachable: "Mail server unreachable",
  mailbox_full: "Inbox full",
  other: "Bounced",
};

export default function ContactDrawer() {
  const { contact: email, openContact } = useUI();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && openContact(null);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openContact]);
  if (!email) return null;
  return (
    <>
      <div className="scrim" onClick={() => openContact(null)} />
      <aside className="drawer" aria-label="Contact details">
        <DrawerBody email={email} />
      </aside>
    </>
  );
}

function DrawerBody({ email }: { email: string }) {
  const { openContact, toast, confirm } = useUI();
  const { settings } = useLive();
  const { data, error } = useApi<ContactDetail>(`/api/contact${qs({ email })}`);
  const [busy, setBusy] = useState<string | null>(null);

  if (error) return <div className="drawer-body"><div className="errbox">{error}</div></div>;
  if (!data) return <div className="drawer-body muted">Loading…</div>;
  const c = data.contact;
  let suggested: { email: string; name?: string }[] = [];
  try {
    suggested = JSON.parse(c.new_contacts || "[]");
  } catch {
    /* ignore */
  }

  const setStatus = async (status: string) => {
    if (status === c.status) return;
    try {
      const r = await api<{ errors: string[] }>("/api/status", { emails: [c.email], status });
      r.errors.length ? toast(r.errors.join("; "), true) : toast(`Marked ${STATUS_LABEL[status]} (sheet updated)`);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const analyze = async () => {
    setBusy("analyze");
    try {
      await api("/api/analyze", { email: c.email });
      toast("Re-analyzed");
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(null);
    }
  };

  const addContact = async (s: { email: string; name?: string }) => {
    const ok = await confirm({
      title: "Add to sheet?",
      body: (
        <p>
          Add <strong>{s.email}</strong> ({s.name || "no name"}, {c.company}) to <strong>{c.sheet}</strong> as a new contact
          (Status: not contacted)? The next first-email campaign on that sheet will include it.
        </p>
      ),
      ok: "Add",
    });
    if (!ok) return;
    try {
      await api("/api/add_contact", { sheet: c.sheet, name: s.name || "Team", company: c.company, email: s.email });
      toast(`Added ${s.email}`);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const d = delivery(c.delivery);

  return (
    <>
      <div className="drawer-head">
        <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
          <div>
            <h2>{c.name || c.email}</h2>
            <div className="muted">
              {c.company} · <a href={`mailto:${c.email}`}>{c.email}</a>
            </div>
          </div>
          <button className="btn ghost" onClick={() => openContact(null)} aria-label="Close">
            ✕
          </button>
        </div>
      </div>

      <div className="drawer-body">
        <div className="card">
          <h2>Status</h2>
          <div className="sub">
            {SOURCE[c.status_source] || c.status_source}
            {c.csv_pending ? " · waiting to be written to the sheet (close it in Excel)" : " · in sync with the sheet"}
          </div>
          <div className="status-buttons">
            {(settings?.statuses || Object.keys(STATUS_LABEL)).map((s) => (
              <StatusChip key={s} status={s} current={s === c.status} onClick={() => setStatus(s)} />
            ))}
          </div>
        </div>

        <div className="card">
          <h2>What happened to the email</h2>
          <div className="kv" style={{ marginTop: 10 }}>
            <div className="k">Delivery</div>
            <div>
              <DeliveryChip value={c.delivery} detail={c.delivery_detail} />
              {d.tone === "bad" && (
                <div className="small muted" style={{ marginTop: 4 }}>
                  Dead address: excluded from every future campaign.
                </div>
              )}
            </div>
            {c.delivery_detail && (
              <>
                <div className="k">Server response</div>
                <div className="small"><code>{c.delivery_detail}</code></div>
              </>
            )}
            <div className="k">Emails sent</div>
            <div>
              {c.sent_count || 0}
              {c.first_sent_at ? ` · first ${fmtDate(c.first_sent_at)}` : ""}
              {c.last_sent_at && c.sent_count > 1 ? ` · last ${fmtDate(c.last_sent_at)}` : ""}
            </div>
            <div className="k">Replies</div>
            <div>
              {c.reply_count || 0}
              {c.last_reply_at ? ` · last ${fmtDate(c.last_reply_at, true)}` : ""}
            </div>
            <div className="k">Sheet</div>
            <div>
              {c.sheet} · row {c.row_idx + 2}
            </div>
          </div>
        </div>

        {(c.category || c.reply_count > 0) && (
          <div className="card ai-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h2>AI read of the reply</h2>
              <button className="btn small" onClick={analyze} disabled={busy === "analyze" || !settings?.openai}>
                {busy === "analyze" ? "Analyzing…" : "Re-analyze"}
              </button>
            </div>
            {c.category ? (
              <>
                <div className="btn-row" style={{ marginTop: 8 }}>
                  <CategoryChip category={c.category} sentiment={c.sentiment} />
                  <span className="chip">{c.sentiment || "neutral"}{c.score != null ? ` · ${c.score > 0 ? "+" : ""}${c.score.toFixed(1)}` : ""}</span>
                  {c.analyzed_at && <span className="small muted">analyzed {fmtDate(c.analyzed_at, true)}</span>}
                </div>
                <div className="summary">{c.summary}</div>
                {c.next_action && <div className="next"><strong>Next:</strong> {c.next_action}</div>}
                {suggested.length > 0 && (
                  <div style={{ marginTop: 10 }}>
                    <div className="small muted" style={{ marginBottom: 6 }}>They pointed you to:</div>
                    {suggested.map((s) => (
                      <div key={s.email} className="btn-row" style={{ marginBottom: 4 }}>
                        <code>{s.email}</code>
                        {s.name && <span className="small muted">{s.name}</span>}
                        <button className="btn small" onClick={() => addContact(s)}>
                          + Add to {c.sheet}
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </>
            ) : (
              <div className="muted small" style={{ marginTop: 8 }}>Not analyzed yet.</div>
            )}
          </div>
        )}

        {c.reply_count > 0 && <Composer key={c.email} detail={data} />}

        <Notes email={c.email} initial={c.notes} />

        {data.sent_emails.length > 0 && (
          <div className="card">
            <h2>Emails the campaigns sent</h2>
            <div className="sub">The exact text, including AI-written versions{c.variant ? ` · style: ${c.variant}` : ""}.</div>
            <div className="timeline">
              {data.sent_emails.map((s, i) => (
                <details key={i} className="msg out">
                  <summary className="msg-head" style={{ cursor: "pointer" }}>
                    <span>
                      <strong>{s.kind === "send" ? "First email" : "Follow-up"}</strong> · {s.variant} · {s.mode}
                      <div className="msg-subject">{s.subject}</div>
                    </span>
                    <span>{fmtDate(s.sent_at, true)}</span>
                  </summary>
                  <div className="msg-body">{s.body}</div>
                </details>
              ))}
            </div>
          </div>
        )}

        <div>
          <h2 style={{ fontSize: 14, margin: "6px 0 10px" }}>Conversation ({data.messages.length})</h2>
          {data.messages.length === 0 ? (
            <div className="muted small">
              No emails found in Gmail for this address
              {c.status !== "null" ? " (it was sent before the synced window, or in test mode)" : ""}.
            </div>
          ) : (
            <div className="timeline">
              {data.messages
                .slice()
                .reverse()
                .map((m) => (
                  <MessageCard key={m.msgid} m={m} />
                ))}
            </div>
          )}
        </div>
      </div>
    </>
  );
}

function MessageCard({ m }: { m: Message & { bounce_kind?: string } }) {
  const [open, setOpen] = useState(m.direction !== "out");
  const who = m.direction === "out" ? "You" : m.direction === "bounce" ? "Delivery failure" : m.from_addr;
  return (
    <div className={`msg ${m.direction}`}>
      <div className="msg-head">
        <span>
          {m.direction === "out" ? "→ " : m.direction === "bounce" ? "✕ " : "← "}
          <strong>{who}</strong>
          {m.direction === "out" && m.to_addrs ? ` to ${m.to_addrs}` : ""}
        </span>
        <span>{fmtDate(m.date, true)}</span>
      </div>
      <div className="msg-subject" style={{ cursor: "pointer" }} onClick={() => setOpen(!open)}>
        {m.subject || "(no subject)"} {m.body ? <span className="small muted">{open ? "▾" : "▸"}</span> : null}
      </div>
      {m.direction === "bounce" && m.bounce_kind && (
        <div className="small" style={{ color: "var(--bad)", marginTop: 4 }}>{BOUNCE_KIND[m.bounce_kind] || m.bounce_kind}</div>
      )}
      {open && m.body && <div className="msg-body">{m.body}</div>}
      {open && !m.body && m.direction === "out" && <div className="small muted" style={{ marginTop: 6 }}>Your template email.</div>}
    </div>
  );
}

function Notes({ email, initial }: { email: string; initial: string }) {
  const [v, setV] = useState(initial);
  const [saved, setSaved] = useState(true);
  useEffect(() => {
    if (saved) setV(initial);
  }, [initial, saved]);
  const save = () => {
    if (saved) return;
    api("/api/notes", { email, notes: v }).then(() => setSaved(true));
  };
  return (
    <div className="card">
      <h2>Notes</h2>
      <div className="sub">Private, kept in the tracker DB. Saved when you click away.</div>
      <textarea rows={3} value={v} onChange={(e) => { setV(e.target.value); setSaved(false); }} onBlur={save} placeholder="e.g. call on Monday, asked for a project link…" />
    </div>
  );
}

type Mode = "dry" | "test" | "live";

function Composer({ detail }: { detail: ContactDetail }) {
  const { toast, confirm } = useUI();
  const { settings } = useLive();
  const c = detail.contact;
  const lastSubject = [...detail.messages].reverse().find((m) => m.direction === "in")?.subject || "";
  const defaultSubject = lastSubject.toLowerCase().startsWith("re:") ? lastSubject : `Re: ${lastSubject}`;
  const [subject, setSubject] = useState(detail.draft?.subject || defaultSubject);
  const [body, setBody] = useState(detail.draft?.body || "");
  const [dirty, setDirty] = useState(false);
  const [mode, setMode] = useState<Mode>("live");
  const [sending, setSending] = useState(false);

  // a fresh AI draft arrives (re-analyze) while nothing was typed: show it
  useEffect(() => {
    if (!dirty && detail.draft) {
      setSubject(detail.draft.subject);
      setBody(detail.draft.body);
    }
  }, [detail.draft?.updated_at]); // eslint-disable-line react-hooks/exhaustive-deps

  const saveDraft = () =>
    api("/api/draft", { email: c.email, subject, body }).then(() => {
      setDirty(false);
      toast("Draft saved");
    });

  const send = async () => {
    const to = mode === "test" ? settings?.test_email : (detail.messages.filter((m) => m.direction === "in").pop()?.from_addr || c.email);
    if (mode !== "dry") {
      const ok = await confirm({
        title: mode === "live" ? "Send this reply?" : "Send a test copy?",
        body: (
          <p>
            {mode === "live" ? "A real email goes to " : "A test copy goes to "}
            <strong>{to}</strong> from {settings?.gmail}, in the same thread.
          </p>
        ),
        ok: mode === "live" ? "Send reply" : "Send test",
        danger: mode === "live",
      });
      if (!ok) return;
    }
    setSending(true);
    try {
      const r = await api<{ to: string; mode: string }>("/api/reply", {
        email: c.email, subject, body, live: mode !== "dry", test: mode === "test",
      });
      toast(mode === "dry" ? "Dry run: nothing sent" : `Sent to ${r.to}`);
      if (mode === "live") setDirty(false);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setSending(false);
    }
  };

  const handled = (v: boolean) => api("/api/handled", { email: c.email, handled: v }).then(() => toast(v ? "Marked handled" : "Back in Needs reply"));

  return (
    <div className="card composer">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h2>Reply</h2>
        <div className="btn-row">
          {c.needs_action ? (
            <button className="btn small" onClick={() => handled(true)}>✓ Mark handled</button>
          ) : (
            <button className="btn small ghost" onClick={() => handled(false)}>Move back to Needs reply</button>
          )}
        </div>
      </div>
      <div className="sub">
        {detail.draft ? "AI draft, edit freely. " : c.category ? `No draft: the AI judged no reply is needed (${CATEGORY_LABEL[c.category] || c.category}). ` : ""}
        Sent as a reply in the same Gmail thread.
      </div>
      <label className="field" style={{ marginBottom: 8 }}>
        Subject
        <input type="text" value={subject} onChange={(e) => { setSubject(e.target.value); setDirty(true); }} />
      </label>
      <textarea value={body} onChange={(e) => { setBody(e.target.value); setDirty(true); }} placeholder="Write your reply…" />
      <div className="btn-row" style={{ marginTop: 10, justifyContent: "space-between" }}>
        <div className="seg">
          {(["dry", "test", "live"] as Mode[]).map((m) => (
            <button key={m} className={mode === m ? "on" : ""} onClick={() => setMode(m)}>
              {m === "dry" ? "Dry run" : m === "test" ? "Test to me" : "Live"}
            </button>
          ))}
        </div>
        <div className="btn-row">
          <button className="btn" onClick={saveDraft} disabled={!dirty}>Save draft</button>
          <button className={`btn ${mode === "live" ? "danger" : "primary"}`} onClick={send} disabled={sending || !body.trim()}>
            {sending ? "Sending…" : mode === "live" ? "Send reply" : mode === "test" ? "Send test" : "Dry run"}
          </button>
        </div>
      </div>
    </div>
  );
}
