import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vitest/config";

// The console is served by the gateway itself (same origin), so the browser never needs CORS. In development,
// `npm run dev` proxies the API to a gateway on DOW_DEV_BACKEND (default http://127.0.0.1:8000).
const backend = process.env.DOW_DEV_BACKEND ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  // assetsInlineLimit 0: no data: URIs for fonts or images, so the console CSP can keep font-src and img-src strict.
  build: { outDir: "dist", assetsDir: "assets", assetsInlineLimit: 0, sourcemap: false, chunkSizeWarningLimit: 800 },
  server: {
    port: 5173,
    proxy: { "/admin": backend, "/health": backend, "/lab": backend },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
