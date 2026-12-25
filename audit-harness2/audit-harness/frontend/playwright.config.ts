import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests/browser",
  fullyParallel: false,
  workers: 1,
  timeout: 45000,
  expect: { timeout: 10000 },
  reporter: [
    ["list"],
    [
      "json",
      { outputFile: process.env.WORKBENCH_OUTPUT + "/browser-results.json" },
    ],
  ],
  use: {
    baseURL: process.env.WORKBENCH_URL || "http://127.0.0.1:8000",
    viewport: { width: 1568, height: 1040 },
    launchOptions: {
      executablePath:
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
      args: ["--disable-background-networking"],
    },
    headless: true,
  },
});
