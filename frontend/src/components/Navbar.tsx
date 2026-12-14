import { motion } from "framer-motion";
import { Activity, KeyRound, LogOut, Route as RouteIcon, Server, Settings, Tv, UserRound, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";
import wordmarkOnDark from "@/assets/rmt-lockup-wordmark-on-dark.svg";
import wordmarkOnLight from "@/assets/rmt-lockup-wordmark-on-light.svg";
import { useAuth } from "@/auth";
import { Avatar } from "@/components/Avatar";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useAppTheme } from "@/hooks/useAppTheme";
import { api, isAdmin } from "@/lib/api";
import { APP_VERSION } from "@/lib/version";

/** Fired by the Settings page when the kiosk switch changes, so the header icon follows at once. */
export const KIOSK_CHANGED_EVENT = "rmt-kiosk-changed";

/** Whether Kiosk Display Mode is enabled (the TV icon is only offered then). */
function useKioskEnabled(admin: boolean): boolean {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    if (!admin) return;
    let live = true;
    const load = () => api.kiosk.status().then((s) => live && setEnabled(s.enabled), () => live && setEnabled(false));
    void load();
    window.addEventListener(KIOSK_CHANGED_EVENT, load);
    return () => {
      live = false;
      window.removeEventListener(KIOSK_CHANGED_EVENT, load);
    };
  }, [admin]);
  return admin && enabled;
}
import { cn } from "@/lib/utils";

const LINKS = [
  { to: "/", label: "Topology", icon: Activity, admin: false },
  { to: "/backends", label: "Backends", icon: Server, admin: false },
  { to: "/routes", label: "Model Routes", icon: RouteIcon, admin: false },
  { to: "/security", label: "API Keys & Logs", icon: KeyRound, admin: false },
  { to: "/users", label: "Users & Access", icon: Users, admin: true },
  { to: "/settings", label: "Settings", icon: Settings, admin: true },
];

export function visibleLinks(admin: boolean) {
  return LINKS.filter((l) => admin || !l.admin);
}

/** The "Route Me There" wordmark: light lines on the dark theme, dark lines on the light theme. */
export function Logo({ className }: { className?: string }) {
  const theme = useAppTheme();
  return (
    <img
      src={theme === "dark" ? wordmarkOnDark : wordmarkOnLight}
      alt="Route Me There"
      data-theme={theme}
      width={150}
      height={36}
      draggable={false}
      className={cn("h-9 w-auto select-none", className)}
    />
  );
}

export function Navbar({ connected }: { connected: boolean }) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const kiosk = useKioskEnabled(isAdmin(user));
  const links = visibleLinks(isAdmin(user));

  return (
    <header className="sticky top-0 z-40 border-b border-border bg-background/80 backdrop-blur supports-[backdrop-filter]:bg-background/60">
      <div className="mx-auto flex h-14 w-full max-w-[1600px] items-center gap-4 px-4 sm:px-6 lg:px-8">
        <Link to="/" aria-label="RMT home" title="Back to the home page" className="group -mx-1.5 flex cursor-pointer items-center rounded-lg px-1.5 py-1 transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400">
          <Logo />
        </Link>
        <span className="-ml-2 hidden select-none text-[11px] font-medium tabular-nums text-muted-foreground sm:inline" data-testid="app-version" title={`Route Me There v${APP_VERSION}`}>
          v{APP_VERSION}
        </span>
        <nav className="ml-2 hidden items-center gap-1 md:flex">
          {links.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                cn(
                  "relative flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium text-muted-foreground transition-colors hover:text-foreground",
                  isActive && "text-foreground",
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon className="h-4 w-4" />
                  {label}
                  {isActive && (
                    <motion.span layoutId="nav-active" className="absolute inset-0 -z-10 rounded-md bg-accent" transition={{ type: "spring", stiffness: 400, damping: 30 }} />
                  )}
                </>
              )}
            </NavLink>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-2">
          <Tooltip>
            <TooltipTrigger asChild>
              <div className="flex items-center gap-2 rounded-full border border-border px-2.5 py-1 text-xs text-muted-foreground">
                <span className="relative flex h-2 w-2">
                  {connected && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />}
                  <span className={cn("relative inline-flex h-2 w-2 rounded-full", connected ? "bg-emerald-400" : "bg-zinc-500")} />
                </span>
                <span className="hidden sm:inline">{connected ? "Live" : "Reconnecting…"}</span>
              </div>
            </TooltipTrigger>
            <TooltipContent>Real-time event stream {connected ? "connected" : "disconnected"}</TooltipContent>
          </Tooltip>
          {kiosk && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon" asChild>
                  <Link to="/kioskTopology" aria-label="Kiosk mode">
                    <Tv className="h-4 w-4" />
                  </Link>
                </Button>
              </TooltipTrigger>
              <TooltipContent>Kiosk mode: full-screen live topology for a wall display</TooltipContent>
            </Tooltip>
          )}
          <ThemeToggle />
          {user && (
            <Avatar
              url={user.avatar_url}
              label={`${user.username} avatar`}
              className="ml-1 h-7 w-7 border border-border"
              fallback={
                <span className="ml-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-border bg-muted text-muted-foreground" data-testid="navbar-avatar-fallback">
                  <UserRound className="h-4 w-4" />
                </span>
              }
            />
          )}
          <div className="hidden items-center gap-2 text-sm sm:flex">
            <span className="text-muted-foreground">{user?.username}</span>
            {user && <span className={cn("rounded-full border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide", isAdmin(user) ? "border-emerald-500/40 text-emerald-500" : "border-border text-muted-foreground")}>{user.role}</span>}
          </div>
          <Button
            variant="ghost"
            size="icon"
            aria-label="Log out"
            onClick={async () => {
              await logout();
              navigate("/login");
            }}
          >
            <LogOut className="h-4 w-4" />
          </Button>
        </div>
      </div>
      <nav className="flex items-center gap-1 overflow-x-auto border-t border-border px-2 py-1 md:hidden">
        {links.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            end={to === "/"}
            className={({ isActive }) =>
              cn("flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium text-muted-foreground", isActive && "bg-accent text-foreground")
            }
          >
            <Icon className="h-3.5 w-3.5" />
            {label}
          </NavLink>
        ))}
      </nav>
    </header>
  );
}
