import { motion } from "framer-motion";
import { Activity, KeyRound, LogOut, Menu, Route as RouteIcon, Server, Settings, Tv, UserRound, Users, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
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
  { to: "/", label: "Topology", short: "Topology", icon: Activity, admin: false },
  { to: "/backends", label: "Backends", short: "Backends", icon: Server, admin: false },
  { to: "/routes", label: "Model Routes", short: "Routes", icon: RouteIcon, admin: false },
  { to: "/security", label: "API Keys & Logs", short: "Keys & Logs", icon: KeyRound, admin: false },
  { to: "/users", label: "Users & Access", short: "Users", icon: Users, admin: true },
  { to: "/settings", label: "Settings", short: "Settings", icon: Settings, admin: true },
];
type NavItemSpec = (typeof LINKS)[number];

export function visibleLinks(admin: boolean) {
  return LINKS.filter((l) => admin || !l.admin);
}

/**
 * How the links are shown: full labels, short labels, icons only (full name in a tooltip), or behind a menu button.
 * Labels never wrap: the header picks the widest of these that fits.
 */
export type NavMode = "full" | "short" | "icons" | "menu";
export type NavWidths = Record<Exclude<NavMode, "menu">, number>;

/** The widest navigation that fits the space it has (`needs`: each variant's natural width), else the menu button. */
export function fitNavMode(available: number, needs: NavWidths): NavMode {
  if (needs.full <= available) return "full";
  if (needs.short <= available) return "short";
  if (needs.icons <= available) return "icons";
  return "menu";
}

const NAV_ROW = "flex w-max items-center gap-1";
const navItemClass = (iconOnly: boolean) =>
  cn(
    "relative flex shrink-0 items-center gap-2 whitespace-nowrap rounded-md py-1.5 text-sm font-medium text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-emerald-400",
    iconOnly ? "px-2" : "px-3",
  );
const MEASURED = ["full", "short", "icons"] as const;

/**
 * Picks the nav mode: the slot's width against the natural width of each variant, measured from hidden rows built
 * like the real links (system fonts differ per OS, admins have more links). Measured before the first paint, then
 * again whenever the slot or a row changes size (window, zoom, a late font, other links).
 */
function useNavMode(slot: RefObject<HTMLElement>, measure: RefObject<HTMLElement>, linksKey: string): NavMode {
  const [mode, setMode] = useState<NavMode>("full");
  useLayoutEffect(() => {
    const box = measure.current;
    if (!slot.current || !box) return;
    const rows = MEASURED.map((m) => box.querySelector<HTMLElement>(`[data-nav-measure="${m}"]`));
    const width = (el: Element | null) => (el ? el.getBoundingClientRect().width : 0);
    const pick = () => {
      if (!slot.current) return;
      const [full, short, icons] = rows.map((row) => Math.ceil(width(row)));
      setMode(fitNavMode(Math.floor(width(slot.current)), { full, short, icons }));
    };
    pick();
    const observer = new ResizeObserver(pick);
    observer.observe(slot.current);
    for (const row of rows) if (row) observer.observe(row);
    return () => observer.disconnect();
  }, [slot, measure, linksKey]);
  return mode;
}

/** The variants the mode is picked from, out of sight. Labels are CSS content, so no link text is in the DOM twice. */
function NavMeasure({ links, measureRef }: { links: NavItemSpec[]; measureRef: RefObject<HTMLDivElement> }) {
  return (
    <div ref={measureRef} aria-hidden className="pointer-events-none invisible absolute left-0 top-0 h-0 overflow-hidden">
      {MEASURED.map((m) => (
        <div key={m} data-nav-measure={m} className={NAV_ROW}>
          {links.map(({ to, label, short, icon: Icon }) => (
            <span key={to} className={navItemClass(m === "icons")}>
              <Icon className="h-4 w-4" />
              {m !== "icons" && <span data-label={m === "full" ? label : short} className="before:content-[attr(data-label)]" />}
            </span>
          ))}
        </div>
      ))}
    </div>
  );
}

/** One link of the bar; a shortened or icon-only one keeps its full name as its accessible name and in a tooltip. */
function NavItem({ link, mode }: { link: NavItemSpec; mode: Exclude<NavMode, "menu"> }) {
  const { to, label, short, icon: Icon } = link;
  const text = mode === "full" ? label : mode === "short" ? short : null;
  const named = text !== label;
  const item = (
    <NavLink to={to} end={to === "/"} aria-label={named ? label : undefined} className={({ isActive }) => cn(navItemClass(mode === "icons"), isActive && "text-foreground")}>
      {({ isActive }) => (
        <>
          <Icon className="h-4 w-4" />
          {text}
          {isActive && <motion.span layoutId="nav-active" className="absolute inset-0 -z-10 rounded-md bg-accent" transition={{ type: "spring", stiffness: 400, damping: 30 }} />}
        </>
      )}
    </NavLink>
  );
  if (!named) return item;
  // The trigger wraps the link: Radix's Slot would turn NavLink's className function into a string.
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="flex shrink-0">{item}</span>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/** The narrowest mode: a menu button whose panel drops below the header with every link and its full name. */
function NavMenu({ links }: { links: NavItemSpec[] }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const { pathname } = useLocation();
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      button.current?.focus();
    };
    const onPointer = (e: PointerEvent) => {
      const target = e.target as Node;
      if (!panel.current?.contains(target) && !button.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [open]);
  return (
    <>
      <Button ref={button} variant="ghost" size="icon" className="mx-1 shrink-0" aria-label="Navigation menu" aria-expanded={open} aria-controls={open ? "nav-menu" : undefined} onClick={() => setOpen((o) => !o)}>
        {open ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
      </Button>
      {/* positioned against the sticky header, right after its button so Tab walks into it */}
      {open && (
        <div id="nav-menu" ref={panel} className="absolute inset-x-0 top-full border-b border-border bg-background/95 shadow-lg backdrop-blur supports-[backdrop-filter]:bg-background/85" data-testid="nav-menu">
          <ul className="mx-auto grid w-full max-w-[1600px] gap-1 px-4 py-2 sm:px-6 lg:px-8">
            {links.map(({ to, label, icon: Icon }) => (
              <li key={to}>
                <NavLink
                  to={to}
                  end={to === "/"}
                  onClick={() => setOpen(false)}
                  className={({ isActive }) => cn("flex items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-accent/60 hover:text-foreground", isActive && "bg-accent text-foreground")}
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </NavLink>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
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
  const slotRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLDivElement>(null);
  const mode = useNavMode(slotRef, measureRef, links.map((l) => l.to).join());

  return (
    <header className="sticky top-0 z-40 border-b border-border bg-background/80 backdrop-blur supports-[backdrop-filter]:bg-background/60">
      <NavMeasure links={links} measureRef={measureRef} />
      {/* logo, version and the right-hand cluster keep their size; only the links' slot gives way */}
      <div className="mx-auto flex h-14 w-full max-w-[1600px] items-center gap-2 px-4 sm:gap-4 sm:px-6 lg:px-8">
        <Link to="/" aria-label="RMT home" title="Back to the home page" className="group -mx-1.5 flex min-w-[4.5rem] cursor-pointer items-center rounded-lg px-1.5 py-1 transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400">
          <Logo className="h-7 min-w-0 max-w-full object-contain object-left sm:h-9" />
        </Link>
        <span className="-ml-2 hidden shrink-0 select-none whitespace-nowrap text-[11px] font-medium tabular-nums text-muted-foreground sm:inline" data-testid="app-version" title={`Route Me There v${APP_VERSION}`}>
          v{APP_VERSION}
        </span>
        <nav aria-label="Main navigation" className="flex min-w-11 flex-1 items-center self-stretch">
          <div ref={slotRef} className={cn("flex min-w-0 flex-1 items-center self-stretch", mode !== "menu" && "overflow-x-clip")} data-testid="nav-slot" data-mode={mode}>
            {mode === "menu" ? (
              <NavMenu links={links} />
            ) : (
              <div className={NAV_ROW}>
                {links.map((link) => (
                  <NavItem key={link.to} link={link} mode={mode} />
                ))}
              </div>
            )}
          </div>
        </nav>
        <div className="ml-auto flex shrink-0 items-center gap-1 sm:gap-2" data-testid="navbar-user">
          <Tooltip>
            <TooltipTrigger asChild>
              <div className="flex items-center gap-2 rounded-full border border-border px-2.5 py-1 text-xs text-muted-foreground" data-testid="live-indicator">
                <span className="relative flex h-2 w-2">
                  {connected && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />}
                  <span className={cn("relative inline-flex h-2 w-2 rounded-full", connected ? "bg-emerald-400" : "bg-zinc-500")} />
                </span>
                <span className="hidden whitespace-nowrap sm:inline">{connected ? "Live" : "Reconnecting…"}</span>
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
              className="ml-1 h-7 w-7 shrink-0 border border-border"
              fallback={
                <span className="ml-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-border bg-muted text-muted-foreground" title={`${user.username} (${user.role})`} data-testid="navbar-avatar-fallback">
                  <UserRound className="h-4 w-4" />
                </span>
              }
            />
          )}
          <div className="hidden items-center gap-2 text-sm sm:flex">
            <span className="max-w-[10rem] truncate text-muted-foreground" title={user?.username}>
              {user?.username}
            </span>
            {user && <span className={cn("shrink-0 rounded-full border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide", isAdmin(user) ? "border-emerald-500/40 text-emerald-500" : "border-border text-muted-foreground")}>{user.role}</span>}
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
    </header>
  );
}
