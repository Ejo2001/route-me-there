import { motion } from "framer-motion";
import { Activity, KeyRound, LogOut, Route as RouteIcon, Server, Settings, Tv, Users, Waypoints } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api, isAdmin } from "@/lib/api";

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

export function Logo({ className }: { className?: string }) {
  return (
    <div className={cn("flex items-center gap-2.5", className)}>
      <div className="relative flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-emerald-400 to-cyan-500 text-zinc-950 shadow-lg shadow-emerald-500/20 transition-transform group-hover:scale-105">
        <Waypoints className="h-4.5 w-4.5" />
      </div>
      <div className="leading-none">
        <div className="text-sm font-bold tracking-tight">RMT</div>
        <div className="text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Route Me There</div>
      </div>
    </div>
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
        <nav className="ml-4 hidden items-center gap-1 md:flex">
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
          <div className="hidden items-center gap-2 pl-1 text-sm sm:flex">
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
