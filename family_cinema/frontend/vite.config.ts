import { defineConfig } from "vitest/config";

export default defineConfig({
  base: "./",
  build: { license: { fileName: "licenses/frontend.md" } },
  test: { include: ["src/**/*.test.{ts,tsx}"] },
  server: { proxy: { "/api": "http://127.0.0.1:8099" } },
});
