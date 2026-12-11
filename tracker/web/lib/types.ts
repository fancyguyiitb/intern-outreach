export type Status =
  | "null" | "email_sent" | "followup_sent" | "replied" | "interested" | "interviewing" | "offer" | "dead_end" | "bounced";

export interface ContactRow {
  email: string;
  name: string;
  company: string;
  sheet: string;
  row_idx: number;
  status: string;
  status_source: "csv" | "auto" | "manual";
  csv_pending: number;
  sent_count: number;
  last_sent_at: string | null;
  reply_count: number;
  last_reply_at: string | null;
  needs_action: number;
  category: string | null;
  sentiment: string | null;
  score: number | null;
  summary: string | null;
  next_action: string | null;
  delivery: string | null;
  delivery_detail: string | null;
  variant?: string | null;
}

export interface Contact extends ContactRow {
  notes: string;
  first_sent_at: string | null;
  analyzed_at: string | null;
  new_contacts: string | null;
}

export interface Message {
  msgid: string;
  direction: "out" | "in" | "bounce";
  date: string | null;
  from_addr: string;
  to_addrs: string;
  subject: string;
  body: string | null;
}

export interface ContactDetail {
  contact: Contact;
  messages: Message[];
  draft: { subject: string; body: string; updated_at: string } | null;
  sent_emails: { kind: string; variant: string; subject: string; body: string; sent_at: string; mode: string }[];
}

export interface Style {
  key: string;
  name: string;
  enabled: boolean;
  instructions: string;
}

export interface VariantStat {
  variant: string;
  sent: number;
  bounced: number;
  replied: number;
  positive: number;
  dead_end: number;
  followed_up: number;
}

export interface ContactList {
  total: number;
  page: number;
  page_size: number;
  rows: ContactRow[];
}

export interface Stats {
  total: number;
  contacted: number;
  replied: number;
  human_replied: number;
  reply_rate: number;
  positive: number;
  interviewing: number;
  offer: number;
  dead_end: number;
  bounced: number;
  awaiting_followup: number;
  followup_sent: number;
  cold: number;
  needs_action: number;
  not_contacted: number;
  by_status: Record<string, number>;
  by_sheet: { sheet: string; total: number; contacted: number; replied: number; positive: number }[];
  categories: { category: string; n: number }[];
  recent: (Pick<ContactRow, "email" | "name" | "company" | "status" | "category" | "sentiment" | "summary" | "last_reply_at" | "needs_action">)[];
  weekly: { week: string; out: number; in: number }[];
  delivery: Record<string, number>;
  variants: VariantStat[];
  active_batches: number;
  oldest_message: string | null;
  synced_at: string;
  imported_at: string;
}

export interface Settings {
  gmail: string;
  test_email: string;
  env_test_mode: boolean;
  env_dry_run: boolean;
  default_subject: string;
  followup_subject: string;
  resume: string | null;
  openai: boolean;
  sheets: string[];
  statuses: string[];
  categories: string[];
  cold_days: number;
  followup_after_days: number;
  batch_size: number;
  delivery_labels: Record<string, string>;
}

export interface Job {
  id: number;
  kind: string;
  running: boolean;
  started: string;
  lines: string[];
  total_lines: number;
  result: unknown;
  error: string | null;
  stop_requested?: boolean;
  progress?: {
    phase?: "starting" | "connecting" | "writing" | "sending" | "waiting" | "done" | "stopped" | "failed";
    total?: number;
    done?: number;
    sent?: number;
    failed?: number;
    written?: number;
    current?: { row: number; email: string; company: string; variant: string } | null;
  };
}

export type BatchStatus = "preparing" | "ready" | "scheduled" | "sending" | "paused" | "done" | "cancelled";
export type BatchEmailStatus = "pending" | "written" | "sent" | "failed" | "skipped" | "cancelled";
export type BatchCounts = Record<BatchEmailStatus, number> & { total: number };

export interface Batch {
  id: number;
  created_at: string;
  name: string;
  sheet: string;
  kind: "send" | "followup";
  style: string;
  subject: string;
  mode: "live" | "test" | "dry";
  status: BatchStatus;
  scheduled_at: string | null;
  window_min: number | null;
  note: string | null;
  counts: BatchCounts;
  next_at?: string | null;
  last_at?: string | null;
  last_sent_at?: string | null;
}

export interface BatchEmail {
  id: number;
  contact_email: string;
  row: number;
  name: string;
  company: string;
  variant: string;
  subject: string | null;
  status: BatchEmailStatus;
  send_at: string | null;
  sent_at: string | null;
  error: string | null;
  body?: string | null;
  html?: string | null;
}

export interface BatchDetail extends Batch {
  emails: BatchEmail[];
  log: { id: number; ts: string; line: string }[];
  min_gap: number;
}
