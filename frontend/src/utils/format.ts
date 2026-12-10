// Display formatting. Money is stored by the gateway in integer micro-USD; admin views give USD rounded to 6 places.

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
const usdPrecise = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 6 });

/** USD for display. Small amounts keep up to 6 decimals so a $0.000107 charge never reads as $0.00. */
export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (value !== 0 && Math.abs(value) < 1) return usdPrecise.format(value);
  return usd.format(value);
}

export function microsToUsd(micros: number | null | undefined): number | null {
  return micros === null || micros === undefined ? null : micros / 1_000_000;
}

const count = new Intl.NumberFormat("en-US");
export function formatCount(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : count.format(value);
}

/** The API's times are UTC. Postgres rows carry an offset; SQLite rows come back without one, so a time with no
 * offset is read as UTC rather than as the viewer's local time. */
export function parseApiDate(iso: string): Date {
  const t = iso.includes("T") ? iso : iso.replace(" ", "T"); // some rows use a space separator
  return new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(t) ? t : `${t}Z`);
}

/** Time of day only, for tables of recent events. */
export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = parseApiDate(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function formatPct(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toFixed(digits)}%`;
}

/** Compact USD for chart axes ($0.0012, $1.2k). */
export function formatUsdAxis(value: number): string {
  if (value === 0) return "$0";
  const a = Math.abs(value);
  if (a >= 1000) return `$${(value / 1000).toFixed(1)}k`;
  if (a >= 1) return `$${value.toFixed(a >= 100 ? 0 : 2)}`;
  return `$${Number(value.toPrecision(2))}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.round(seconds / 360) / 10} h`;
  return `${Math.round(seconds / 8640) / 10} d`;
}

/** Absolute time in the viewer's time zone. */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = parseApiDate(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function formatRelative(iso: string | Date | null | undefined, now: Date = new Date()): string {
  if (!iso) return "—";
  const d = typeof iso === "string" ? parseApiDate(iso) : iso;
  const s = Math.round((now.getTime() - d.getTime()) / 1000);
  if (Number.isNaN(s)) return "—";
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
