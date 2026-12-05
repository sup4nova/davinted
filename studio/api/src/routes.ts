import fs from "node:fs";
import type { FastifyInstance } from "fastify";
import { desc, eq } from "drizzle-orm";
import type pg from "pg";
import type { Config } from "./config.js";
import type { CoreCall } from "./core.js";
import type { Db } from "./db.js";
import { estimateError, margin, numbers, proxyAllowed, safeJoin } from "./lib.js";
import { events, items, photos } from "./schema.js";

interface Deps {
  cfg: Config;
  db: Db;
  pool: pg.Pool;
  core: CoreCall;
}

export function registerRoutes(app: FastifyInstance, { cfg, db, pool, core }: Deps): void {
  const rows = async <T = Record<string, unknown>>(text: string, params: unknown[] = []): Promise<T[]> =>
    (await pool.query(text, params)).rows as T[];
  const TZ = cfg.timezone;

  app.get("/api/health", async () => ({ ok: true }));

  // -- overview --------------------------------------------------------------------------------
  app.get("/api/overview", async () => {
    const byState = await rows<{ state: string; n: number }>("SELECT state, count(*)::int AS n FROM items GROUP BY state");
    const [llm] = await rows(
      "SELECT count(*)::int AS calls, coalesce(sum(cost_eur),0)::float AS eur FROM llm_usage WHERE ts >= (date_trunc('day', now() AT TIME ZONE $1) AT TIME ZONE $1)",
      [TZ],
    );
    const [quota] = await rows("SELECT quota FROM llm_usage WHERE quota ? 'windows' ORDER BY ts DESC, id DESC LIMIT 1");
    const [sales] = await rows(
      "SELECT count(*)::int AS n, coalesce(sum(sold_price),0)::float AS revenue FROM items WHERE sold_at >= now() - interval '30 days'",
    );
    const [paused] = await rows("SELECT count(*)::int AS n FROM monitors WHERE paused_reason IS NOT NULL");
    const jobs = await rows("SELECT id, kind, status, result, created_at FROM jobs ORDER BY id DESC LIMIT 8");
    const [attention] = await rows("SELECT count(*)::int AS n FROM items WHERE state = 'NEEDS_REVIEW'");
    return { byState, llm, quota: quota?.quota ?? null, sales30d: sales, pausedMonitors: paused?.n ?? 0, jobs, needsReview: attention?.n ?? 0 };
  });

  // -- stock -----------------------------------------------------------------------------------
  app.get<{ Querystring: { state?: string; q?: string; location?: string; limit?: string } }>("/api/items", async (req) => {
    const { state, q, location } = req.query;
    const limit = Math.min(Number(req.query.limit ?? 200) || 200, 500);
    const list = await rows(
      `SELECT i.id, i.label, i.title, i.state, i.price, i.cost, i.location, i.brand_title, i.category_path, i.published_at,
              i.sold_at, i.sold_price, i.vinted_item_id, i.vinted_draft_id, i.source, i.created_at,
              (SELECT id FROM photos p WHERE p.item_id = i.id AND NOT p.excluded ORDER BY position LIMIT 1) AS photo,
              (SELECT count(*)::int FROM photos p WHERE p.item_id = i.id AND NOT p.excluded) AS photo_count
         FROM items i
        WHERE ($1::text IS NULL OR i.state = $1)
          AND ($2::text IS NULL OR i.label ILIKE '%' || $2 || '%' OR i.title ILIKE '%' || $2 || '%')
          AND ($3::text IS NULL OR i.location = $3)
        ORDER BY i.id DESC LIMIT $4`,
      [state || null, q || null, location || null, limit],
    );
    return list.map((r) => ({ ...r, margin: margin((r.sold_price ?? r.price) as string | null, r.cost as string | null) }));
  });

  app.get<{ Params: { id: string } }>("/api/items/:id", async (req, reply) => {
    const id = Number(req.params.id);
    const [item] = await db.select().from(items).where(eq(items.id, id));
    if (!item) return reply.code(404).send({ error: "article introuvable" });
    const ph = await db.select().from(photos).where(eq(photos.itemId, id)).orderBy(photos.position);
    const ev = await db.select().from(events).where(eq(events.itemId, id)).orderBy(desc(events.id)).limit(50);
    const snaps = await rows("SELECT ts, views, favourites, price FROM item_snapshots WHERE item_id = $1 ORDER BY ts", [id]);
    const trace = await rows("SELECT field, ai_value, human_value, ts FROM decision_trace WHERE item_id = $1 ORDER BY id", [id]);
    return { item, photos: ph.map(({ uploadPath: _u, llmPath: _l, ...p }) => p), events: ev, snapshots: snaps, trace };
  });

  app.get("/api/review/queue", async () => {
    const list = await rows(
      `SELECT i.id, i.label, i.title, i.description, i.state, i.price, i.price_source, i.floor_price, i.category_path, i.brand_title,
              i.condition_id, i.size_id, i.package_size_id, i.attributes, i.confidence, i.review_reasons, i.questions, i.enrichment,
              i.notes, i.llm_output IS NOT NULL AS prepared,
              coalesce((SELECT json_agg(p.id ORDER BY p.position) FROM photos p WHERE p.item_id = i.id AND NOT p.excluded), '[]') AS photos
         FROM items i WHERE i.state IN ('NEEDS_REVIEW','READY','APPROVED')
        ORDER BY (i.state = 'NEEDS_REVIEW') DESC, i.id LIMIT 200`,
    );
    return list;
  });

  app.get<{ Params: { id: string }; Querystring: { size?: string } }>("/api/photos/:id", async (req, reply) => {
    const [p] = await db.select().from(photos).where(eq(photos.id, req.params.id));
    const stored = req.query.size === "llm" ? p?.llmPath : p?.uploadPath;
    const file = safeJoin(cfg.dataDir, stored ?? null);
    if (!file || !fs.existsSync(file)) return reply.code(404).send({ error: "photo introuvable" });
    return reply.header("Cache-Control", "private, max-age=3600").type("image/jpeg").send(fs.createReadStream(file));
  });

  // -- performance -----------------------------------------------------------------------------
  app.get("/api/performance", async () => {
    const [summary] = await rows(
      `SELECT count(*) FILTER (WHERE published_at IS NOT NULL)::int AS published,
              count(*) FILTER (WHERE sold_at IS NOT NULL)::int AS sold,
              coalesce(sum(sold_price) FILTER (WHERE sold_at IS NOT NULL), 0)::float AS revenue,
              coalesce(sum(cost) FILTER (WHERE sold_at IS NOT NULL), 0)::float AS cost_of_sold,
              coalesce(avg(extract(epoch FROM sold_at - published_at) / 86400) FILTER (WHERE sold_at IS NOT NULL AND published_at IS NOT NULL), 0)::float AS avg_days_to_sell
         FROM items`,
    );
    const weekly = await rows(
      `SELECT date_trunc('week', sold_at AT TIME ZONE $1)::date AS week, count(*)::int AS sold, coalesce(sum(sold_price),0)::float AS revenue
         FROM items WHERE sold_at IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 26`,
      [TZ],
    );
    const byBrand = await rows(
      `SELECT coalesce(brand_title, '(sans marque)') AS brand, count(*) FILTER (WHERE published_at IS NOT NULL)::int AS published,
              count(*) FILTER (WHERE sold_at IS NOT NULL)::int AS sold, coalesce(sum(sold_price),0)::float AS revenue,
              coalesce(avg(extract(epoch FROM sold_at - published_at) / 86400) FILTER (WHERE sold_at IS NOT NULL AND published_at IS NOT NULL), 0)::float AS days
         FROM items WHERE published_at IS NOT NULL GROUP BY 1 ORDER BY revenue DESC, published DESC LIMIT 30`,
    );
    const byCategory = await rows(
      `SELECT coalesce(category_path, '(sans catégorie)') AS category, count(*) FILTER (WHERE published_at IS NOT NULL)::int AS published,
              count(*) FILTER (WHERE sold_at IS NOT NULL)::int AS sold, coalesce(sum(sold_price),0)::float AS revenue
         FROM items WHERE published_at IS NOT NULL GROUP BY 1 ORDER BY revenue DESC, published DESC LIMIT 30`,
    );
    const live = await rows(
      `SELECT i.id, i.title, i.price, i.published_at, i.price_set_at, s.views, s.favourites,
              (SELECT id FROM photos p WHERE p.item_id = i.id AND NOT p.excluded ORDER BY position LIMIT 1) AS photo,
              floor(extract(epoch FROM now() - i.published_at) / 86400)::int AS age_days
         FROM items i LEFT JOIN LATERAL (SELECT views, favourites FROM item_snapshots WHERE item_id = i.id ORDER BY ts DESC LIMIT 1) s ON true
        WHERE i.state = 'PUBLISHED' AND i.sold_at IS NULL ORDER BY i.published_at LIMIT 100`,
    );
    return { summary, weekly, byBrand, byCategory, live };
  });

  // -- market and keywords ---------------------------------------------------------------------
  app.get("/api/market/queries", async () =>
    rows(
      `SELECT q.*, (SELECT count(*)::int FROM market_listings l WHERE l.query_id = q.id) AS listings,
              (SELECT count(*)::int FROM market_listings l WHERE l.query_id = q.id AND l.gone_at IS NOT NULL) AS gone
         FROM market_queries q ORDER BY q.id DESC`,
    ),
  );

  app.get<{ Querystring: { catalog?: string; brand?: string } }>("/api/market/cohorts", async (req) => {
    const params = [req.query.catalog ? Number(req.query.catalog) : null, req.query.brand || null];
    const where = "($1::int IS NULL OR catalog_id = $1) AND ($2::text IS NULL OR brand = $2)";
    const [overall] = await rows(
      `SELECT count(*)::int AS n, count(*) FILTER (WHERE gone_at IS NOT NULL)::int AS gone,
              percentile_cont(0.25) WITHIN GROUP (ORDER BY price)::float AS p25,
              percentile_cont(0.5) WITHIN GROUP (ORDER BY price)::float AS median,
              percentile_cont(0.75) WITHIN GROUP (ORDER BY price)::float AS p75,
              coalesce(avg(favourites),0)::float AS avg_favs
         FROM market_listings WHERE price IS NOT NULL AND ${where}`,
      params,
    );
    const bySize = await rows(
      `SELECT coalesce(size,'?') AS size, count(*)::int AS n, percentile_cont(0.5) WITHIN GROUP (ORDER BY price)::float AS median
         FROM market_listings WHERE price IS NOT NULL AND ${where} GROUP BY 1 HAVING count(*) >= 3 ORDER BY n DESC LIMIT 20`,
      params,
    );
    const byCondition = await rows(
      `SELECT coalesce(condition,'?') AS condition, count(*)::int AS n, percentile_cont(0.5) WITHIN GROUP (ORDER BY price)::float AS median
         FROM market_listings WHERE price IS NOT NULL AND ${where} GROUP BY 1 HAVING count(*) >= 3 ORDER BY n DESC LIMIT 10`,
      params,
    );
    const daily = await rows(
      `SELECT date_trunc('day', first_seen_at AT TIME ZONE '${"UTC"}')::date AS day, count(*)::int AS new_listings,
              coalesce(avg(price),0)::float AS avg_price
         FROM market_listings WHERE price IS NOT NULL AND ${where} AND first_seen_at >= now() - interval '60 days' GROUP BY 1 ORDER BY 1`,
      params,
    );
    return { overall, bySize, byCondition, daily };
  });

  app.get<{ Querystring: { catalog?: string } }>("/api/keywords", async (req) =>
    rows("SELECT term, catalog_id, listings, gone_share::float, avg_favs::float, median_price::float, score::float, computed_at FROM keywords WHERE catalog_id = $1 ORDER BY score DESC LIMIT 100", [
      Number(req.query.catalog ?? 0),
    ]),
  );

  // -- lab -------------------------------------------------------------------------------------
  app.get("/api/lab/experiments", async () =>
    rows(
      `SELECT e.*, (SELECT count(*)::int FROM items i WHERE i.variant->>'experiment_id' = e.id::text) AS items
         FROM experiments e ORDER BY e.id DESC`,
    ),
  );

  // -- booster ---------------------------------------------------------------------------------
  app.get<{ Querystring: { status?: string } }>("/api/booster/actions", async (req) =>
    rows(
      `SELECT a.*, i.title, i.price, i.floor_price, i.published_at,
              (SELECT id FROM photos p WHERE p.item_id = i.id AND NOT p.excluded ORDER BY position LIMIT 1) AS photo
         FROM booster_actions a JOIN items i ON i.id = a.item_id
        WHERE ($1::text IS NULL OR a.status = $1) ORDER BY a.id DESC LIMIT 200`,
      [req.query.status || null],
    ),
  );

  // -- costs -----------------------------------------------------------------------------------
  app.get("/api/costs", async () => {
    const llmDaily = await rows(
      `SELECT date_trunc('day', ts AT TIME ZONE $1)::date AS day, function, count(*)::int AS calls,
              sum(input_tokens)::int AS input_tokens, sum(cached_tokens)::int AS cached_tokens, sum(output_tokens)::int AS output_tokens,
              sum(cost_eur)::float AS eur, count(*) FILTER (WHERE NOT ok)::int AS failures
         FROM llm_usage WHERE ts >= now() - interval '30 days' GROUP BY 1, 2 ORDER BY 1 DESC, 2`,
      [TZ],
    );
    const perItem = await rows(
      `SELECT count(DISTINCT item_id)::int AS items, count(*)::int AS calls FROM llm_usage WHERE item_id IS NOT NULL AND function = 'describe'`,
    );
    const expenses = await rows("SELECT kind, count(*)::int AS n, sum(amount)::float AS total FROM expenses GROUP BY 1 ORDER BY 2 DESC");
    const [stock] = await rows(
      `SELECT coalesce(sum(cost),0)::float AS cost_total,
              coalesce(sum(cost) FILTER (WHERE sold_at IS NULL),0)::float AS cost_in_stock,
              coalesce(sum(sold_price) FILTER (WHERE sold_at IS NOT NULL),0)::float AS revenue
         FROM items`,
    );
    const [quota] = await rows("SELECT quota FROM llm_usage WHERE quota ? 'windows' ORDER BY ts DESC, id DESC LIMIT 1");
    return { llmDaily, perItem: perItem[0], expenses, stock, quota: quota?.quota ?? null };
  });

  // -- sourcing --------------------------------------------------------------------------------
  const FEED = `SELECT s.vinted_item_id, s.title, s.brand, s.size, s.condition, s.price::float, s.total_price::float, s.seller_id, s.url, s.photo,
                       s.score, s.status, s.first_seen_at, m.name AS monitor
                  FROM sourcing_seen s LEFT JOIN monitors m ON m.id = s.monitor_id`;
  app.get<{ Querystring: { status?: string; min_score?: string } }>("/api/sourcing/feed", async (req) =>
    rows(
      `${FEED} WHERE s.status NOT IN ('filtered','new') AND ($1::text IS NULL OR s.status = $1)
          AND coalesce((s.score->>'deal_score')::float, 0) >= $2
        ORDER BY s.first_seen_at DESC LIMIT 200`,
      [req.query.status || null, Number(req.query.min_score ?? 0)],
    ),
  );
  app.get("/api/sourcing/monitors", async () =>
    rows(
      `SELECT m.*, (SELECT count(*)::int FROM sourcing_seen s WHERE s.monitor_id = m.id) AS seen,
              (SELECT count(*)::int FROM sourcing_seen s WHERE s.monitor_id = m.id AND s.status IN ('alerted','digest','favourited','offered','buying','bought')) AS alerts
         FROM monitors m ORDER BY m.id DESC`,
    ),
  );
  app.get("/api/sourcing/purchases", async () =>
    rows(
      `SELECT p.*, i.state AS item_state, i.sold_price, i.cost, i.sold_at FROM purchases p LEFT JOIN items i ON i.id = p.item_id ORDER BY p.id DESC LIMIT 200`,
    ),
  );
  app.get("/api/sourcing/watches", async () => rows("SELECT * FROM price_watches ORDER BY id DESC"));
  app.get("/api/sourcing/roi", async () => {
    const list = await rows<{ est_margin: string | null; est_resale: string | null; sold_price: string | null; cost: string | null; quoted_total: string | null; monitor: string | null; brand: string | null; days: number | null }>(
      `SELECT p.id, p.title, p.est_margin, p.est_resale, p.quoted_total, i.sold_price, i.cost, m.name AS monitor, i.brand_title AS brand,
              extract(epoch FROM i.sold_at - p.created_at) / 86400 AS days
         FROM purchases p LEFT JOIN items i ON i.id = p.item_id LEFT JOIN monitors m ON m.id = p.monitor_id
        WHERE p.state IN ('IN_TRANSIT','RECEIVED','PAID') ORDER BY p.id DESC`,
    );
    const detailed = list.map((r) => {
      const real = margin(r.sold_price, r.cost ?? r.quoted_total);
      const est = r.est_margin === null ? null : Number(r.est_margin);
      return { ...r, real_margin: real, est_margin: est, error: estimateError(est, real) };
    });
    const group = (key: "monitor" | "brand") => {
      const acc = new Map<string, { n: number; sold: number; est: number; real: number }>();
      for (const r of detailed) {
        const k = (r[key] as string | null) ?? "(inconnu)";
        const a = acc.get(k) ?? { n: 0, sold: 0, est: 0, real: 0 };
        a.n += 1;
        if (r.real_margin !== null && r.est_margin !== null) {
          a.sold += 1;
          a.est += r.est_margin;
          a.real += r.real_margin;
        }
        acc.set(k, a);
      }
      return [...acc].map(([name, a]) => ({ name, ...a }));
    };
    return { purchases: numbers(detailed as Record<string, unknown>[], ["days"]), byMonitor: group("monitor"), byBrand: group("brand") };
  });

  // Server-sent events: new cards as the worker stores them (polled every 5 s from the database).
  app.get("/api/sourcing/stream", (req, reply) => {
    reply.hijack();
    const res = reply.raw;
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive", "X-Accel-Buffering": "no" });
    let last = new Date();
    const tick = async () => {
      try {
        const fresh = await rows(`${FEED} WHERE s.status IN ('alerted','digest') AND s.alerted_at > $1 ORDER BY s.alerted_at`, [last]);
        if (fresh.length) {
          last = new Date();
          for (const card of fresh) res.write(`event: card\ndata: ${JSON.stringify(card)}\n\n`);
        } else res.write(": keep-alive\n\n");
      } catch {
        res.write("event: error\ndata: {}\n\n");
      }
    };
    const timer = setInterval(tick, 5000);
    req.raw.on("close", () => clearInterval(timer));
    res.write("retry: 5000\n\n");
  });

  // -- every write goes through the Core (the only component allowed to touch Vinted or state) --------
  app.all<{ Params: { "*": string } }>("/api/core/*", async (req, reply) => {
    const target = req.params["*"];
    if (!proxyAllowed(req.method, target)) return reply.code(404).send({ error: "route inconnue" });
    const out = await core(req.method, target, req.method === "GET" ? undefined : (req.body ?? {}));
    return reply.code(out.status).send(out.body);
  });
}
