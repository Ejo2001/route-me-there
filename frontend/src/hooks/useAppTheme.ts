import { useEffect, useState } from "react";
import { currentTheme, type Theme } from "@/lib/theme";

/**
 * The theme the app is showing (the `dark` class on <html>), kept current when the toggle flips it. Graphs pass
 * it to React Flow as `colorMode`: "system" would follow the OS instead and put dark node cards on a light page.
 */
export function useAppTheme(): Theme {
  const [theme, setTheme] = useState<Theme>(() => (typeof document === "undefined" ? "dark" : currentTheme()));
  useEffect(() => {
    const sync = () => setTheme(currentTheme());
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => observer.disconnect();
  }, []);
  return theme;
}
