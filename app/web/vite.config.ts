import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `vl web dev` sets VL_API_PORT; the dev server forwards /api to the running library server.
const api = `http://127.0.0.1:${process.env.VL_API_PORT || "8787"}`;

export default defineConfig({
  plugins: [react()],
  base: "/",
  build: { outDir: "dist", emptyOutDir: true, assetsDir: "assets", sourcemap: false, target: "es2022", chunkSizeWarningLimit: 900 }, // one file: it only travels inside this PC
  server: { host: "127.0.0.1", proxy: { "/api": { target: api, changeOrigin: true } } },
});
