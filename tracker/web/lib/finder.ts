"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

export interface FinderAgent {
  name: string; pid: number | null; kind: string; status: string; heartbeat: string | null; beat_s: number | null;
  alive: boolean; done: number; errors: number; restarts: number; last_error: string | null;
}
export interface FinderStage {
  stage: string; queued?: number; running?: number; failed?: number; done?: number; dead?: number; done_1h: number; paused: boolean;
}
export interface FinderSource { name: string; last_run: string | null; items: string | null; paused_until: string | null; enabled: boolean }
export interface FinderOverview {
  db: boolean; running: boolean; stopping?: boolean; supervisor_heartbeat?: string | null; supervisor_pid?: string | null;
  paused_all?: boolean; paused_stages?: Record<string, boolean>; port25?: string; port25_checked?: string | null;
  search_paused_until?: string | null; budget_note?: string | null; last_csv?: string | null;
  agents?: FinderAgent[]; stages?: FinderStage[]; companies?: Record<string, number>; contacts?: Record<string, number>;
  levels?: Record<string, number>; people?: Record<string, number>;
  budget?: { openai_month: number; openai_cap: number; openai_today: number; ddg_today: number; ddg_cap: number;
             brave_month: number; brave_cap: number; brave_key: boolean };
  sources?: FinderSource[]; errors?: { id: number; stage: string; entity_type: string; entity_id: number; status: string; attempts: number; last_error: string; updated_at: string }[];
  sheet?: { path: string; rows: number; status: Record<string, number> };
  actions?: Record<string, string>;
  llm?: { name: string; model: string; enabled: boolean; free: boolean; down_until: string | null; down_reason: string | null; calls_today: number }[];
}
export interface FinderContact {
  id: number; email: string; state: string; evidence_level: string | null; evidence_detail: string | null; canary: number | null;
  origin: string; origin_url: string | null; priority: number | null; contact_type: string; verified_at: string | null;
  export_blocked: string | null; full_name: string | null; title: string | null; role_bucket: string | null; person_source: string | null;
  person_origin: string | null; company: string; domain: string; company_type: string | null;
}

/** Poll the finder status (its own database, so it is polled rather than pushed). */
export function useFinder(intervalMs = 4000) {
  const [data, setData] = useState<FinderOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  useEffect(() => {
    let alive = true;
    const load = () =>
      api<FinderOverview>("/api/enricher/overview")
        .then((d) => alive && (setData(d), setError(null)))
        .catch((e: Error) => alive && setError(e.message));
    load();
    const t = setInterval(load, intervalMs);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [intervalMs, tick]);
  return { data, error, reload };
}

export const LEVELS: Record<string, { label: string; tip: string; ok: boolean }> = {
  L1: { label: "L1 published", tip: "The address is on the company's own website or an HN post.", ok: true },
  L2: { label: "L2 delivered", tip: "Your tracker already delivered an email to it without a bounce.", ok: true },
  L3: { label: "L3 format proven", tip: "The company's email format is backed by 3+ matching named examples, and nothing in that format has bounced.", ok: true },
  L4: { label: "L4 SMTP verified", tip: "The company's mail server confirmed the mailbox (needs port 25).", ok: true },
  L5: { label: "L5 likely", tip: "Some evidence, not enough: parked, never sent.", ok: false },
  L6: { label: "L6 guess", tip: "Only a generic guess: parked, never sent.", ok: false },
};

export const STAGE_NAMES: Record<string, string> = {
  discover: "Discover companies", resolve_domain: "Find websites", openings: "Careers pages", classify: "Classify companies",
  people: "People (company sites)", people_search: "People (web search)", patterns: "Email formats", verify: "Prove emails",
  export: "Score & export",
};

export const SOURCE_NAMES: Record<string, string> = {
  contacts_sheet: "My contacts sheet", seed_csv: "Company_DB (evidence only)", internshala: "Internshala", naukri: "Naukri",
  funding_news: "Funding news", yc: "YC (India)", hn_hiring: "HN Who's hiring",
};

export function agentLabel(name: string): string {
  if (name === "housekeeping") return "Housekeeping (CSVs, feedback, schedule)";
  const [kind, id] = name.split(":");
  if (kind === "source") return `Source: ${SOURCE_NAMES[id] || id}`;
  if (kind === "stage") return STAGE_NAMES[id] || id;
  return name;
}
