import { KeyRound, Loader2, Pencil, Plus, ShieldCheck, Trash2, UserRound } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useAuth, useOptionalAuth } from "@/auth";
import { AclEditor, aclSummary, isAllAcl, LimitInput, type AclOption } from "@/components/AclEditor";
import { Avatar, AvatarUpload } from "@/components/Avatar";
import { FieldHint, FormSection, minLengthProblem, problemFor, SubmitBlockers, type FormProblem } from "@/components/FormHints";
import { TokenSplit } from "@/components/TokenSplit";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { aclModelOptions, NO_SERVERS_HINT, pruneAllowedModels } from "@/lib/acl";
import { allKnownModels, api, ApiError, type Backend, type Route, type UserInput, type UserPatch, type UserRole, type UserWithUsage } from "@/lib/api";
import { cn, formatNumber, timeAgo } from "@/lib/utils";

const EMPTY: UserInput = {
  username: "",
  password: "",
  role: "user",
  is_active: true,
  can_create_keys: true,
  can_manage_routes: false,
  can_manage_backends: false,
  allowed_backends: ["*"],
  allowed_models: ["*"],
  rate_limit_rpm: null,
  rate_limit_rph: null,
  rate_limit_rpd: null,
  token_limit_hour: null,
  token_limit_day: null,
  token_limit_week: null,
  token_limit_month: null,
};

function fromUser(u: UserWithUsage): UserInput {
  return { ...EMPTY, ...u, password: "" };
}

/** Consumption bar: used vs limit (or just the count when unlimited). */
export function UsageBar({ label, used, limit }: { label: string; used: number; limit: number | null }) {
  const pct = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  const tone = !limit ? "bg-cyan-500/70" : pct >= 100 ? "bg-red-500" : pct >= 80 ? "bg-amber-500" : "bg-emerald-500";
  return (
    <div className="grid gap-0.5 text-[11px]" title={limit ? `${used} of ${limit}` : `${used} (unlimited)`}>
      <div className="flex justify-between gap-2 text-muted-foreground">
        <span>{label}</span>
        <span className="font-mono">
          {formatNumber(used)}
          {limit ? ` / ${formatNumber(limit)}` : ""}
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-muted">
        <div className={cn("h-full rounded-full transition-all", tone)} style={{ width: limit ? `${pct}%` : used ? "100%" : "0%" }} />
      </div>
    </div>
  );
}

const USERNAME_RE = /^[A-Za-z0-9._@-]+$/;

/** Every reason the user form cannot be submitted (empty list = valid). Mirrors the backend's rules. */
export function userFormProblems(form: UserInput, editing: boolean, takenUsernames: string[] = []): FormProblem[] {
  const problems: FormProblem[] = [];
  const name = form.username.trim();
  if (!editing) {
    if (!name) problems.push({ field: "username", message: "Enter a username" });
    else if (name.length < 3) problems.push({ field: "username", message: minLengthProblem("Username", name, 3)! });
    else if (!USERNAME_RE.test(name)) problems.push({ field: "username", message: "Username may only contain letters, digits, dots, dashes, underscores and @" });
    else if (takenUsernames.includes(name)) problems.push({ field: "username", message: `A user named "${name}" already exists` });
    const short = minLengthProblem("Password", form.password, 8);
    if (short) problems.push({ field: "password", message: short });
  }
  if (form.role !== "admin") {
    if (!isAllAcl(form.allowed_backends) && form.allowed_backends.length === 0) problems.push({ field: "allowed_backends", message: "Custom server access is selected but no server is ticked: pick at least one or switch to All servers" });
    if (!isAllAcl(form.allowed_models) && form.allowed_models.length === 0) problems.push({ field: "allowed_models", message: "Custom model access is selected but no model is ticked: pick at least one or switch to All models" });
  }
  return problems;
}

/** The role icon shown where a user has no avatar. */
function UserAvatarFallback({ admin, className }: { admin: boolean; className?: string }) {
  return <div className={cn("flex shrink-0 items-center justify-center rounded-full", admin ? "bg-emerald-500/15 text-emerald-500" : "bg-cyan-500/15 text-cyan-500", className)}>{admin ? <ShieldCheck className="h-4 w-4" /> : <UserRound className="h-4 w-4" />}</div>;
}

export function UserModal({ open, onOpenChange, user, backends, models, routes = [], takenUsernames, onSaved, onAvatarChanged }: { open: boolean; onOpenChange: (o: boolean) => void; user: UserWithUsage | null; backends: Backend[]; models: string[]; routes?: Route[]; takenUsernames: string[]; onSaved: () => void; onAvatarChanged?: (user: UserWithUsage) => void }) {
  const auth = useOptionalAuth();
  const [form, setForm] = useState<UserInput>(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // Saved at once by its own endpoint (not by "Save"), so it is tracked apart from the form.
  const [avatarUrl, setAvatarUrl] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setForm(user ? fromUser(user) : EMPTY);
      setError(null);
      setAvatarUrl(user?.avatar_url ?? null);
    }
  }, [open, user]);
  // The response is the stored state: the preview, the table row and (for your own account) the header take it at once.
  const avatarSaved = (updated: UserWithUsage) => {
    setAvatarUrl(updated.avatar_url ?? null);
    onAvatarChanged?.(updated);
    auth?.updateUser(updated);
  };
  const set = <K extends keyof UserInput>(k: K, v: UserInput[K]) => setForm((f) => ({ ...f, [k]: v }));
  const backendOptions: AclOption[] = backends.map((b) => ({ value: String(b.id), label: b.name, hint: b.provider_type }));
  // "Allowed models" follows "Allowed servers": only what the ticked servers host or custom routes send there.
  const modelOptions: AclOption[] = aclModelOptions(form.allowed_backends, backends, routes, models);
  const noServers = !isAllAcl(form.allowed_backends) && form.allowed_backends.length === 0;
  const setServers = (next: string[]) => setForm((f) => ({ ...f, allowed_backends: next, allowed_models: pruneAllowedModels(f.allowed_models, next, backends, routes, models) }));
  const isAdminRole = form.role === "admin";
  const problems = userFormProblems(form, Boolean(user), takenUsernames);

  const submit = async () => {
    if (problems.length) return;
    setError(null);
    setSaving(true);
    try {
      if (user) {
        const patch: UserPatch = { ...form };
        delete (patch as Partial<UserInput>).username;
        delete (patch as Partial<UserInput>).password;
        await api.users.update(user.id, patch);
      } else {
        await api.users.create({ ...form, username: form.username.trim() });
      }
      onSaved();
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save user");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{user ? `Edit ${user.username}` : "Create user"}</DialogTitle>
          <DialogDescription>Standard users log in to manage their own API keys and see their own traffic, within the access and quotas you set here.</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-4"
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <FormSection step={1} title="Account & role" description="Who this is and whether they administer RMT.">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid content-start gap-1.5">
                <Label htmlFor="u-name">Username</Label>
                <Input id="u-name" value={form.username} onChange={(e) => set("username", e.target.value)} disabled={Boolean(user)} placeholder="alice" autoFocus={!user} aria-invalid={Boolean(problemFor(problems, "username"))} aria-describedby="u-name-hint" />
                <FieldHint id="u-name-hint" message={problemFor(problems, "username")} />
              </div>
              {user && (
                <div className="grid content-start gap-1.5">
                  <Label htmlFor="u-avatar">Avatar</Label>
                  <AvatarUpload
                    id="u-avatar"
                    url={avatarUrl}
                    label={`${user.username} avatar`}
                    fallback={<UserAvatarFallback admin={user.role === "admin"} className="h-12 w-12" />}
                    onUpload={async (file) => avatarSaved(await api.users.uploadAvatar(user.id, file))}
                    onRemove={async () => avatarSaved(await api.users.removeAvatar(user.id))}
                  />
                </div>
              )}
              {!user && (
                <div className="grid content-start gap-1.5">
                  <div className="flex items-baseline justify-between">
                    <Label htmlFor="u-pass">Password</Label>
                    <span className={cn("font-mono text-[11px]", form.password.length >= 8 ? "text-emerald-500" : "text-muted-foreground")} data-testid="password-counter">
                      {form.password.length}/8
                    </span>
                  </div>
                  <Input id="u-pass" type="password" value={form.password} onChange={(e) => set("password", e.target.value)} autoComplete="new-password" aria-invalid={Boolean(problemFor(problems, "password"))} aria-describedby="u-pass-hint" />
                  <FieldHint id="u-pass-hint" message={problemFor(problems, "password")} />
                </div>
              )}
              <div className="grid content-start gap-1.5">
                <Label>Role</Label>
                <div className="flex rounded-md border border-border p-0.5 text-sm" role="radiogroup" aria-label="Role">
                  {(["user", "admin"] as UserRole[]).map((r) => (
                    <button key={r} type="button" role="radio" aria-checked={form.role === r} onClick={() => set("role", r)} className={cn("flex-1 rounded px-3 py-1.5 font-medium capitalize", form.role === r ? (r === "admin" ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "bg-cyan-500/15 text-cyan-600 dark:text-cyan-400") : "text-muted-foreground hover:text-foreground")}>
                      {r}
                    </button>
                  ))}
                </div>
                <p className="text-xs text-muted-foreground">{isAdminRole ? "Admins have every permission, all servers and models, and no quotas." : "Standard users are limited by the permissions, access and quotas below."}</p>
              </div>
              <div className="grid content-start gap-1.5">
                <Label htmlFor="u-active">Account status</Label>
                <label className="flex h-9 items-center gap-2.5 text-sm">
                  <Switch id="u-active" checked={form.is_active} onCheckedChange={(v) => set("is_active", v)} aria-label="Account active" /> {form.is_active ? "Active" : "Disabled (cannot log in, keys rejected)"}
                </label>
              </div>
            </div>
          </FormSection>

          {!isAdminRole && (
            <FormSection step={2} title="Permissions & access" description="What they may change in the UI and which servers and models their keys can reach.">
              <div className="grid gap-2 sm:grid-cols-3">
                {(
                  [
                    ["can_create_keys", "Create API keys", "Make and manage their own keys"],
                    ["can_manage_routes", "Manage Model Routes", "Edit routing rules and flows"],
                    ["can_manage_backends", "Manage Backends", "Add, edit and wake servers"],
                  ] as Array<[keyof UserInput, string, string]>
                ).map(([k, label, hint]) => (
                  <label key={k} className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-border bg-card px-3 py-2.5 text-sm hover:bg-accent/40">
                    <Checkbox checked={Boolean(form[k])} onCheckedChange={(c) => set(k, Boolean(c) as never)} aria-label={label} className="mt-0.5" />
                    <span>
                      <span className="font-medium">{label}</span>
                      <span className="block text-xs text-muted-foreground">{hint}</span>
                    </span>
                  </label>
                ))}
              </div>
              <div className="mt-4 grid gap-5 lg:grid-cols-2">
                <div className="grid content-start gap-1.5">
                  <AclEditor label="Allowed servers" allLabel="All servers" options={backendOptions} value={form.allowed_backends} onChange={setServers} emptyHint="Add backend servers first." testId="acl-backends" />
                </div>
                <div className="grid content-start gap-1.5">
                  <AclEditor label="Allowed models" allLabel="All models" options={modelOptions} value={form.allowed_models} onChange={(v) => set("allowed_models", v)} allowCustom customPlaceholder="model name or alias" emptyHint={noServers ? NO_SERVERS_HINT : "No discovered models yet; type a name."} testId="acl-models" />
                </div>
              </div>
            </FormSection>
          )}

          {!isAdminRole && (
            <FormSection step={3} title="Rate & token quotas" description="Empty = unlimited. Quotas cover all of the user's API keys together; going over returns HTTP 429 with Retry-After.">
              <div className="grid gap-5">
                <fieldset className="grid gap-2">
                  <legend className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Rate limits</legend>
                  <div className="grid gap-4 sm:grid-cols-3">
                    <LimitInput id="u-rpm" label="Requests / min" value={form.rate_limit_rpm} onChange={(v) => set("rate_limit_rpm", v)} />
                    <LimitInput id="u-rph" label="Requests / hour" value={form.rate_limit_rph} onChange={(v) => set("rate_limit_rph", v)} />
                    <LimitInput id="u-rpd" label="Requests / day" value={form.rate_limit_rpd} onChange={(v) => set("rate_limit_rpd", v)} />
                  </div>
                </fieldset>
                <fieldset className="grid gap-2">
                  <legend className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Token quotas (prompt + completion)</legend>
                  <div className="grid grid-cols-2 gap-4">
                    <LimitInput id="u-th" label="Tokens / hour" value={form.token_limit_hour} onChange={(v) => set("token_limit_hour", v)} />
                    <LimitInput id="u-td" label="Tokens / day" value={form.token_limit_day} onChange={(v) => set("token_limit_day", v)} />
                    <LimitInput id="u-tw" label="Tokens / week" value={form.token_limit_week} onChange={(v) => set("token_limit_week", v)} />
                    <LimitInput id="u-tm" label="Tokens / month" value={form.token_limit_month} onChange={(v) => set("token_limit_month", v)} />
                  </div>
                </fieldset>
              </div>
            </FormSection>
          )}

          {error && (
            <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500">
              {error}
            </div>
          )}
          <DialogFooter className="items-end gap-3 sm:justify-between">
            <SubmitBlockers problems={problems} className="mr-auto" />
            <div className="ml-auto flex shrink-0 gap-2">
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
                Cancel
              </Button>
              <Button type="submit" disabled={saving || problems.length > 0}>
                {saving && <Loader2 className="h-4 w-4 animate-spin" />} {user ? "Save changes" : "Create user"}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ResetPasswordDialog({ user, onOpenChange, onDone }: { user: UserWithUsage | null; onOpenChange: (o: boolean) => void; onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setPassword("");
    setError(null);
  }, [user]);
  return (
    <Dialog open={user !== null} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>Reset password for {user?.username}</DialogTitle>
          <DialogDescription>The user will need the new password at their next login. Existing sessions stay valid until they expire.</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-3"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!user) return;
            setSaving(true);
            try {
              await api.users.resetPassword(user.id, password);
              onDone();
              onOpenChange(false);
            } catch (err) {
              setError(err instanceof ApiError ? err.message : "Could not reset password");
            } finally {
              setSaving(false);
            }
          }}
        >
          <div className="grid gap-1.5">
            <Label htmlFor="rp-pass">New password</Label>
            <Input id="rp-pass" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus autoComplete="new-password" />
            <FieldHint message={minLengthProblem("Password", password, 8)} />
          </div>
          {error && <div role="alert" className="text-sm text-red-500">{error}</div>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving || password.length < 8}>
              {saving && <Loader2 className="h-4 w-4 animate-spin" />} Reset password
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export default function UsersPage() {
  const { toast } = useToast();
  const { user: me } = useAuth();
  const [users, setUsers] = useState<UserWithUsage[]>([]);
  const [backends, setBackends] = useState<Backend[]>([]);
  const [routes, setRoutes] = useState<Route[]>([]);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<UserWithUsage | null>(null);
  const [resetting, setResetting] = useState<UserWithUsage | null>(null);
  const [deleting, setDeleting] = useState<UserWithUsage | null>(null);

  const load = useCallback(async () => {
    try {
      const [u, b, r] = await Promise.all([api.users.list(), api.backends.list(), api.routes.list().catch(() => [] as Route[])]);
      setUsers(u);
      setBackends(b);
      setRoutes(r);
    } catch (err) {
      toast({ title: "Failed to load users", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    } finally {
      setLoading(false);
    }
  }, [toast]);
  useEffect(() => {
    void load();
    const timer = setInterval(() => void load(), 15_000);
    return () => clearInterval(timer);
  }, [load]);

  const models = useMemo(() => allKnownModels(backends, routes), [backends, routes]);
  const backendOptions: AclOption[] = useMemo(() => backends.map((b) => ({ value: String(b.id), label: b.name })), [backends]);
  const modelOptions: AclOption[] = useMemo(() => models.map((m) => ({ value: m, label: m })), [models]);

  const toggleActive = async (u: UserWithUsage, active: boolean) => {
    try {
      await api.users.update(u.id, { is_active: active });
      await load();
    } catch (err) {
      toast({ title: `Could not update ${u.username}`, description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  };

  const remove = async () => {
    if (!deleting) return;
    try {
      await api.users.remove(deleting.id);
      toast({ title: `Deleted ${deleting.username}`, variant: "success" });
      setDeleting(null);
      await load();
    } catch (err) {
      toast({ title: "Delete failed", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  };

  return (
    <div className="grid grid-cols-1 gap-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Users & Access (ACL)</h1>
          <p className="text-sm text-muted-foreground">Create users, assign allowed servers and models, set feature permissions and request/token quotas.</p>
        </div>
        <Button
          onClick={() => {
            setEditing(null);
            setModalOpen(true);
          }}
        >
          <Plus className="h-4 w-4" /> New user
        </Button>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading…
        </div>
      ) : (
        <Card className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead>Permissions</TableHead>
                <TableHead>Access</TableHead>
                <TableHead className="min-w-[200px]">Token quotas</TableHead>
                <TableHead className="min-w-[150px]">Tokens (all-time)</TableHead>
                <TableHead className="text-right">Requests</TableHead>
                <TableHead>Last login</TableHead>
                <TableHead>Active</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {users.map((u) => {
                const admin = u.role === "admin";
                return (
                  <TableRow key={u.id} className={cn(!u.is_active && "opacity-60")} data-testid="user-row">
                    <TableCell>
                      <div className="flex items-center gap-2">
                        <Avatar url={u.avatar_url} label={`${u.username} avatar`} fallback={<UserAvatarFallback admin={admin} className="h-8 w-8" />} className="h-8 w-8" />
                        <div>
                          <div className="flex items-center gap-1.5 font-medium">
                            {u.username}
                            {u.id === me?.id && <Badge variant="muted">you</Badge>}
                          </div>
                          <Badge variant={admin ? "success" : "info"} className="mt-0.5 uppercase">
                            {u.role}
                          </Badge>
                        </div>
                      </div>
                    </TableCell>
                    <TableCell className="text-xs">
                      {admin ? (
                        <span className="text-muted-foreground">everything</span>
                      ) : (
                        <div className="flex flex-wrap gap-1">
                          {u.can_create_keys && <Badge variant="muted">keys</Badge>}
                          {u.can_manage_routes && <Badge variant="muted">routes</Badge>}
                          {u.can_manage_backends && <Badge variant="muted">backends</Badge>}
                          {!u.can_create_keys && !u.can_manage_routes && !u.can_manage_backends && <span className="text-muted-foreground">view only</span>}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {admin ? (
                        "all servers · all models"
                      ) : (
                        <>
                          <div>{aclSummary(u.allowed_backends, backendOptions, "servers")}</div>
                          <div className="font-mono">{aclSummary(u.allowed_models, modelOptions, "models")}</div>
                        </>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="grid gap-1.5">
                        <UsageBar label="hour" used={u.usage.tokens_last_hour} limit={u.token_limit_hour} />
                        <UsageBar label="day" used={u.usage.tokens_last_day} limit={u.token_limit_day} />
                        <UsageBar label="week" used={u.usage.tokens_last_week} limit={u.token_limit_week} />
                        <UsageBar label="month" used={u.usage.tokens_last_month} limit={u.token_limit_month} />
                      </div>
                    </TableCell>
                    <TableCell>
                      <TokenSplit prompt={u.usage.prompt_tokens_total ?? 0} completion={u.usage.completion_tokens_total ?? 0} total={u.usage.tokens_total} />
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      <div>{formatNumber(u.usage.requests_total)}</div>
                      <div className="text-muted-foreground">
                        {u.usage.requests_last_minute}/min{u.rate_limit_rpm ? ` of ${u.rate_limit_rpm}` : ""} · {u.usage.requests_last_day}/day{u.rate_limit_rpd ? ` of ${u.rate_limit_rpd}` : ""}
                      </div>
                      <div className="text-muted-foreground">
                        <KeyRound className="mr-1 inline h-3 w-3" />
                        {u.usage.api_keys} key{u.usage.api_keys === 1 ? "" : "s"}
                      </div>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">{timeAgo(u.last_login_at)}</TableCell>
                    <TableCell>
                      <Switch checked={u.is_active} onCheckedChange={(v) => void toggleActive(u, v)} aria-label={`Toggle ${u.username}`} disabled={u.id === me?.id} />
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1">
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          aria-label={`Edit ${u.username}`}
                          onClick={() => {
                            setEditing(u);
                            setModalOpen(true);
                          }}
                        >
                          <Pencil className="h-3.5 w-3.5" />
                        </Button>
                        <Button variant="ghost" size="icon-sm" aria-label={`Reset password for ${u.username}`} onClick={() => setResetting(u)}>
                          <KeyRound className="h-3.5 w-3.5" />
                        </Button>
                        <Button variant="ghost" size="icon-sm" aria-label={`Delete ${u.username}`} className="text-red-500 hover:text-red-500" disabled={u.id === me?.id} onClick={() => setDeleting(u)}>
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </Card>
      )}

      <UserModal
        open={modalOpen}
        onOpenChange={setModalOpen}
        user={editing}
        backends={backends}
        models={models}
        routes={routes}
        takenUsernames={users.map((u) => u.username)}
        onSaved={() => void load()}
        onAvatarChanged={(saved) => setUsers((list) => list.map((u) => (u.id === saved.id ? { ...u, avatar_url: saved.avatar_url ?? null } : u)))}
      />
      <ResetPasswordDialog user={resetting} onOpenChange={(o) => !o && setResetting(null)} onDone={() => toast({ title: "Password reset", variant: "success" })} />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.username ?? "user"}?`}
        description="Their API keys are removed immediately; request logs are kept without the user reference."
        confirmLabel="Delete"
        destructive
        onConfirm={remove}
      />
    </div>
  );
}
