# Vinted autolister

Self-hosted tool that turns a folder of photos into Vinted (vinted.fr) listings, with as few LLM calls as possible.

- **core/** (Python): intake, AI, and the only component that talks to Vinted.
- **studio/** (Node + Vue): stock, review, performance, market, lab, booster. Talks to Vinted only through the core API. *(phase 3+)*
- **db/**: versioned SQL migrations, the single schema source for both.
- **deploy/**: Docker Compose. Only the development database for now.
- **legacy/**: the previous Puppeteer uploader, kept for history.

Background and design choices: [docs/ANALYSIS.md](docs/ANALYSIS.md).

## Status

| Phase | Content | State |
|---|---|---|
| 0 | Analysis of the reference repos | done |
| 1 | `db/` schema, intake (folder and bulk modes) | done |
| 2 | prepare (Vinted enrichment, one describe call, pricing) | next |
| 3–9 | studio, publish, collect, market, lab, booster, Docker/Proxmox | to do |

## Quick start (development)

```sh
cp .env.example .env              # set DATABASE_URL, LLM_API_KEY
cp config.example.yaml config.yaml
docker compose -f deploy/compose.dev.yml up -d
cd core && uv sync
uv run autolister migrate
uv run autolister intake          # one pass; --watch to keep scanning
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

| Command | Phase |
|---|---|
| `migrate`, `intake [--watch]`, `status`, `contact-sheet` | 1 |
| `prepare --limit N` | 2 |
| `review` | 3 |
| `publish --limit N [--dry-run]` | 4 |
| `learn`, `session check` | 2–4 |

## Hard rules

These are never implemented:
- proxy rotation, multiple accounts, captcha solving, or photo tweaks to dodge duplicate detection;
- stickers, QR codes, links or AI-generated photos in listings;
- fake likes or views, mass follow/unfollow, messages to anyone who did not favourite the item, keyword stuffing, or relist loops;
- collection of seller profiles, other sellers' photos, or message contents.

One Vinted session, used by one program. Secrets stay in `.env` and never appear in logs.

## Credits

Built after studying four open-source projects (full notes in [docs/ANALYSIS.md](docs/ANALYSIS.md)). No code was copied from them.

| Project | Licence | What it gave us |
|---|---|---|
| [figurophobia/vinted-mcp](https://github.com/figurophobia/vinted-mcp) | MIT | Used as a dependency (pinned at `95233e4`): the Vinted client and session wizard. |
| [StefanoPisciotta/vinted-automation](https://github.com/StefanoPisciotta/vinted-automation) | MIT | Ideas: state machine, atomic persistence, "verbatim list or empty" LLM choice, learnings. |
| [gadominas/Vintly](https://github.com/gadominas/Vintly) | MIT | Ideas: price rule, "Fix with AI", token tracking, undo window. |
| [MarkTradeink/vinted-uploader](https://github.com/MarkTradeink/vinted-uploader) | none published | Ideas only: hash manifest, photo coverage check, contact sheets. |

Unofficial tool, not affiliated with Vinted. Keep your use within Vinted's terms.
