import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { CircleCheck, CircleX, Download, FileCheck2, ShieldCheck, Upload } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Sheet } from "@/components/ui/dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Dl, JsonBlock, Select, Table, Tabs, TabsContent, TabsList, TabsTrigger, Td, Th } from "@/components/ui/controls";
import { CopyButton, Mono } from "@/components/data/badges";
import { EmptyState, ErrorState, InlineError, LoadingRows } from "@/components/feedback/states";
import { useSingleProject, useVisibleProjects } from "@/hooks/useScope";
import { useAudit, type AuditFilter } from "@/services/api/queries";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import { api } from "@/services/api/client";
import type { AuditEvent, AuditPage as AuditPageT, AuditVerify } from "@/services/api/types";
import { formatCount, formatDateTime } from "@/utils/format";
import { INTEGRITY_NOTE, verifyEvidence, type VerifyResult } from "@/utils/evidence";

export function AuditPage() {
  return (
    <>
      <PageHeader title="Audit & Evidence" description="The hash-chained audit log of every administrative action, and exportable evidence packages for a project's requests." />
      <PageBody>
        <Tabs defaultValue="log">
          <TabsList>
            <TabsTrigger value="log">Audit log</TabsTrigger>
            <TabsTrigger value="evidence">Evidence packages</TabsTrigger>
          </TabsList>
          <TabsContent value="log" className="mt-5 space-y-5">
            <ChainCheck />
            <AuditLog />
          </TabsContent>
          <TabsContent value="evidence" className="mt-5 space-y-5">
            <Evidence />
          </TabsContent>
        </Tabs>
      </PageBody>
    </>
  );
}

function ChainCheck() {
  const { me } = useAuth();
  const m = useMutation({ mutationFn: () => api.get<AuditVerify>("/admin/audit/verify", { timeoutMs: 60_000 }) });
  if (!can(me?.role, "admin")) return null;
  const r = m.data;
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Chain integrity</CardTitle>
          <CardDescription>Recomputes every audit event's hash and its link to the previous event, on the gateway.</CardDescription>
        </div>
        <Button size="sm" onClick={() => m.mutate()} loading={m.isPending}>
          <ShieldCheck /> Verify chain
        </Button>
      </CardHeader>
      {m.error ? (
        <CardContent>
          <InlineError>{m.error.message}</InlineError>
        </CardContent>
      ) : r ? (
        <CardContent className="space-y-3">
          {/* Green only when the gateway answered ok: true. */}
          <p className={`flex items-center gap-2 text-sm font-medium ${r.ok ? "text-success" : "text-danger"}`} role="status">
            {r.ok ? <CircleCheck className="size-5" /> : <CircleX className="size-5" />}
            {r.ok ? `Chain intact: ${formatCount(r.checked)} events checked` : "Chain broken"}
          </p>
          <Dl
            items={[
              ["Head", r.head_seq === null ? "—" : `#${r.head_seq}`],
              ["Head hash", r.head_hash ? <Mono key="h" copy>{r.head_hash}</Mono> : "—"],
              ["Keyed (HMAC)", r.keyed ? "yes" : "no: plain SHA-256 chain (detects edits, not a forger with database access)"],
              ["Unchained legacy events", formatCount(r.unchained_legacy)],
            ]}
          />
          {!r.ok ? <JsonBlock value={r} /> : null}
        </CardContent>
      ) : null}
    </Card>
  );
}

function AuditLog() {
  const { me } = useAuth();
  const admin = can(me?.role, "admin");
  const { project, projects } = useSingleProject();
  const { all } = useVisibleProjects();
  const [scope, setScope] = useState<string>(admin ? "global" : "");
  const effective = scope || project?.id || "";
  const [draft, setDraft] = useState<AuditFilter>({});
  const [filter, setFilter] = useState<AuditFilter>({});
  const [stack, setStack] = useState<number[]>([]);
  const before = stack[stack.length - 1] ?? null;
  const q = useAudit(effective || "global", filter, before);
  const [open, setOpen] = useState<AuditEvent | null>(null);
  const names = new Map(all.map((p) => [p.id, p.name]));
  const apply = () => {
    setStack([]);
    setFilter({ ...draft, since: draft.since ? new Date(draft.since).toISOString() : undefined, until: draft.until ? new Date(draft.until).toISOString() : undefined });
  };
  const page: AuditPageT | undefined = q.data;

  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Audit log</CardTitle>
          <CardDescription>Newest first. An action ending in a dot matches a prefix (e.g. "budget.").</CardDescription>
        </div>
      </CardHeader>
      <form
        className="flex flex-wrap items-end gap-2 border-b border-line px-5 py-3"
        onSubmit={(e) => {
          e.preventDefault();
          apply();
        }}
      >
        <label className="text-xs text-muted">
          <span className="mb-1 block">Scope</span>
          <Select
            value={effective}
            onChange={(e) => {
              setScope(e.target.value);
              setStack([]);
            }}
            className="w-56"
          >
            {admin ? <option value="global">All projects and system events</option> : null}
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </Select>
        </label>
        <label className="text-xs text-muted">
          <span className="mb-1 block">Action</span>
          <Input className="w-40" placeholder="e.g. budget." value={draft.action ?? ""} onChange={(e) => setDraft({ ...draft, action: e.target.value || undefined })} />
        </label>
        <label className="text-xs text-muted">
          <span className="mb-1 block">Actor</span>
          <Input className="w-36" placeholder="Any" value={draft.actor ?? ""} onChange={(e) => setDraft({ ...draft, actor: e.target.value || undefined })} />
        </label>
        <label className="text-xs text-muted">
          <span className="mb-1 block">From</span>
          <Input type="datetime-local" className="w-52" value={draft.since ?? ""} onChange={(e) => setDraft({ ...draft, since: e.target.value || undefined })} />
        </label>
        <label className="text-xs text-muted">
          <span className="mb-1 block">To</span>
          <Input type="datetime-local" className="w-52" value={draft.until ?? ""} onChange={(e) => setDraft({ ...draft, until: e.target.value || undefined })} />
        </label>
        <Button type="submit" size="sm">
          Apply
        </Button>
      </form>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !page ? (
        <LoadingRows />
      ) : page.events.length === 0 ? (
        <EmptyState title="No audit events match" />
      ) : (
        <>
          <Table>
            <thead>
              <tr>
                <Th>#</Th>
                <Th>Time</Th>
                <Th>Actor</Th>
                <Th>Action</Th>
                <Th>Target</Th>
                <Th>Project</Th>
              </tr>
            </thead>
            <tbody>
              {page.events.map((e) => (
                <tr key={e.id} className="cursor-pointer hover:bg-card-2/40" onClick={() => setOpen(e)} tabIndex={0} onKeyDown={(k) => k.key === "Enter" && setOpen(e)}>
                  <Td className="font-mono text-2xs text-subtle">{e.seq}</Td>
                  <Td className="whitespace-nowrap text-muted">{formatDateTime(e.created_at)}</Td>
                  <Td>
                    {e.actor}
                    {e.actor_role ? <span className="ml-1.5 text-2xs text-subtle">{e.actor_role}</span> : null}
                  </Td>
                  <Td className="font-mono text-xs">{e.action}</Td>
                  <Td className="max-w-48 truncate font-mono text-2xs text-muted">{e.target ?? ""}</Td>
                  <Td className="max-w-40 truncate text-muted">{e.project_id ? (names.get(e.project_id) ?? e.project_id) : <Badge>system</Badge>}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <div className="flex items-center justify-between border-t border-line px-5 py-3">
            <Button size="sm" variant="ghost" disabled={!stack.length} onClick={() => setStack((s) => s.slice(0, -1))}>
              Newer
            </Button>
            <span className="text-xs text-subtle">{stack.length ? `Page ${stack.length + 1}` : "Latest"}</span>
            <Button size="sm" variant="ghost" disabled={!page.next_before_seq || page.events.length < 50} onClick={() => page.next_before_seq && setStack((s) => [...s, page.next_before_seq!])}>
              Older
            </Button>
          </div>
        </>
      )}
      <Sheet open={!!open} onOpenChange={(v) => !v && setOpen(null)} title={open?.action ?? ""} description={open ? `Event #${open.seq}` : undefined}>
        {open ? (
          <div className="space-y-5">
            <Dl
              items={[
                ["Time", formatDateTime(open.created_at)],
                ["Actor", `${open.actor}${open.actor_role ? ` (${open.actor_role})` : ""}`],
                ["Signed in with", open.auth_method ?? "—"],
                ["Target", <Mono key="t" copy>{open.target}</Mono>],
                ["Project", open.project_id ? (names.get(open.project_id) ?? open.project_id) : "system"],
                ["Hash", <Mono key="h" copy>{open.hash}</Mono>],
                ["Previous hash", <Mono key="p">{open.prev_hash}</Mono>],
              ]}
            />
            <div>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Details</h3>
              <JsonBlock value={open.details} />
            </div>
          </div>
        ) : null}
      </Sheet>
    </Card>
  );
}

function Evidence() {
  const { project, projects, setProject } = useSingleProject();
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [runId, setRunId] = useState("");
  const exp = useMutation({
    mutationFn: async () => {
      const r = await api.download(`/admin/projects/${encodeURIComponent(project!.id)}/evidence`, {
        query: { since: since ? new Date(since).toISOString() : undefined, until: until ? new Date(until).toISOString() : undefined, run_id: runId.trim() || undefined },
      });
      const cd = r.headers.get("Content-Disposition") ?? "";
      const name = /filename="([^"]+)"/.exec(cd)?.[1] ?? `agentvault-evidence-${project!.id}.zip`;
      const url = URL.createObjectURL(r.blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
      return { name, sha: r.headers.get("X-DoW-Manifest-SHA256"), size: r.blob.size };
    },
  });

  return (
    <div className="grid gap-5 xl:grid-cols-2">
      <Card>
        <CardHeader>
          <div>
            <CardTitle>Export a package</CardTitle>
            <CardDescription>A zip of the project's request evidence, lifecycle traces, budgets, approvals, audit events and twin predictions, with a manifest of SHA-256 hashes. No prompts, completions or keys.</CardDescription>
          </div>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              exp.mutate();
            }}
          >
            <div>
              <Label htmlFor="ev-project">Project</Label>
              <Select id="ev-project" value={project?.id ?? ""} onChange={(e) => setProject(e.target.value)} className="w-full">
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <Label htmlFor="ev-since">From (optional)</Label>
                <Input id="ev-since" type="datetime-local" value={since} onChange={(e) => setSince(e.target.value)} />
              </div>
              <div>
                <Label htmlFor="ev-until">To (optional)</Label>
                <Input id="ev-until" type="datetime-local" value={until} onChange={(e) => setUntil(e.target.value)} />
              </div>
            </div>
            <div>
              <Label htmlFor="ev-run">Run id (optional)</Label>
              <Input id="ev-run" value={runId} onChange={(e) => setRunId(e.target.value)} placeholder="All runs" />
            </div>
            <Button type="submit" variant="primary" disabled={!project} loading={exp.isPending}>
              <Download /> Export and download
            </Button>
            {exp.error ? <InlineError>{exp.error.message}</InlineError> : null}
            {exp.data ? (
              <div className="space-y-1 rounded-md border border-line bg-card-2/50 p-3 text-[13px]">
                <p className="text-fg">Downloaded {exp.data.name}</p>
                <p className="flex items-center gap-1 text-muted">
                  Manifest SHA-256: <span className="truncate font-mono text-2xs">{exp.data.sha}</span>
                  {exp.data.sha ? <CopyButton value={exp.data.sha} /> : null}
                </p>
                <p className="text-2xs text-subtle">The export and this hash are recorded in the audit log (evidence.exported).</p>
              </div>
            ) : null}
          </form>
        </CardContent>
      </Card>
      <VerifyPackage />
    </div>
  );
}

function VerifyPackage() {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [matches, setMatches] = useState<AuditEvent[] | null>(null);
  const run = async (f: File) => {
    setBusy(true);
    setError(null);
    setResult(null);
    setMatches(null);
    try {
      const r = await verifyEvidence(f);
      setResult(r);
      // Cross-check: was a package with this manifest hash exported by this gateway?
      const audit = await api.get<AuditPageT>("/admin/audit", { query: { action: "evidence.exported", limit: 500 } }).catch(() => null);
      if (audit) setMatches(audit.events.filter((e) => (e.details as { manifest_sha256?: string } | null)?.manifest_sha256 === r.manifestSha256));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not read this file.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Verify a package</CardTitle>
          <CardDescription>Checks the file in your browser: every file's SHA-256 against the manifest. Nothing is uploaded.</CardDescription>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <label className="flex cursor-pointer flex-col items-center justify-center gap-2 rounded-md border border-dashed border-line-strong bg-canvas px-4 py-8 text-center text-[13px] text-muted hover:border-accent">
          <Upload className="size-5" aria-hidden />
          <span>{file ? file.name : "Choose an evidence .zip"}</span>
          <input
            type="file"
            accept=".zip,application/zip"
            className="sr-only"
            onChange={(e) => {
              const f = e.target.files?.[0] ?? null;
              setFile(f);
              if (f) void run(f);
            }}
          />
        </label>
        {busy ? <LoadingRows rows={2} /> : null}
        {error ? <InlineError>{error}</InlineError> : null}
        {result ? (
          <div className="space-y-3">
            <p className={`flex items-center gap-2 text-sm font-medium ${result.ok ? "text-success" : "text-danger"}`} role="status">
              {result.ok ? <FileCheck2 className="size-5" /> : <CircleX className="size-5" />}
              {result.ok ? `All ${result.files} files match the manifest` : `${result.problems.length} problem(s) found`}
            </p>
            {!result.ok ? (
              <ul className="list-inside list-disc text-[13px] text-danger">
                {result.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            ) : null}
            <Dl items={[["Manifest SHA-256", <Mono key="m" copy>{result.manifestSha256}</Mono>]]} />
            {!result.ok ? null : matches === null ? (
              <FieldHint>Only admins can cross-check the hash against the audit log.</FieldHint>
            ) : matches.length ? (
              <p className="flex items-center gap-2 text-[13px] text-success">
                <CircleCheck className="size-4" /> Export recorded in the audit log by {matches[0]!.actor} at {formatDateTime(matches[0]!.created_at)}
              </p>
            ) : (
              <p className="text-[13px] text-warning">No evidence.exported audit event on this gateway has this manifest hash.</p>
            )}
            <p className="text-2xs text-subtle">{INTEGRITY_NOTE}</p>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
