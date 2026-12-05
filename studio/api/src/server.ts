import { buildApp } from "./app.js";
import { loadConfig } from "./config.js";

const cfg = loadConfig();
const app = buildApp(cfg);
app.listen({ port: cfg.port, host: cfg.host }).catch((err) => {
  app.log.error(err);
  process.exit(1);
});
