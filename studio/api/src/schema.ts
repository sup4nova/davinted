// Read model of the tables in db/migrations (the SQL is authoritative). Only the columns the Studio reads.
import { bigint, boolean, integer, jsonb, numeric, pgTable, text, timestamp } from "drizzle-orm/pg-core";

const ts = (name: string) => timestamp(name, { withTimezone: true });

export const items = pgTable("items", {
  id: bigint("id", { mode: "number" }).primaryKey(),
  label: text("label"),
  state: text("state").notNull(),
  failReason: text("fail_reason"),
  reviewReasons: jsonb("review_reasons").$type<string[]>().notNull(),
  questions: jsonb("questions").$type<string[]>().notNull(),
  title: text("title"),
  description: text("description"),
  catalogId: integer("catalog_id"),
  categoryPath: text("category_path"),
  conditionId: integer("condition_id"),
  brandId: integer("brand_id"),
  brandTitle: text("brand_title"),
  sizeId: integer("size_id"),
  packageSizeId: integer("package_size_id"),
  attributes: jsonb("attributes").$type<Record<string, number[]>>().notNull(),
  price: numeric("price", { precision: 10, scale: 2 }),
  priceSource: text("price_source"),
  floorPrice: numeric("floor_price", { precision: 10, scale: 2 }),
  confidence: jsonb("confidence").$type<Record<string, number>>().notNull(),
  enrichment: jsonb("enrichment").$type<Record<string, unknown> | null>(),
  llmOutput: jsonb("llm_output").$type<Record<string, unknown> | null>(),
  vintedItemId: bigint("vinted_item_id", { mode: "number" }),
  vintedDraftId: bigint("vinted_draft_id", { mode: "number" }),
  publishedMode: text("published_mode"),
  publishedAt: ts("published_at"),
  location: text("location"),
  cost: numeric("cost", { precision: 10, scale: 2 }),
  soldAt: ts("sold_at"),
  soldPrice: numeric("sold_price", { precision: 10, scale: 2 }),
  relistCount: integer("relist_count").notNull(),
  source: text("source"),
  variant: jsonb("variant").$type<Record<string, unknown> | null>(),
  createdAt: ts("created_at").notNull(),
  updatedAt: ts("updated_at").notNull(),
});

export const photos = pgTable("photos", {
  id: text("id").primaryKey(),
  itemId: bigint("item_id", { mode: "number" }),
  position: integer("position"),
  uploadPath: text("upload_path"),
  llmPath: text("llm_path"),
  excluded: boolean("excluded").notNull(),
  excludeReason: text("exclude_reason"),
});

export const events = pgTable("events", {
  id: bigint("id", { mode: "number" }).primaryKey(),
  itemId: bigint("item_id", { mode: "number" }),
  ts: ts("ts").notNull(),
  kind: text("kind").notNull(),
  fromState: text("from_state"),
  toState: text("to_state"),
  detail: jsonb("detail").$type<Record<string, unknown>>().notNull(),
});

export const boosterActions = pgTable("booster_actions", {
  id: bigint("id", { mode: "number" }).primaryKey(),
  itemId: bigint("item_id", { mode: "number" }).notNull(),
  kind: text("kind").notNull(),
  params: jsonb("params").$type<Record<string, unknown>>().notNull(),
  reason: text("reason").notNull(),
  status: text("status").notNull(),
  proposedAt: ts("proposed_at").notNull(),
  decidedAt: ts("decided_at"),
  executedAt: ts("executed_at"),
  result: jsonb("result").$type<Record<string, unknown> | null>(),
});

export const monitors = pgTable("monitors", {
  id: bigint("id", { mode: "number" }).primaryKey(),
  name: text("name").notNull(),
  url: text("url"),
  filters: jsonb("filters").$type<Record<string, unknown>>().notNull(),
  localRules: jsonb("local_rules").$type<Record<string, unknown>>().notNull(),
  intervalS: integer("interval_s"),
  active: boolean("active").notNull(),
  pausedReason: text("paused_reason"),
  lastRunAt: ts("last_run_at"),
});

export const purchases = pgTable("purchases", {
  id: bigint("id", { mode: "number" }).primaryKey(),
  vintedItemId: bigint("vinted_item_id", { mode: "number" }).notNull(),
  title: text("title"),
  mode: text("mode").notNull(),
  state: text("state").notNull(),
  quotedTotal: numeric("quoted_total", { precision: 10, scale: 2 }),
  checkoutUrl: text("checkout_url"),
  estResale: numeric("est_resale", { precision: 10, scale: 2 }),
  estMargin: numeric("est_margin", { precision: 10, scale: 2 }),
  monitorId: bigint("monitor_id", { mode: "number" }),
  itemId: bigint("item_id", { mode: "number" }),
  note: text("note"),
  createdAt: ts("created_at").notNull(),
});
