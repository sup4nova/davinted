// Smoke test: every read route runs its SQL against a migrated dev database (skipped when none is reachable).
import { afterAll, describe, expect, it } from "vitest";
import { buildApp } from "../src/app.js";
import { loadConfig } from "../src/config.js";

const url = process.env.TEST_DATABASE_URL ?? "postgresql+psycopg://autolister:devpass@127.0.0.1:5433/autolister";
const cfg = { ...loadConfig({ DATABASE_URL: url, CORE_API_TOKEN: "t", DATA_DIR: "/tmp" }), webDir: null };
const app = buildApp(cfg);
afterAll(() => app.close());

const GETS = [
  "overview", "items", "review/queue", "performance", "market/queries", "market/cohorts", "market/cohorts?catalog=1&brand=x",
  "keywords?catalog=0", "lab/experiments", "booster/actions", "booster/actions?status=done", "costs",
  "sourcing/feed", "sourcing/monitors", "sourcing/purchases", "sourcing/watches", "sourcing/roi",
];

describe("read routes", () => {
  for (const g of GETS) {
    it(`GET /api/${g}`, async () => {
      const r = await app.inject({ method: "GET", url: `/api/${g}` });
      expect(r.statusCode, r.body).toBe(200);
    });
  }
  it("unknown core route is 404", async () => {
    expect((await app.inject({ method: "POST", url: "/api/core/session" })).statusCode).toBe(404);
  });
  it("missing item is 404", async () => {
    expect((await app.inject({ method: "GET", url: "/api/items/999999" })).statusCode).toBe(404);
  });
});
