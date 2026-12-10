import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/services/api/client";
import type { MonitorRecord, MonitorResponse } from "@/services/api/types";
import type { MonitorFilter } from "@/services/api/queries";
import { parseApiDate } from "@/utils/format";

// Incremental polling of GET /admin/monitor. The first call loads the newest page; each poll asks only for
// requests created or completed since the previous answer's server_time (minus a small overlap), and merges them by
// request_id, so in-flight rows update in place when they settle. This is polling, not a stream.

const OVERLAP_MS = 2_000;
const MAX_ROWS = 1_000;

export interface Feed {
  rows: MonitorRecord[];
  fresh: Set<string>;
  error: unknown;
  loading: boolean;
  lastUpdated: Date | null;
  polling: boolean;
  loadOlder: () => void;
  olderLoading: boolean;
  olderDone: boolean;
  refresh: () => void;
}

function sortRows(rows: MonitorRecord[]) {
  return rows.sort((a, b) => parseApiDate(b.created_at).getTime() - parseApiDate(a.created_at).getTime());
}

export function useMonitorFeed(filter: MonitorFilter, intervalMs: number | null): Feed {
  const [rows, setRows] = useState<MonitorRecord[]>([]);
  const [fresh, setFresh] = useState<Set<string>>(new Set());
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [olderLoading, setOlderLoading] = useState(false);
  const [olderDone, setOlderDone] = useState(false);
  const cursor = useRef<string | null>(null); // server_time of the last answer
  const inFlight = useRef(false);
  const known = useRef(new Set<string>());
  const filterRef = useRef(filter);

  const poll = useCallback(async (signal?: AbortSignal) => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      const since = cursor.current ? new Date(parseApiDate(cursor.current).getTime() - OVERLAP_MS).toISOString() : undefined;
      const res = await api.get<MonitorResponse>("/admin/monitor", { signal, query: { ...filterRef.current, limit: since ? 500 : 50, since } });
      const first = cursor.current === null;
      cursor.current = res.server_time;
      const added = new Set<string>();
      for (const r of res.requests) {
        if (!known.current.has(r.request_id) && !first) added.add(r.request_id);
        known.current.add(r.request_id);
      }
      setFresh(added);
      setRows((prev) => {
        const byId = new Map(prev.map((r) => [r.request_id, r]));
        for (const r of res.requests) byId.set(r.request_id, r);
        return sortRows([...byId.values()]).slice(0, MAX_ROWS);
      });
      setError(null);
      setLastUpdated(new Date());
      if (first && res.requests.length < 50) setOlderDone(true);
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) setError(e);
    } finally {
      inFlight.current = false;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctl = new AbortController();
    const id = window.setTimeout(() => void poll(ctl.signal), 0);
    return () => {
      window.clearTimeout(id);
      ctl.abort();
    };
  }, [poll]);

  useEffect(() => {
    if (!intervalMs) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") void poll();
    }, intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs, poll]);

  const loadOlder = useCallback(() => {
    const oldest = rows[rows.length - 1];
    if (!oldest) return;
    setOlderLoading(true);
    api
      .get<MonitorResponse>("/admin/monitor", { query: { ...filterRef.current, limit: 50, before: oldest.created_at } })
      .then((res) => {
        setRows((prev) => {
          const byId = new Map(prev.map((r) => [r.request_id, r]));
          for (const r of res.requests) {
            known.current.add(r.request_id);
            if (!byId.has(r.request_id)) byId.set(r.request_id, r);
          }
          return sortRows([...byId.values()]);
        });
        if (res.requests.length < 50) setOlderDone(true);
      })
      .catch(setError)
      .finally(() => setOlderLoading(false));
  }, [rows]);

  return { rows, fresh, error, loading, lastUpdated, polling: !!intervalMs, loadOlder, olderLoading, olderDone, refresh: () => void poll() };
}
