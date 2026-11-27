import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, setUnauthorizedHandler, type SetupInput, type SetupStatus, type User } from "@/lib/api";

interface AuthState {
  user: User | null;
  loading: boolean;
  needsSetup: boolean;
  /** Database information for the first-run wizard (null until setup-status has been fetched). */
  setupInfo: SetupStatus | null;
  login: (username: string, password: string) => Promise<void>;
  /** `setupCode`: the code RMT prints in its log while no admin account exists. */
  setup: (input: SetupInput, setupCode: string) => Promise<void>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
  /** Take the signed-in account as a response returned it (e.g. after an avatar upload); other accounts are ignored. */
  updateUser: (next: User) => void;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [setupInfo, setSetupInfo] = useState<SetupStatus | null>(null);

  const refresh = useCallback(async () => {
    try {
      const status = await api.auth.setupStatus();
      setSetupInfo(status);
      setNeedsSetup(status.needs_setup);
      if (status.needs_setup) {
        setUser(null);
        return;
      }
      setUser(await api.auth.me());
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const updateUser = useCallback((next: User) => setUser((current) => (current && current.id === next.id ? next : current)), []);

  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null));
    return () => setUnauthorizedHandler(null);
  }, []);

  const value = useMemo<AuthState>(
    () => ({
      user,
      loading,
      needsSetup,
      setupInfo,
      refresh,
      updateUser,
      login: async (username, password) => {
        setUser(await api.auth.login(username, password));
      },
      setup: async (input, setupCode) => {
        setUser(await api.auth.setup(input, setupCode));
        setNeedsSetup(false);
      },
      logout: async () => {
        try {
          await api.auth.logout();
        } finally {
          setUser(null);
        }
      },
    }),
    [user, loading, needsSetup, setupInfo, refresh, updateUser],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

/** Like useAuth, but returns null outside an <AuthProvider> (shared widgets rendered standalone). */
export function useOptionalAuth(): AuthState | null {
  return useContext(AuthContext);
}
