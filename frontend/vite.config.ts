import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Built assets are served by the tri-agent-bridge daemon (and loaded by the
// native WKWebView shell from disk), so all asset URLs must be relative.
export default defineConfig({
  base: "./",
  plugins: [react()],
  build: {
    outDir: "../web/dist",
    emptyOutDir: true,
    target: "safari16",
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8765",
        changeOrigin: true,
        // Keep SSE streams unbuffered through the dev proxy.
        ws: false,
      },
    },
  },
});
