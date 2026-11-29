import { preview } from "../../frontend/node_modules/vite/dist/node/index.js";

const server = await preview({
  configFile: false,
  build: { outDir: process.env.PERF_DEMO_DIR + "/dist" },
  preview: {
    host: "127.0.0.1",
    port: 55173,
    strictPort: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:58000",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
        cookiePathRewrite: { "/auth": "/api/auth" }
      }
    }
  }
});
server.printUrls();
