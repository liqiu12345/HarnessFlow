import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
export default defineConfig({
  base: "/ui/",
  plugins: [react()],
  build: { outDir: "../app/web/static", emptyOutDir: true },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        configure(proxy) {
          proxy.on("proxyReq", (request, incoming) => {
            if (incoming.headers.origin === "http://127.0.0.1:5173")
              request.setHeader("origin", "http://127.0.0.1:8000");
          });
        },
      },
      "/local": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
