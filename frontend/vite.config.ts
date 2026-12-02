// tsconfig 里没有 node 类型，这里只用到 process.env 的几个键，声明一下即可
declare const process: { env: Record<string, string | undefined> };

import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// dev compose 里前端和后端是两个容器，代理目标换成服务名；本机直接 pnpm dev 时走 127.0.0.1
const proxyTarget = process.env.VITE_PROXY_TARGET || "http://127.0.0.1:8787";
const hmrPort = process.env.VITE_HMR_PORT ? Number(process.env.VITE_HMR_PORT) : undefined;

export default defineConfig({
  // 相对路径：反代到 /suk/ 这类子路径时资源不会 404
  base: "./",
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    port: 5180,
    strictPort: true,
    hmr: hmrPort ? { clientPort: hmrPort } : undefined,
    proxy: {
      "/api": { target: proxyTarget, changeOrigin: true },
      "/covers": { target: proxyTarget, changeOrigin: true },
      "/gallery": { target: proxyTarget, changeOrigin: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    rollupOptions: {
      output: {
        // React 单独成 chunk：改业务代码时这一块哈希不变，浏览器可以一直用缓存
        manualChunks(id) {
          if (id.includes("node_modules/react-dom") || id.includes("node_modules/react/") || id.includes("node_modules/scheduler")) {
            return "react";
          }
          return undefined;
        },
      },
    },
  },
});
