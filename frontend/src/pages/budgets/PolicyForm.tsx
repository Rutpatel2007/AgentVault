import { useMemo, useState, type ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Checkbox, Select, Textarea } from "@/components/ui/controls";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ActionBadge } from "@/components/data/badges";
import { InlineError } from "@/components/feedback/states";
import { api } from "@/services/api/client";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import type { LadderAction, ProjectDetail } from "@/services/api/types";

// The project's policy, grouped by the ladder stage each field drives. Saved with PATCH /admin/projects/{id}
// (admin only), sending only the fields that changed, after a confirmation that lists them.

type Kind = "int" | "usd" | "bool" | "models" | "map" | "effort";
interface Field {
  key: keyof ProjectDetail;
  label: string;
  kind: Kind;
  hint: string;
  nullable?: boolean;
}

const STAGES: Array<{ action: LadderAction; title: string; fields: Field[] }> = [
  { action: "WARN", title: "Warn", fields: [{ key: "warn_at_pct", label: "Warn at (% of a budget)", kind: "int", hint: "Requests still go through, with a warning, once a budget passes this share.", nullable: true }] },
  { action: "THROTTLE", title: "Throttle", fields: [{ key: "key_requests_per_minute", label: "Requests per minute per key", kind: "int", hint: "Above this rate a key gets 429 with Retry-After.", nullable: true }] },
  {
    action: "CLAMP",
    title: "Clamp",
    fields: [
      { key: "allow_clamp", label: "Reduce max output tokens to fit the remaining budget", kind: "bool", hint: "Instead of refusing a request that would not fit." },
      { key: "min_output_tokens", label: "Never clamp below (tokens)", kind: "int", hint: "Below this the request is refused instead." },
    ],
  },
  { action: "DOWNGRADE", title: "Downgrade", fields: [{ key: "downgrade_models", label: "Cheaper model map", kind: "map", hint: "One per line: expensive-model => cheaper-model. Used when the requested model would not fit.", nullable: true }] },
  {
    action: "HOLD",
    title: "Hold for approval",
    fields: [
      { key: "approval_ttl_s", label: "Approval request expires after (seconds)", kind: "int", hint: "A pending approval that nobody answers expires.", nullable: true },
      { key: "approval_max_extension_usd", label: "Largest extension an approver may grant (USD)", kind: "usd", hint: "Empty: no cap beyond the parent budgets.", nullable: true },
    ],
  },
  {
    action: "BLOCK",
    title: "Block (always on)",
    fields: [
      { key: "agent_budget_usd", label: "Default budget per agent (USD)", kind: "usd", hint: "Every new agent gets this total limit.", nullable: true },
      { key: "run_budget_usd", label: "Default budget per run (USD)", kind: "usd", hint: "Every new run gets this total limit.", nullable: true },
      { key: "run_request_limit", label: "Default requests per run", kind: "int", hint: "Stops runaway loops.", nullable: true },
      { key: "key_daily_budget_usd", label: "Daily budget per API key (USD)", kind: "usd", hint: "", nullable: true },
      { key: "key_daily_new_scopes", label: "New runs or agents per key per day", kind: "int", hint: "Stops run-ID rotation.", nullable: true },
      { key: "run_child_limit", label: "Child runs per run", kind: "int", hint: "Stops fan-out.", nullable: true },
      { key: "require_run_id", label: "Require a run id (X-DoW-Run) on every request", kind: "bool", hint: "" },
      { key: "allowed_models", label: "Allowed models", kind: "models", hint: "Comma-separated. Empty: any priced model.", nullable: true },
      { key: "max_output_tokens", label: "Max output tokens per request", kind: "int", hint: "" },
      { key: "default_max_output_tokens", label: "Default max output tokens", kind: "int", hint: "Used when the request sets none." },
      { key: "reasoning_effort", label: "Reasoning effort sent to thinking models", kind: "effort", hint: "Bounds hidden reasoning tokens.", nullable: true },
      { key: "reasoning_reserve_tokens", label: "Reasoning tokens to reserve", kind: "int", hint: "Reserved on top of max output for thinking models.", nullable: true },
    ],
  },
];

function toText(v: unknown, kind: Kind): string {
  if (v === null || v === undefined) return "";
  if (kind === "models") return (v as string[]).join(", ");
  if (kind === "map") return Object.entries(v as Record<string, string>).map(([a, b]) => `${a} => ${b}`).join("\n");
  return String(v);
}

function parse(text: string, kind: Kind, f: Field): { value: unknown; error?: string } {
  const t = text.trim();
  if (kind === "bool") return { value: text === "true" };
  if (t === "") return f.nullable ? { value: null } : { value: undefined, error: `${f.label} is required.` };
  if (kind === "int") {
    const n = Number(t);
    return Number.isInteger(n) && n >= 0 ? { value: n } : { value: undefined, error: `${f.label} must be a whole number.` };
  }
  if (kind === "usd") {
    const n = Number(t);
    return Number.isFinite(n) && n >= 0 ? { value: n } : { value: undefined, error: `${f.label} must be an amount in USD.` };
  }
  if (kind === "models") return { value: t.split(",").map((s) => s.trim()).filter(Boolean) };
  if (kind === "map") {
    const out: Record<string, string> = {};
    for (const line of t.split("\n")) {
      if (!line.trim()) continue;
      const [a, b] = line.split("=>").map((s) => s.trim());
      if (!a || !b) return { value: undefined, error: `Write each downgrade as "model => cheaper-model".` };
      out[a] = b;
    }
    return { value: out };
  }
  return { value: t };
}

export function PolicyForm({ project }: { project: ProjectDetail }) {
  const { me } = useAuth();
  const admin = can(me?.role, "admin");
  const qc = useQueryClient();
  const initial = useMemo(() => {
    const o: Record<string, string> = {};
    for (const s of STAGES) for (const f of s.fields) o[f.key] = f.kind === "bool" ? String(Boolean(project[f.key])) : toText(project[f.key], f.kind);
    return o;
  }, [project]);
  const [values, setValues] = useState(initial);
  const [confirm, setConfirm] = useState<Record<string, unknown> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const m = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.patch<ProjectDetail>(`/admin/projects/${encodeURIComponent(project.id)}`, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["usage", project.id] });
      setConfirm(null);
    },
  });

  const changed = Object.keys(values).filter((k) => values[k] !== initial[k]);
  const review = () => {
    setErr(null);
    const body: Record<string, unknown> = {};
    for (const s of STAGES)
      for (const f of s.fields) {
        if (!changed.includes(f.key)) continue;
        const r = parse(values[f.key] ?? "", f.kind, f);
        if (r.error) return setErr(r.error);
        body[f.key] = r.value;
      }
    setConfirm(body);
  };

  return (
    <div className="space-y-4">
      {!admin ? (
        <p className="flex items-center gap-2 text-[13px] text-muted">
          <Lock className="size-4" aria-hidden /> Read only. Only admins can change a project's policy.
        </p>
      ) : null}
      <div className="grid gap-4 xl:grid-cols-2">
      {STAGES.map((s) => (
        <Card key={s.action} className={s.fields.length > 2 ? "xl:col-span-2" : undefined}>
          <CardHeader className="py-3">
            <div className="flex items-center gap-3">
              <ActionBadge action={s.action} />
              <CardTitle>{s.title}</CardTitle>
            </div>
          </CardHeader>
          <CardContent className={s.fields.length > 2 ? "grid gap-4 md:grid-cols-2 xl:grid-cols-3" : "grid gap-4"}>
            {s.fields.map((f) => (
              <PolicyField key={f.key} f={f} value={values[f.key] ?? ""} disabled={!admin} onChange={(v) => setValues((o) => ({ ...o, [f.key]: v }))} changed={changed.includes(f.key)} />
            ))}
          </CardContent>
        </Card>
      ))}
      </div>
      {project.twin_policy ? (
        <Card>
          <CardHeader>
            <div>
              <CardTitle>Digital Twin policy</CardTitle>
              <CardDescription>Set through the API. Runs with no admissible plan are held for a person.</CardDescription>
            </div>
          </CardHeader>
          <CardContent>
            <pre className="overflow-auto font-mono text-xs text-muted">{JSON.stringify(project.twin_policy, null, 2)}</pre>
          </CardContent>
        </Card>
      ) : null}
      {admin ? (
        <div className="sticky bottom-0 flex flex-wrap items-center justify-end gap-3 border-t border-line bg-canvas/90 py-3 backdrop-blur">
          {err ? <InlineError>{err}</InlineError> : null}
          <span className="text-xs text-muted">{changed.length ? `${changed.length} unsaved change${changed.length > 1 ? "s" : ""}` : "No changes"}</span>
          <Button variant="ghost" disabled={!changed.length} onClick={() => setValues(initial)}>
            Discard
          </Button>
          <Button variant="primary" disabled={!changed.length} onClick={review}>
            Review and save
          </Button>
        </div>
      ) : null}
      <ConfirmDialog
        open={!!confirm}
        onOpenChange={(v) => !v && setConfirm(null)}
        title="Apply these policy changes?"
        confirmLabel="Apply"
        tone="primary"
        pending={m.isPending}
        error={m.error?.message}
        onConfirm={() => confirm && m.mutate(confirm)}
      >
        <p>They apply to the next request in {project.name} and are recorded in the audit log.</p>
        <ul className="space-y-1 rounded-md border border-line bg-canvas p-3 font-mono text-xs">
          {Object.entries(confirm ?? {}).map(([k, v]) => (
            <li key={k}>
              <span className="text-muted">{k}</span>: <span className="text-fg">{JSON.stringify(v)}</span>
            </li>
          ))}
        </ul>
      </ConfirmDialog>
    </div>
  );
}

function PolicyField({ f, value, onChange, disabled, changed }: { f: Field; value: string; onChange: (v: string) => void; disabled: boolean; changed: boolean }) {
  const id = `pol-${f.key}`;
  let control: ReactNode;
  if (f.kind === "bool") return <Checkbox id={id} checked={value === "true"} onChange={(v) => onChange(String(v))} label={f.label} hint={f.hint} disabled={disabled} />;
  if (f.kind === "map") control = <Textarea id={id} value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} placeholder="gemini-2.5-pro => gemini-2.5-flash" className="font-mono text-xs" />;
  else if (f.kind === "effort")
    control = (
      <Select id={id} value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} className="w-full">
        <option value="">Not set (provider default)</option>
        {["none", "minimal", "low", "medium", "high"].map((e) => (
          <option key={e} value={e}>
            {e}
          </option>
        ))}
      </Select>
    );
  else control = <Input id={id} value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} inputMode={f.kind === "usd" ? "decimal" : f.kind === "int" ? "numeric" : undefined} placeholder={f.nullable ? "Not set" : undefined} />;
  return (
    <div>
      <Label htmlFor={id}>
        {f.label}
        {changed ? <span className="ml-2 text-2xs text-accent">changed</span> : null}
      </Label>
      {control}
      {f.hint ? <FieldHint>{f.hint}</FieldHint> : null}
    </div>
  );
}
