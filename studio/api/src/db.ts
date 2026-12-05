import { drizzle } from "drizzle-orm/node-postgres";
import pg from "pg";
import * as schema from "./schema.js";

export function connect(url: string) {
  const pool = new pg.Pool({ connectionString: url, max: 5 });
  // numeric columns come back as strings by default: keep them as strings, convert where a number is needed
  return { pool, db: drizzle(pool, { schema }) };
}
export type Db = ReturnType<typeof connect>["db"];
