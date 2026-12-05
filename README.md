# Vinted autolister

Self-hosted tool that turns a folder of photos into Vinted (vinted.fr) listings, with as few LLM calls as possible.

- **core/** (Python): intake, AI, and the only component that talks to Vinted.
- **studio/** (Node 22 + Fastify + Vue 3): stock, review, performance, market, keywords, lab, booster, costs, sourcing. Reads the database and writes only through the core API, never talks to Vinted.
- **db/**: versioned SQL migrations, the single schema source for both.
- **deploy/**: Docker Compose (postgres, core api + worker, studio, Caddy). `compose.dev.yml` is the development database only. Guide: [docs/DEPLOY.md](docs/DEPLOY.md).
- **legacy/**: the previous Puppeteer uploader, kept for history.

Background and design choices: [docs/ANALYSIS.md](docs/ANALYSIS.md).

## Status

| Phase | Content | State |
|---|---|---|
| 0 | Analysis of the reference repos | done |
| 1 | `db/` schema, intake (folder and bulk modes) | done |
| 2 | prepare (Vinted enrichment, one describe call, pricing), learn, session check | built, tests green; real trial on 3 items waits for your folders |
| 3 | Core API (job queue, single worker), Studio (9 screens) | built; Studio untested on real data |
| 4–7 | publish (drafts), collect, market, keywords, lab, booster | built, tests green; no real run yet |
| S | sourcing: watches, deal score, Telegram alerts, price watch, human-confirmed purchase, stock link, ROI | built, tests green; never run against live Vinted |
| 9 | Docker Compose + Proxmox LXC guide | written; core image build checked |

Not yet proven against real data: the draft trial on 3 items, upload-session lifetime, anonymous search, the Telegram bot, checkout.

## Quick start (development)

```sh
cp .env.example .env              # set DATABASE_URL, LLM_API_KEY
cp config.example.yaml config.yaml
docker compose -f deploy/compose.dev.yml up -d
cd core && uv sync
uv run autolister migrate
uv run autolister intake          # one pass; --watch to keep scanning
uv run autolister session check --online   # is the Vinted session usable?
uv run autolister prepare --limit 3        # enrich + describe GROUPED items
uv run autolister status
uv run pytest
```

## Inbox

```text
inbox/
├── jean-levis-501/        one folder = one item, no LLM call
│   ├── IMG_0001.jpg       main photo first (name order)
│   ├── IMG_0002.heic
│   └── notes.txt          optional, always beats the AI (format in core/src/autolister/intake/notes.py)
└── vrac-samedi/           a folder named vrac* = photos of several items, grouped by the LLM
```

- A folder is taken once its files stopped changing for `intake.stable_seconds`. The inbox is never modified.
- Every photo is accounted for. Each one ends up in an item, excluded with a reason, or reported as a duplicate.
- Photos dropped later into an item's folder join that item. If the item was already prepared, it goes back to review.
- `autolister contact-sheet <folder>` shows the numbered sheet the grouping LLM would see. It needs no database and makes no LLM call.

## Commands

| Command | What |
|---|---|
| `migrate`, `intake [--watch]`, `status`, `contact-sheet` | schema, inbox, state counts |
| `prepare --limit N`, `learn`, `session check [--online]` | enrich + describe, learnings, session test |
| `publish --limit N [--dry-run]` | drafts on Vinted (human-approved items only) |
| `collect own\|market`, `keywords` | own listings, market data, keyword scores |
| `booster propose\|run` | relaunch proposals, then approved actions |
| `sourcing run`, `sourcing parse-url <url>` | one watch pass, URL to filters |
| `serve`, `worker` | Core API (port 8100) and the single job worker |

## Studio

```sh
cd studio && npm install
DATABASE_URL=postgresql+psycopg://autolister:devpass@127.0.0.1:5433/autolister CORE_API_TOKEN=... npm run dev:api   # :3000
npm run dev:web                                                                                                     # :5173, proxies /api
npm test                                                                                                            # needs the dev database, migrated
```

Writes go through an allowlisted proxy (`/api/core/*`) to the Core API; Vinted actions are queued as jobs and run by the one worker.

## Hard rules

These are never implemented:
- proxy rotation, multiple accounts, captcha solving, or photo tweaks to dodge duplicate detection;
- stickers, QR codes, links or AI-generated photos in listings;
- fake likes or views, mass follow/unfollow, messages to anyone who did not favourite the item, keyword stuffing, or relist loops;
- collection of seller profiles, other sellers' photos, or message contents.

One Vinted session, used by one program. Secrets stay in `.env` and never appear in logs.
