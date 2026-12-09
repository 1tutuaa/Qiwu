import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// 默认直连 8080 交易后端；本机可通过 VITE_BACKEND_TARGET 选择 Java 调试实例。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "VITE_");
  const backendTarget = env.VITE_BACKEND_TARGET || "http://127.0.0.1:8080";
  return {
  plugins: [react()],
  server: {
    port: 5174,
    proxy: {
      // AI 与 Java 使用同一前端源；浏览器令牌由助手逐次转交 Java 核验。
      "/shop-agent": {
        target: "http://127.0.0.1:8011",
        changeOrigin: true,
        timeout: 200000,
        proxyTimeout: 200000,
      },
      "/ws": { target: backendTarget.replace(/^http/, "ws"), ws: true },
      "/api": {
        target: backendTarget,
        changeOrigin: true,
      },
    },
  },
  };
});
