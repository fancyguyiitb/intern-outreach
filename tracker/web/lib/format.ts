export const STATUS_LABEL: Record<string, string> = {
  null: "Not contacted",
  email_sent: "Emailed",
  followup_sent: "Followed up",
  replied: "Replied",
  interested: "Interested",
  interviewing: "Interviewing",
  offer: "Offer",
  dead_end: "Dead end",
  bounced: "Bounced",
};

export const STATUS_HELP: Record<string, string> = {
  null: "Never emailed. The next 'first email' campaign picks it up.",
  email_sent: "First email sent, no reply yet. The next follow-up campaign picks it up.",
  followup_sent: "Follow-up sent, no reply yet.",
  replied: "They replied: read and decide.",
  interested: "Positive reply.",
  interviewing: "A call, interview or assignment is in progress.",
  offer: "Offer received.",
  dead_end: "Not pursued any more: never emailed again.",
  bounced: "Address bounced or the company's filter blocked it: never emailed again.",
};

export const CATEGORY_LABEL: Record<string, string> = {
  interested: "Interested",
  interview: "Interview",
  referral: "Referral / redirect",
  info_request: "Asked a question",
  not_hiring: "Not hiring",
  rejection: "Rejection",
  unsubscribe: "Asked to stop",
  auto_reply: "Auto reply",
  bounce: "Bounce",
  other: "Other",
};

export const DELIVERY: Record<string, { label: string; icon: string; tone: "good" | "bad" | "warn" | "none" | "replied" }> = {
  not_sent: { label: "Not emailed yet", icon: "–", tone: "none" },
  sent_unseen: { label: "Marked sent, not in Gmail", icon: "?", tone: "warn" },
  delivered: { label: "Delivered", icon: "✓", tone: "good" },
  delayed: { label: "Delayed, Gmail retrying", icon: "⏳", tone: "warn" },
  replied: { label: "Replied", icon: "↩", tone: "replied" },
  bounced_not_found: { label: "Address doesn't exist", icon: "✕", tone: "bad" },
  bounced_blocked: { label: "Blocked by company firewall / filter", icon: "⛔", tone: "bad" },
  bounced_unreachable: { label: "Mail server unreachable", icon: "✕", tone: "bad" },
  bounced_mailbox_full: { label: "Inbox full", icon: "✕", tone: "bad" },
  bounced_other: { label: "Bounced", icon: "✕", tone: "bad" },
};

export function delivery(key: string | null | undefined) {
  return DELIVERY[key || "not_sent"] || { label: key || "", icon: "·", tone: "none" as const };
}

export function fmtDate(iso: string | null | undefined, withTime = false): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const opts: Intl.DateTimeFormatOptions = { day: "numeric", month: "short" };
  if (d.getFullYear() !== new Date().getFullYear()) opts.year = "numeric";
  if (withTime) Object.assign(opts, { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleString(undefined, opts);
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export const pct = (n: number, d: number) => (d ? `${((100 * n) / d).toFixed(n / d < 0.1 ? 1 : 0)}%` : "–");
export const num = (n: number | undefined | null) => (n ?? 0).toLocaleString();
