import { defineConfig } from "@playwright/test";

const PORT = Number(process.env.PORT ?? 3100);
const BASE_URL = `http://127.0.0.1:${PORT}`;

// The suite builds the static export with the public showcase switch on, as
// the Pages workflow does apart from its base path, and serves out/.
export default defineConfig({
  testDir: "./tests",
  forbidOnly: !!process.env.CI,
  reporter: "list",
  use: { baseURL: BASE_URL, browserName: "chromium" },
  webServer: {
    // The request log of http.server goes to stderr and is dropped. Build
    // errors still show, because the redirect applies to the server alone.
    command: `npm run build && python3 -m http.server ${PORT} --bind 127.0.0.1 --directory out 2>/dev/null`,
    env: { NEXT_PUBLIC_SHOWCASE: "true" },
    url: BASE_URL,
    reuseExistingServer: !process.env.CI,
    timeout: 300_000,
  },
});
