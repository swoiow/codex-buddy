import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import tailwindcss from "@tailwindcss/vite";
import process from "node:process";
import { fileURLToPath } from "node:url";

function port(name: string, fallback: number): number {
  const value = process.env[name] ?? String(fallback);
  const parsed = Number(value);
  if (!/^[0-9]+$/.test(value) || !Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
    throw new Error(name + " must be a TCP port from 1 to 65535");
  }
  return parsed;
}

const apiPort = port("BUDDY_API_PORT", 32102);
const webPort = port("BUDDY_WEB_PORT", 32103);
if (apiPort === webPort) throw new Error("BUDDY_API_PORT and BUDDY_WEB_PORT must be distinct");

function allowedHosts(): string[] | undefined {
  const hosts = (process.env.BUDDY_WEB_ALLOWED_HOSTS ?? "")
    .split(",")
    .map((host) => host.trim())
    .filter((host) => host.length > 0);
  return hosts.length > 0 ? hosts : undefined;
}

const webAllowedHosts = allowedHosts();

const api = "http://127.0.0.1:" + apiPort;
const proxy = {
  "/health": api,
  "/api": api,
  "/ws": { target: "ws://127.0.0.1:" + apiPort, ws: true },
};
export default defineConfig({
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  build: {
    target: "es2025",
    minify: "oxc",
    cssMinify: "lightningcss",
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    port: webPort,
    strictPort: true,
    allowedHosts: webAllowedHosts,
    proxy,
  },
  preview: { allowedHosts: webAllowedHosts, proxy },
});
