import { defineConfig } from "@playwright/test";

const port = Number(process.env.PLAYWRIGHT_PORT ?? 8080);
const baseURL = `http://127.0.0.1:${port}`;
const server = process.env.PLAYWRIGHT_PREVIEW ? "preview" : "dev";

export default defineConfig({
  testDir: "tests",
  use: {
    baseURL,
    launchOptions: { executablePath: process.env.CHROMIUM_PATH },
  },
  webServer: { command: `npm run ${server} -- --host 127.0.0.1 --port ${port} --strictPort`, url: baseURL },
});
