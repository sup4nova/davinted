export interface Config {
  databaseUrl: string;
  coreUrl: string;
  coreToken: string;
  dataDir: string;
  port: number;
  host: string;
  webDir: string | null;
  timezone: string;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const databaseUrl = env.DATABASE_URL ?? "";
  if (!databaseUrl) throw new Error("DATABASE_URL is not set");
  // the Core speaks SQLAlchemy URLs ("postgresql+psycopg://"); node-postgres wants plain "postgresql://"
  return {
    databaseUrl: databaseUrl.replace("postgresql+psycopg://", "postgresql://"),
    coreUrl: (env.CORE_URL ?? "http://127.0.0.1:8100").replace(/\/$/, ""),
    coreToken: env.CORE_API_TOKEN ?? "",
    dataDir: env.DATA_DIR ?? "./data",
    port: Number(env.STUDIO_PORT ?? 3000),
    host: env.STUDIO_HOST ?? "127.0.0.1",
    webDir: env.WEB_DIR ?? null,
    timezone: env.TZ_NAME ?? "Europe/Paris",
  };
}
