import { motion } from "framer-motion";
import { Loader2, LockKeyhole } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth";
import { Logo } from "@/components/Navbar";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { safeRedirectPath } from "@/lib/utils";

export default function Login() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [shakeKey, setShakeKey] = useState(0);
  const [busy, setBusy] = useState(false);

  const fail = (message: string) => {
    setError(message);
    setShakeKey((k) => k + 1);
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await login(username.trim(), password);
      navigate(safeRedirectPath((location.state as { from?: unknown } | null)?.from), { replace: true });
    } catch (err) {
      fail(err instanceof ApiError ? err.message : "Unable to reach the server.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center overflow-hidden bg-background px-4">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 opacity-60 animate-gradient-drift"
        style={{
          backgroundImage:
            "radial-gradient(60% 60% at 20% 20%, rgba(52,211,153,0.18), transparent 60%), radial-gradient(50% 50% at 80% 30%, rgba(34,211,238,0.16), transparent 60%), radial-gradient(60% 60% at 50% 90%, rgba(251,191,36,0.12), transparent 60%)",
          backgroundSize: "200% 200%",
        }}
      />
      <div aria-hidden className="pointer-events-none absolute inset-0 bg-grid opacity-40" />
      <div className="absolute right-4 top-4">
        <ThemeToggle />
      </div>
      <motion.div
        key={shakeKey}
        initial={{ opacity: 0, y: 12 }}
        animate={shakeKey ? { opacity: 1, y: 0, x: [0, -10, 10, -8, 8, -4, 4, 0] } : { opacity: 1, y: 0 }}
        transition={{ duration: shakeKey ? 0.45 : 0.3 }}
        className="relative w-full max-w-sm"
      >
        <Card className="p-7 shadow-2xl shadow-black/20 backdrop-blur">
          <div className="mb-6 flex flex-col items-center gap-3 text-center">
            <Logo />
            <div>
              <h1 className="text-lg font-semibold tracking-tight">Sign in to RMT</h1>
              <p className="mt-1 text-sm text-muted-foreground">LLM router & Wake-on-LAN gateway</p>
            </div>
          </div>
          <form onSubmit={onSubmit} className="grid gap-4" noValidate>
            <div className="grid gap-1.5">
              <Label htmlFor="username">Username</Label>
              <Input id="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="password">Password</Label>
              <Input id="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
            </div>
            {error && (
              <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500">
                {error}
              </div>
            )}
            <Button type="submit" className="mt-1 w-full" disabled={busy || !username || !password}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <LockKeyhole className="h-4 w-4" />}
              Sign in
            </Button>
          </form>
        </Card>
        <p className="mt-4 text-center text-xs text-muted-foreground">Sessions use HttpOnly, SameSite=Strict cookies. Failed attempts are rate limited.</p>
      </motion.div>
    </div>
  );
}
