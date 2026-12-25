import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    host: "127.0.0.1",
    port: 8080,
    strictPort: true,
    proxy: {
      "^/refund/(orders\\b|chat\\b|confirm\\b|decline\\b|demo/)":
        "http://127.0.0.1:8002",
      "^/mcp$": "http://127.0.0.1:8090",
      "^/admin/mcp/demo/": "http://127.0.0.1:8090",
      "^/admin/mcp/(explorer|chat)$": "http://127.0.0.1:8090",
      "^/admin/.+": "http://127.0.0.1:8001",
    },
  },
});
