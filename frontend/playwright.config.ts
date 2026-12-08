import { defineConfig, devices } from "@playwright/test";
import { API_PORT, API_URL, WEB_PORT, WEB_URL } from "./e2e/endpoints";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  use: { baseURL: WEB_URL, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `npm run dev -- --hostname 127.0.0.1 --port ${WEB_PORT}`,
      url: `${WEB_URL}/login`,
      reuseExistingServer: false,
      env: { NEXT_PUBLIC_API_BASE_URL: API_URL },
    },
    ...(process.env.COMPLIANCE_REAL_BROWSER_TESTS === "1" ? [{
      command: `"${process.env.COMPLIANCE_TEST_PYTHON || "python"}" -B -m tests.browser_server`,
      cwd: "../backend",
      url: `${API_URL}/health`,
      timeout: 120000,
      reuseExistingServer: false,
      env: { PYTHONDONTWRITEBYTECODE: "1", COMPLIANCE_E2E_API_PORT: String(API_PORT), COMPLIANCE_E2E_WEB_PORT: String(WEB_PORT) },
    }] : []),
  ],
});
