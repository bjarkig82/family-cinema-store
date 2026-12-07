import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  use: { baseURL: "http://127.0.0.1:8177" },
  webServer: {
    command: `${process.env.FAMILY_CINEMA_PYTHON ?? "python"} ../backend/tests/ingress_fixture.py`,
    url: "http://127.0.0.1:8177/api/hassio_ingress/fake-session/api/health",
    reuseExistingServer: false,
  },
});
