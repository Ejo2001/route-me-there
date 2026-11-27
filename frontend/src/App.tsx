import { AnimatePresence, motion } from "framer-motion";
import { Loader2 } from "lucide-react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth";
import { Navbar } from "./components/Navbar";
import { ToastProvider } from "./components/ui/toast";
import { TooltipProvider } from "./components/ui/tooltip";
import { useRealtimeEvents } from "./hooks/useRealtimeEvents";
import { RealtimeContext, useRealtime } from "./realtime";
import Backends from "./pages/Backends";
import Dashboard from "./pages/Dashboard";
import KioskTopology from "./pages/KioskTopology";
import Login from "./pages/Login";
import RoutesPage from "./pages/RoutesPage";
import SecurityAndLogs from "./pages/SecurityAndLogs";
import Settings from "./pages/Settings";
import Setup from "./pages/Setup";
import UsersPage from "./pages/Users";
import { api, isAdmin } from "./lib/api";
import { isFramed, safeRedirectPath } from "./lib/utils";

function FullscreenSpinner() {
  return (
    <div className="flex h-full min-h-screen items-center justify-center bg-background">
      <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
    </div>
  );
}

function RequireAuth() {
  const { user, loading, needsSetup } = useAuth();
  const location = useLocation();
  if (loading) return <FullscreenSpinner />;
  if (needsSetup) return <Navigate to="/setup" replace />;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <RealtimeProvider />;
}

/** A rejected handshake may mean the session ended (logout in another tab, expiry): a 401 here sends the page to
 * /login through the api client's unauthorized handler instead of retrying the socket forever. */
const recheckSession = () => void api.auth.me().catch(() => {});

/** One realtime connection for every signed-in page. */
function RealtimeProvider() {
  const realtime = useRealtimeEvents({ enabled: true, onHandshakeFailed: recheckSession });
  return (
    <RealtimeContext.Provider value={realtime}>
      <Outlet />
    </RealtimeContext.Provider>
  );
}

function AuthenticatedShell() {
  const realtime = useRealtime();
  const location = useLocation();
  return (
    <div className="flex min-h-screen flex-col bg-background">
      <Navbar connected={realtime.connected} />
      <main className="mx-auto w-full max-w-[1600px] flex-1 px-4 pb-10 pt-6 sm:px-6 lg:px-8">
        <AnimatePresence mode="wait">
          <motion.div
            key={location.pathname}
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            transition={{ duration: 0.18, ease: "easeOut" }}
          >
            <Outlet />
          </motion.div>
        </AnimatePresence>
      </main>
    </div>
  );
}

function RequireAdmin() {
  const { user } = useAuth();
  if (!isAdmin(user)) return <Navigate to="/" replace />;
  return <Outlet />;
}

function PublicOnly() {
  const { user, loading, needsSetup } = useAuth();
  const location = useLocation();
  if (loading) return <FullscreenSpinner />;
  if (needsSetup && location.pathname !== "/setup") return <Navigate to="/setup" replace />;
  // back to the page that asked for the login (e.g. /kioskTopology on a wall display)
  if (user) return <Navigate to={safeRedirectPath((location.state as { from?: unknown } | null)?.from)} replace />;
  return <Outlet />;
}

/** Inside another page's frame (a Home Assistant dashboard) RMT is the kiosk and nothing else. The server lets only
 * /kioskTopology be framed, but in-app navigation (Lock / Exit Kiosk goes to /login) loads no new page, so every other
 * route leads back to the kiosk here: the admin UI is never drawn inside a frame (clickjacking). */
function KioskOnlyInFrames() {
  if (isFramed()) return <Navigate to="/kioskTopology" replace />;
  return <Outlet />;
}

export default function App() {
  return (
    <AuthProvider>
      <TooltipProvider delayDuration={200}>
        <ToastProvider>
          <Routes>
            <Route element={<KioskOnlyInFrames />}>
              <Route element={<PublicOnly />}>
                <Route path="/login" element={<Login />} />
                <Route path="/setup" element={<Setup />} />
              </Route>
              <Route element={<RequireAuth />}>
                <Route element={<AuthenticatedShell />}>
                  <Route path="/" element={<Dashboard />} />
                  <Route path="/backends" element={<Backends />} />
                  <Route path="/routes" element={<RoutesPage />} />
                  <Route path="/security" element={<SecurityAndLogs />} />
                  <Route element={<RequireAdmin />}>
                    <Route path="/users" element={<UsersPage />} />
                    <Route path="/settings" element={<Settings />} />
                  </Route>
                </Route>
              </Route>
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
            {/* full-screen wall display: its own passcode lock and read-only session, never the admin session */}
            <Route path="/kioskTopology" element={<KioskTopology />} />
          </Routes>
        </ToastProvider>
      </TooltipProvider>
    </AuthProvider>
  );
}
