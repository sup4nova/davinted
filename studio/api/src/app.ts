import fastifyStatic from "@fastify/static";
import Fastify, { type FastifyInstance } from "fastify";
import type pg from "pg";
import type { Config } from "./config.js";
import { coreClient, type CoreCall } from "./core.js";
import { connect, type Db } from "./db.js";
import { registerRoutes } from "./routes.js";

export function buildApp(cfg: Config, deps?: { db: Db; pool: pg.Pool; core?: CoreCall }): FastifyInstance {
  const app = Fastify({ logger: { level: process.env.LOG_LEVEL ?? "info", redact: ["req.headers.authorization", "req.headers.cookie"] } });
  const { db, pool } = deps ?? connect(cfg.databaseUrl);
  registerRoutes(app, { cfg, db, pool, core: deps?.core ?? coreClient(cfg) });
  if (cfg.webDir) {
    void app.register(fastifyStatic, { root: cfg.webDir });
    app.setNotFoundHandler((req, reply) => (req.url.startsWith("/api/") ? reply.code(404).send({ error: "introuvable" }) : reply.sendFile("index.html")));
  }
  app.addHook("onClose", async () => {
    if (!deps) await pool.end();
  });
  return app;
}
