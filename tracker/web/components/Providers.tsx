"use client";

import { createContext, ReactNode, useCallback, useContext, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { Job, Settings, Stats } from "@/lib/types";

/* ------------------------------------------------------------------ live data */

interface Live {
  version: number;          // bumps whenever anything in the DB changes (server push)
  connected: boolean;
  stats: Stats | null;
  settings: Settings | null;
  job: Job | null;          // current / last background job, with its full log
  jobVersion: number;       // bumps on every new job or batch log line
}

const MAX_KEEP = 3000; // log lines kept in the page; the full log stays on the server (Copy log copies these)

const LiveCtx = createContext<Live>({ version: 0, connected: false, stats: null, settings: null, job: null, jobVersion: 0 });
export const useLive = () => useContext(LiveCtx);

/** Fetch a GET endpoint and refetch it every time the server reports a change. */
export function useApi<T>(path: string | null) {
  const { version } = useLive();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  useEffect(() => {
    if (!path || version < 1_000_000) return; // wait for the live connection
    let alive = true;
    let retryTimer: ReturnType<typeof setTimeout>;
    setLoading(true);
    api<T>(path)
      .then((d) => {
        if (alive) {
          setData(d);
          setError(null);
        }
      })
      .catch((e: Error) => {
        if (!alive) return;
        setError(e.message);
        retryTimer = setTimeout(() => setTick((t) => t + 1), 3000);
      })
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
      clearTimeout(retryTimer);
    };
  }, [path, version, tick]);
  return { data, error, loading, reload };
}

/* ------------------------------------------------------------------ UI helpers */

interface Confirm {
  title: string;
  body: ReactNode;
  ok?: string;
  danger?: boolean;
}

interface UI {
  openContact: (email: string | null) => void;
  contact: string | null;
  toast: (msg: string, error?: boolean) => void;
  confirm: (c: Confirm) => Promise<boolean>;
  tip: (e: React.MouseEvent | null, html?: ReactNode) => void;
  activityOpen: boolean;
  setActivityOpen: (v: boolean) => void;
}

const UICtx = createContext<UI>(null as unknown as UI);
export const useUI = () => useContext(UICtx);

export default function Providers({ children }: { children: ReactNode }) {
  const [state, setState] = useState({ data: -1, job: -1 });
  const [connected, setConnected] = useState(false);
  // bumps on every (re)connect: the API may have restarted, so everything is fetched again
  const [epoch, setEpoch] = useState(0);
  const [retry, setRetry] = useState(0);
  const [stats, setStats] = useState<Stats | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [job, setJob] = useState<Job | null>(null);

  const [contact, setContact] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState<{ text: string; error: boolean } | null>(null);
  const [dialog, setDialog] = useState<(Confirm & { resolve: (v: boolean) => void }) | null>(null);
  const [tipState, setTipState] = useState<{ x: number; y: number; html: ReactNode } | null>(null);
  const [activityOpen, setActivityOpen] = useState(false);
  const toastTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  // Server push: one EventSource for the whole app. The browser reconnects by itself.
  useEffect(() => {
    let es: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout>;
    const open = () => {
      es = new EventSource("/api/events");
      es.onopen = () => {
        setConnected(true);
        setEpoch((e) => e + 1);
      };
      es.onmessage = (ev) => {
        try {
          setState(JSON.parse(ev.data));
        } catch {
          /* keepalive */
        }
      };
      es.onerror = () => {
        setConnected(false);
        es?.close();
        retry = setTimeout(open, 2000);
      };
    };
    open();
    return () => {
      es?.close();
      clearTimeout(retry);
    };
  }, []);

  const version = epoch * 1_000_000 + Math.max(0, state.data);

  // stats + settings: refetch on every change; if a request fails (API still starting), retry in 2 s
  useEffect(() => {
    if (!epoch) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    Promise.all([api<Stats>("/api/stats"), api<Settings>("/api/settings")])
      .then(([s, st]) => {
        if (!alive) return;
        setStats(s);
        setSettings(st);
      })
      .catch(() => {
        if (alive) timer = setTimeout(() => setRetry((r) => r + 1), 2000);
      });
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [version, epoch, retry]);

  // job log: fetch only the lines we do not have yet (a long campaign has thousands)
  const jobRef = useRef<Job | null>(null);
  const jobBusy = useRef(false);
  const jobAgain = useRef(false);
  useEffect(() => {
    if (!epoch) return;
    const pull = async () => {
      if (jobBusy.current) {
        jobAgain.current = true; // one fetch at a time; catch up right after
        return;
      }
      jobBusy.current = true;
      try {
        const have = jobRef.current;
        const since = have ? have.total_lines : 0;
        let next = await api<(Job & { since?: number }) | null>(`/api/job?since=${since}`);
        if (next && have && next.id === have.id) {
          const keep = have.lines.slice(-(MAX_KEEP - next.lines.length));
          next = { ...next, lines: next.lines.length >= MAX_KEEP ? next.lines.slice(-MAX_KEEP) : keep.concat(next.lines) };
        } else if (next && have && next.id !== have.id && since > 0) {
          next = await api<Job | null>("/api/job?since=0"); // a new job started: load it from the top
        }
        if (next) next = { ...next, lines: next.lines.slice(-MAX_KEEP) };
        jobRef.current = next;
        setJob(next);
      } catch {
        /* retried on the next change */
      } finally {
        jobBusy.current = false;
        if (jobAgain.current) {
          jobAgain.current = false;
          pull();
        }
      }
    };
    pull();
  }, [state.job, epoch]);

  const toast = useCallback((text: string, error = false) => {
    setToastMsg({ text, error });
    clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToastMsg(null), error ? 7000 : 3500);
  }, []);

  const confirm = useCallback(
    (c: Confirm) => new Promise<boolean>((resolve) => setDialog({ ...c, resolve })),
    [],
  );

  const tip = useCallback((e: React.MouseEvent | null, html?: ReactNode) => {
    if (!e || !html) return setTipState(null);
    const x = Math.min(e.clientX + 14, window.innerWidth - 330);
    setTipState({ x, y: e.clientY + 14, html });
  }, []);

  const closeDialog = (v: boolean) => {
    dialog?.resolve(v);
    setDialog(null);
  };

  return (
    <LiveCtx.Provider value={{ version: version + retry * 1000, connected, stats, settings, job, jobVersion: epoch * 1_000_000 + Math.max(0, state.job) }}>
      <UICtx.Provider
        value={{ openContact: setContact, contact, toast, confirm, tip, activityOpen, setActivityOpen }}
      >
        {children}
        {tipState && (
          <div className="tooltip" style={{ left: tipState.x, top: tipState.y }} role="tooltip">
            {tipState.html}
          </div>
        )}
        {toastMsg && <div className={`toast ${toastMsg.error ? "error" : ""}`}>{toastMsg.text}</div>}
        {dialog && (
          <div className="modal-wrap" onClick={() => closeDialog(false)}>
            <div className="modal" onClick={(e) => e.stopPropagation()}>
              <h3>{dialog.title}</h3>
              <div>{dialog.body}</div>
              <div className="modal-actions">
                <button className="btn" onClick={() => closeDialog(false)}>
                  Cancel
                </button>
                <button className={`btn ${dialog.danger ? "danger" : "primary"}`} onClick={() => closeDialog(true)} autoFocus>
                  {dialog.ok || "OK"}
                </button>
              </div>
            </div>
          </div>
        )}
      </UICtx.Provider>
    </LiveCtx.Provider>
  );
}
