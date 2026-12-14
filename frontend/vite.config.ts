import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import path from "node:path";

const backend = process.env.RMT_DEV_BACKEND ?? "http://127.0.0.1:8080";
// The web UI's version: package.json, kept equal to backend/pyproject.toml by scripts/bump_version.py.
const { version } = JSON.parse(readFileSync(path.resolve(__dirname, "package.json"), "utf8")) as { version: string };

export default defineConfig({
  plugins: [react()],
  define: {
    __APP_VERSION__: JSON.stringify(version),
  },
  resolve: {
    alias: { "@": path.resolve(__dirname, "./src") },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: backend, changeOrigin: true, secure: false, ws: true },
      "/v1": { target: backend, changeOrigin: true, secure: false },
      "/metrics": { target: backend, changeOrigin: true, secure: false },
      "/healthz": { target: backend, changeOrigin: true, secure: false },
      "/readyz": { target: backend, changeOrigin: true, secure: false },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          flow: ["@xyflow/react"],
          motion: ["framer-motion"],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
