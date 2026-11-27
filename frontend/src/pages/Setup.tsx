import { AnimatePresence, motion } from "framer-motion";
import { ArrowRight, CheckCircle2, Database, Loader2, Server, ShieldCheck, XCircle } from "lucide-react";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth";
import { Logo } from "@/components/Navbar";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, type DatabaseConfig, type DatabaseEngine, type DatabaseTestResult } from "@/lib/api";
import { cn } from "@/lib/utils";

const ENGINES: Array<{ value: DatabaseEngine; title: string; hint: string; port: number | null }> = [
  { value: "sqlite", title: "SQLite", hint: "Default — single-file local database, recommended for home / standalone", port: null },
  { value: "postgresql", title: "PostgreSQL", hint: "Production / Kubernetes / HA", port: 5432 },
  { value: "mysql", title: "MySQL / MariaDB", hint: "Production / Kubernetes / HA", port: 3306 },
];

interface DbForm {
  engine: DatabaseEngine;
  host: string;
  port: string;
  database: string;
  username: string;
  password: string;
  useUri: boolean;
  uri: string;
}

export function toDatabaseConfig(form: DbForm): DatabaseConfig {
  if (form.engine === "sqlite") return { engine: "sqlite" };
  if (form.useUri) return { engine: form.engine, uri: form.uri.trim() };
  return {
    engine: form.engine,
    host: form.host.trim(),
    port: form.port.trim() ? Number(form.port) : ENGINES.find((e) => e.value === form.engine)?.port ?? null,
    database: form.database.trim(),
    username: form.username.trim(),
    password: form.password,
  };
}

const SETUP_CODE_MISSING = "Enter the setup code from the RMT log first.";

export default function Setup() {
  const { needsSetup, loading, setup, setupInfo } = useAuth();
  const navigate = useNavigate();
  const [step, setStep] = useState<0 | 1>(0);
  const [db, setDb] = useState<DbForm>({ engine: "sqlite", host: "", port: "", database: "rmt", username: "rmt", password: "", useUri: false, uri: "" });
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ config: string; result: DatabaseTestResult } | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [gatewayName, setGatewayName] = useState("RMT Gateway");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [setupCode, setSetupCode] = useState("");

  const forced = Boolean(setupInfo?.database_url_forced);
  useEffect(() => {
    if (forced) setStep(1);
  }, [forced]);

  if (!loading && !needsSetup) return <Navigate to="/login" replace />;

  const config = useMemo(() => toDatabaseConfig(db), [db]);
  const configKey = JSON.stringify(config);
  const needsTest = db.engine !== "sqlite";
  const tested = testResult?.config === configKey && testResult.result.ok;
  const strength = password.length >= 16 ? 3 : password.length >= 12 ? 2 : password.length >= 8 ? 1 : 0;

  const updateDb = <K extends keyof DbForm>(key: K, value: DbForm[K]) => setDb((f) => ({ ...f, [key]: value }));
  const chooseEngine = (engine: DatabaseEngine) => {
    const port = ENGINES.find((e) => e.value === engine)?.port;
    setDb((f) => ({ ...f, engine, port: port ? String(port) : "" }));
    setError(null);
  };

  const codeMissing = () => {
    if (setupCode.trim()) return false;
    setError(SETUP_CODE_MISSING);
    return true;
  };

  const testConnection = async () => {
    if (codeMissing()) return;
    setTesting(true);
    setError(null);
    try {
      const result = await api.auth.testDatabase(config, setupCode.trim());
      setTestResult({ config: configKey, result });
    } catch (err) {
      setTestResult({ config: configKey, result: { ok: false, engine: db.engine, detail: err instanceof ApiError ? err.message : "Unable to reach the server.", server_version: null, latency_ms: null } });
    } finally {
      setTesting(false);
    }
  };

  const continueToAccount = () => {
    setError(null);
    if (codeMissing()) return;
    if (needsTest && !tested) return setError("Test the database connection before continuing.");
    setStep(1);
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (codeMissing()) return;
    if (username.trim().length < 3) return setError("Username must be at least 3 characters.");
    if (password.length < 8) return setError("Password must be at least 8 characters.");
    if (password !== confirm) return setError("Passwords do not match.");
    setBusy(true);
    try {
      await setup({ username: username.trim(), password, gateway_name: gatewayName.trim() || "RMT Gateway", database: forced ? { engine: "sqlite" } : config }, setupCode.trim());
      navigate("/", { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to reach the server.");
    } finally {
      setBusy(false);
    }
  };

  const STEPS = ["Database storage", "Admin account"];

  return (
    <div className="relative flex min-h-screen items-center justify-center overflow-hidden bg-background px-4 py-10">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 opacity-70 animate-gradient-drift"
        style={{
          backgroundImage:
            "radial-gradient(55% 55% at 15% 15%, rgba(52,211,153,0.2), transparent 60%), radial-gradient(45% 45% at 85% 25%, rgba(34,211,238,0.18), transparent 60%), radial-gradient(55% 55% at 50% 95%, rgba(129,140,248,0.14), transparent 60%)",
          backgroundSize: "200% 200%",
        }}
      />
      <div aria-hidden className="pointer-events-none absolute inset-0 bg-grid opacity-40" />
      <div className="absolute right-4 top-4">
        <ThemeToggle />
      </div>
      <Card className="relative w-full max-w-2xl overflow-hidden p-0 shadow-2xl shadow-black/20">
        <div className="flex items-center justify-between border-b border-border px-7 py-4">
          <Logo />
          <ol className="flex items-center gap-2 text-xs text-muted-foreground" aria-label="Setup progress">
            {STEPS.map((label, i) => (
              <li key={label} className="flex items-center gap-2">
                <span className={`flex h-5 w-5 items-center justify-center rounded-full text-[11px] font-semibold ${i <= step ? "bg-emerald-500 text-zinc-950" : "bg-muted"}`}>{i + 1}</span>
                <span className={i === step ? "text-foreground" : ""}>{label}</span>
                {i === 0 && <span className="mx-1 h-px w-6 bg-border" />}
              </li>
            ))}
          </ol>
        </div>
        <div className="grid gap-1.5 border-b border-border px-7 py-4">
          <Label htmlFor="setup-code">Setup code</Label>
          <Input
            id="setup-code"
            className="font-mono uppercase sm:w-72"
            autoComplete="off"
            spellCheck={false}
            value={setupCode}
            onChange={(e) => setSetupCode(e.target.value)}
            placeholder="XXXX-XXXX-XXXX-XXXX"
          />
          <p className="text-xs text-muted-foreground">
            RMT prints it in its log while no admin account exists (<code className="font-mono">docker logs rmt</code>, <code className="font-mono">kubectl logs deploy/rmt -n rmt</code>): it proves you run this server.
          </p>
        </div>
        <AnimatePresence mode="wait" initial={false}>
          {step === 0 ? (
            <motion.div key="database" initial={{ opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: -24 }} transition={{ duration: 0.2 }} className="grid gap-5 p-7">
              <div>
                <h1 className="text-2xl font-semibold tracking-tight">Welcome to RMT — where should it store its data?</h1>
                <p className="mt-1 text-sm text-muted-foreground">Servers, routing rules, API keys and request logs live here. You can start with SQLite and move to PostgreSQL or MySQL later via DATABASE_URL.</p>
              </div>
              <div role="radiogroup" aria-label="Database engine" className="grid gap-2 sm:grid-cols-3">
                {ENGINES.map((engine) => (
                  <button
                    key={engine.value}
                    type="button"
                    role="radio"
                    aria-checked={db.engine === engine.value}
                    onClick={() => chooseEngine(engine.value)}
                    className={cn("rounded-lg border p-3 text-left transition-colors hover:bg-accent/60", db.engine === engine.value ? "border-emerald-500/60 bg-emerald-500/10 ring-1 ring-emerald-500/40" : "border-border")}
                  >
                    <Database className={cn("h-4 w-4", db.engine === engine.value ? "text-emerald-500" : "text-muted-foreground")} />
                    <div className="mt-2 text-sm font-medium">{engine.title}</div>
                    <div className="mt-0.5 text-[11px] text-muted-foreground">{engine.hint}</div>
                  </button>
                ))}
              </div>

              {db.engine !== "sqlite" && (
                <div className="grid gap-4 rounded-lg border border-border bg-background/40 p-4">
                  <div className="flex items-center justify-between">
                    <div className="text-sm font-medium">{ENGINES.find((e) => e.value === db.engine)?.title} connection</div>
                    <label className="flex items-center gap-2 text-xs text-muted-foreground">
                      <Switch checked={db.useUri} onCheckedChange={(v) => updateDb("useUri", v)} aria-label="Use a full connection URI" /> Full connection URI
                    </label>
                  </div>
                  {db.useUri ? (
                    <div className="grid gap-1.5">
                      <Label htmlFor="db-uri">Connection URI</Label>
                      <Input id="db-uri" className="font-mono" value={db.uri} onChange={(e) => updateDb("uri", e.target.value)} placeholder={db.engine === "postgresql" ? "postgresql://rmt:password@db.example.com:5432/rmt" : "mysql://rmt:password@db.example.com:3306/rmt"} />
                    </div>
                  ) : (
                    <div className="grid gap-3 sm:grid-cols-6">
                      <div className="grid gap-1.5 sm:col-span-4">
                        <Label htmlFor="db-host">Host</Label>
                        <Input id="db-host" value={db.host} onChange={(e) => updateDb("host", e.target.value)} placeholder="db.example.com" />
                      </div>
                      <div className="grid gap-1.5 sm:col-span-2">
                        <Label htmlFor="db-port">Port</Label>
                        <Input id="db-port" className="font-mono" inputMode="numeric" value={db.port} onChange={(e) => updateDb("port", e.target.value.replace(/\D/g, ""))} />
                      </div>
                      <div className="grid gap-1.5 sm:col-span-2">
                        <Label htmlFor="db-name">Database name</Label>
                        <Input id="db-name" value={db.database} onChange={(e) => updateDb("database", e.target.value)} />
                      </div>
                      <div className="grid gap-1.5 sm:col-span-2">
                        <Label htmlFor="db-user">Username</Label>
                        <Input id="db-user" autoComplete="off" value={db.username} onChange={(e) => updateDb("username", e.target.value)} />
                      </div>
                      <div className="grid gap-1.5 sm:col-span-2">
                        <Label htmlFor="db-pass">Password</Label>
                        <Input id="db-pass" type="password" autoComplete="new-password" value={db.password} onChange={(e) => updateDb("password", e.target.value)} />
                      </div>
                    </div>
                  )}
                  <div className="flex flex-wrap items-center gap-3">
                    <Button type="button" variant="secondary" onClick={() => void testConnection()} disabled={testing}>
                      {testing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Server className="h-4 w-4" />} Test Database Connection
                    </Button>
                    {testResult && testResult.config === configKey && (
                      <span role="status" className={cn("flex items-center gap-1.5 text-xs", testResult.result.ok ? "text-emerald-500" : "text-red-500")}>
                        {testResult.result.ok ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
                        {testResult.result.detail}
                        {testResult.result.server_version ? ` · ${testResult.result.server_version.split(" ").slice(0, 2).join(" ")}` : ""}
                      </span>
                    )}
                  </div>
                </div>
              )}
              {error && (
                <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500">
                  {error}
                </div>
              )}
              <div className="flex justify-end">
                <Button size="lg" onClick={continueToAccount} disabled={needsTest && !tested}>
                  Continue <ArrowRight className="h-4 w-4" />
                </Button>
              </div>
            </motion.div>
          ) : (
            <motion.form key="account" initial={{ opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: -24 }} transition={{ duration: 0.2 }} className="grid gap-5 p-7" onSubmit={onSubmit} noValidate>
              <div>
                <h1 className="text-2xl font-semibold tracking-tight">Create the admin account</h1>
                <p className="mt-1 text-sm text-muted-foreground">
                  {forced ? "The database is configured through DATABASE_URL. " : db.engine === "sqlite" ? "Using the built-in SQLite database. " : `Using ${ENGINES.find((e) => e.value === db.engine)?.title}. `}
                  Passwords are hashed with Argon2 and you'll be signed in immediately.
                </p>
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="grid gap-1.5 sm:col-span-2">
                  <Label htmlFor="su-user">Username</Label>
                  <Input id="su-user" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="admin" autoFocus />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="su-pass">Password</Label>
                  <Input id="su-pass" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
                  <div className="flex gap-1" aria-hidden>
                    {[1, 2, 3].map((n) => (
                      <span key={n} className={`h-1 flex-1 rounded-full ${strength >= n ? (strength === 3 ? "bg-emerald-500" : "bg-amber-400") : "bg-muted"}`} />
                    ))}
                  </div>
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="su-confirm">Confirm password</Label>
                  <Input id="su-confirm" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
                </div>
                <div className="grid gap-1.5 sm:col-span-2">
                  <Label htmlFor="su-gateway">Gateway display name</Label>
                  <Input id="su-gateway" value={gatewayName} onChange={(e) => setGatewayName(e.target.value)} placeholder="RMT Gateway" />
                  <p className="text-xs text-muted-foreground">Shown on the Unified API Endpoint banner, e.g. "Homelab AI Gateway". You can rename it any time.</p>
                </div>
              </div>
              {error && (
                <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500">
                  {error}
                </div>
              )}
              <div className="flex items-center justify-between">
                <Button type="button" variant="ghost" onClick={() => setStep(0)} disabled={busy || forced}>
                  Back
                </Button>
                <Button type="submit" size="lg" disabled={busy || !username || !password || !confirm}>
                  {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
                  Create account & sign in
                </Button>
              </div>
            </motion.form>
          )}
        </AnimatePresence>
      </Card>
    </div>
  );
}
