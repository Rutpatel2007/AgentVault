import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, UserCog } from "lucide-react";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Modal } from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Checkbox, Select, Table, Td, Th } from "@/components/ui/controls";
import { EmptyState, ErrorState, InlineError, LoadingRows } from "@/components/feedback/states";
import { useOperators } from "@/services/api/queries";
import { useProjects } from "@/hooks/useProjects";
import { api } from "@/services/api/client";
import { ROLE_LABEL } from "@/services/auth/roles";
import type { Operator } from "@/services/api/types";
import { formatDateTime, formatRelative } from "@/utils/format";

// Operator accounts (admin only): GET/POST /admin/operators, PATCH /admin/operators/{id}. Passwords are sent to the
// gateway once and never shown; the gateway hashes them and enforces its own password rules.

type Role = "viewer" | "operator" | "admin";

export function Operators({ selfId }: { selfId: string | null }) {
  const q = useOperators(true);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Operator | null>(null);
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Operators</CardTitle>
          <CardDescription>People who can sign in to this gateway, their role and the projects they can see.</CardDescription>
        </div>
        <Button size="sm" variant="primary" onClick={() => setCreating(true)}>
          <Plus /> Add operator
        </Button>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !q.data ? (
        <LoadingRows rows={3} />
      ) : q.data.length === 0 ? (
        <EmptyState title="No operators yet" icon={<UserCog />}>
          You are signed in with the bootstrap token. Add an admin operator, then sign in as that person.
        </EmptyState>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Username</Th>
              <Th>Role</Th>
              <Th>Projects</Th>
              <Th>Two-factor</Th>
              <Th>Last sign-in</Th>
              <Th>Status</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {q.data.map((o) => (
              <tr key={o.id}>
                <Td>
                  <span className="font-medium">{o.username}</span>
                  {o.id === selfId ? <Badge className="ml-2">you</Badge> : null}
                  {o.display_name ? <div className="text-2xs text-muted">{o.display_name}</div> : null}
                </Td>
                <Td>
                  <Badge tone={o.role === "admin" ? "accent" : "neutral"}>{ROLE_LABEL[o.role]}</Badge>
                </Td>
                <Td className="text-muted">{o.project_ids ? `${o.project_ids.length} project(s)` : "All"}</Td>
                <Td>{o.totp_enabled ? <Badge tone="success">on</Badge> : <Badge>off</Badge>}</Td>
                <Td className="whitespace-nowrap text-muted">{o.last_login_at ? formatRelative(o.last_login_at) : "never"}</Td>
                <Td>
                  {o.disabled ? <Badge tone="danger">disabled</Badge> : o.locked_until ? <Badge tone="warning">locked</Badge> : <Badge tone="success">active</Badge>}
                </Td>
                <Td align="right">
                  <Button size="sm" variant="ghost" onClick={() => setEditing(o)}>
                    Edit
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {creating ? <OperatorDialog onClose={() => setCreating(false)} /> : null}
      {editing ? <OperatorDialog op={editing} self={editing.id === selfId} onClose={() => setEditing(null)} /> : null}
    </Card>
  );
}

function OperatorDialog({ op, self, onClose }: { op?: Operator; self?: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const projects = useProjects();
  const [username, setUsername] = useState(op?.username ?? "");
  const [displayName, setDisplayName] = useState(op?.display_name ?? "");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>(op?.role ?? "viewer");
  const [allProjects, setAllProjects] = useState(!op?.project_ids);
  const [ids, setIds] = useState<string[]>(op?.project_ids ?? []);
  const [disabled, setDisabled] = useState(op?.disabled ?? false);
  const [mfaReset, setMfaReset] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const m = useMutation({
    mutationFn: (body: Record<string, unknown>) => (op ? api.patch(`/admin/operators/${encodeURIComponent(op.id)}`, body) : api.post("/admin/operators", body)),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["operators"] });
      onClose();
    },
  });
  const body = (): Record<string, unknown> => {
    const scope = allProjects ? null : ids;
    if (!op) return { username: username.trim(), password, role, display_name: displayName.trim() || null, project_ids: scope };
    const b: Record<string, unknown> = {};
    if (role !== op.role) b.role = role;
    if (disabled !== op.disabled) b.disabled = disabled;
    if (password) b.password = password;
    if (mfaReset) b.mfa_reset = true;
    if (JSON.stringify(scope) !== JSON.stringify(op.project_ids)) b.project_ids = scope;
    return b;
  };
  const risky = !!op && (disabled !== op.disabled || role !== op.role || mfaReset);
  const save = () => (risky ? setConfirm(true) : m.mutate(body()));
  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title={op ? `Edit ${op.username}` : "Add an operator"}
      description={op ? `Created ${formatDateTime(op.created_at)}${op.created_by ? ` by ${op.created_by}` : ""}` : "They sign in with this username and password, and can turn on two-factor sign-in."}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" onClick={save} loading={m.isPending} disabled={!op && (username.trim().length < 3 || !password)}>
            {op ? "Save" : "Add operator"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {!op ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label htmlFor="op-user">Username</Label>
              <Input id="op-user" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
            </div>
            <div>
              <Label htmlFor="op-name">Display name</Label>
              <Input id="op-name" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
            </div>
          </div>
        ) : null}
        <div>
          <Label htmlFor="op-pass">{op ? "New password (optional)" : "Initial password"}</Label>
          <Input id="op-pass" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
          <FieldHint>The gateway checks its password rules and stores only a hash.</FieldHint>
        </div>
        <div>
          <Label htmlFor="op-role">Role</Label>
          <Select id="op-role" value={role} onChange={(e) => setRole(e.target.value as Role)} className="w-full" disabled={self}>
            <option value="viewer">Viewer: read only</option>
            <option value="operator">Operator: approvals, kill switch, lab runs</option>
            <option value="admin">Admin: everything, including limits, keys and operators</option>
          </Select>
          {self ? <FieldHint>You cannot change your own role.</FieldHint> : null}
        </div>
        <div className="space-y-2">
          <Checkbox id="op-all" checked={allProjects} onChange={setAllProjects} label="Access to every project" hint="Operators limited to some projects cannot open cross-project pages (Live Monitor across projects, approvals, Security Lab)." />
          {!allProjects ? (
            <div className="max-h-40 space-y-1.5 overflow-y-auto rounded-md border border-line p-3">
              {(projects.data ?? []).map((p) => (
                <Checkbox key={p.id} id={`op-p-${p.id}`} checked={ids.includes(p.id)} onChange={(v) => setIds((c) => (v ? [...c, p.id] : c.filter((x) => x !== p.id)))} label={p.name} />
              ))}
            </div>
          ) : null}
        </div>
        {op ? (
          <div className="space-y-2 border-t border-line pt-4">
            <Checkbox id="op-disabled" checked={disabled} onChange={setDisabled} label="Disabled" hint="A disabled operator cannot sign in; their sessions stop working." disabled={self} />
            {op.totp_enabled ? <Checkbox id="op-mfa" checked={mfaReset} onChange={setMfaReset} label="Reset two-factor sign-in" hint="For a lost device. They enrol again at next sign-in." /> : null}
          </div>
        ) : null}
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
      </div>
      <ConfirmDialog open={confirm} onOpenChange={setConfirm} title={`Change ${op?.username ?? ""}'s access?`} confirmLabel="Apply" tone="primary" pending={m.isPending} error={m.error?.message} onConfirm={() => m.mutate(body())}>
        <ul className="list-inside list-disc">
          {op && role !== op.role ? <li>Role: {ROLE_LABEL[op.role]} → {ROLE_LABEL[role]}</li> : null}
          {op && disabled !== op.disabled ? <li>{disabled ? "Disable the account" : "Re-enable the account"}</li> : null}
          {mfaReset ? <li>Reset two-factor sign-in</li> : null}
        </ul>
        <p>Recorded in the audit log.</p>
      </ConfirmDialog>
    </Modal>
  );
}
