"""Command line. migrate, intake, status, contact-sheet, prepare, publish, collect, keywords, booster, sourcing,
learn, session check, serve (API) and worker (the single process that talks to Vinted).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from .config import load_settings, secrets


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        out = {"ts": self.formatTime(r, "%Y-%m-%dT%H:%M:%S%z"), "level": r.levelname, "logger": r.name,
               "msg": r.getMessage()}
        data = getattr(r, "data", None)
        if isinstance(data, dict):
            out.update(data)
        if r.exc_info:
            out["exc"] = self.formatException(r.exc_info)
        return json.dumps(out, ensure_ascii=False)


def _logging(verbose: bool) -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=[h], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _llm_factory(cfg):
    """batch id -> LlmClient, or a factory returning None when no backend can run (reported once)."""
    from .db import session
    from .llm.client import LlmClient, LlmError, make_backend
    from .llm.usage import recorder, usage_today

    try:
        backend = make_backend(cfg.llm, secrets(), cfg.paths.data)
    except LlmError as exc:
        logging.getLogger("llm").warning("no LLM backend", extra={"data": {"why": str(exc)}})
        return lambda _batch_id=None, **_kw: None

    def make(batch_id=None, *, item_id=None):
        return LlmClient(cfg.llm, backend, usage_today=usage_today(session, cfg.timezone),
                         record=recorder(session, batch_id=batch_id, item_id=item_id))

    return make


def cmd_migrate(args, cfg) -> int:
    from .db import migrate

    applied = migrate()
    print(json.dumps({"applied": applied}))
    return 0


def cmd_intake(args, cfg) -> int:
    from .workers.intake import Intake

    intake = Intake(cfg, llm_for=_llm_factory(cfg))
    log = logging.getLogger("intake")
    while True:
        for r in intake.scan_once():
            if r.outcome.startswith("waiting") and not args.verbose:
                continue
            log.info("folder", extra={"data": {"folder": r.folder, "mode": r.mode, "outcome": r.outcome,
                                               "items": r.items}})
        if not args.watch:
            return 0
        time.sleep(cfg.intake.scan_every_s)


def cmd_status(args, cfg) -> int:
    from sqlalchemy import text

    from .db import session

    with session() as s:
        states = dict(s.execute(text("SELECT state, count(*) FROM items GROUP BY state ORDER BY state")).all())
        spent = s.execute(text(
            "SELECT function, count(*), coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0), "
            "coalesce(sum(cost_eur),0) FROM llm_usage "
            "WHERE ts >= (date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz) GROUP BY function"),
            {"tz": cfg.timezone}).all()
        quota = s.execute(text(
            "SELECT quota FROM llm_usage WHERE quota ? 'windows' ORDER BY ts DESC, id DESC LIMIT 1")).scalar()
        review = s.execute(text(
            "SELECT id, label, state, review_reasons, questions FROM items "
            "WHERE state = 'NEEDS_REVIEW' OR jsonb_array_length(questions) > 0 ORDER BY id LIMIT 50")).all()
    out = {
        "items_by_state": states,
        "llm_today": {f: {"calls": c, "input_tokens": i, "output_tokens": o, "eur": float(e)} for f, c, i, o, e in spent},
        "llm_backend": cfg.llm.backend,
        "llm_daily_max_calls": cfg.llm.daily_max_calls,
        "llm_plan_usage": quota,
        "attention": [{"id": i, "label": label, "state": st, "reasons": r, "questions": q}
                      for i, label, st, r, q in review],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _vinted(cfg):
    from .vinted.api import RealVinted

    file = secrets().vinted_session_file or str(cfg.paths.data / "session" / "session.json")
    return RealVinted.from_session(file)


def cmd_prepare(args, cfg) -> int:
    from .workers.prepare import Prepare

    results = Prepare(cfg, _vinted(cfg), llm_for=_llm_factory(cfg)).run(args.limit)
    log = logging.getLogger("prepare")
    for r in results:
        log.info("item", extra={"data": {"item": r.item_id, "label": r.label, "outcome": r.outcome,
                                         "reasons": r.reasons}})
    if not results:
        print(json.dumps({"prepared": 0, "note": "no GROUPED item"}))
    return 1 if any(r.outcome == "error" for r in results) else 0


def cmd_learn(args, cfg) -> int:
    from .workers.learn import run_learn

    llm = _llm_factory(cfg)(None)
    if llm is None:
        print(json.dumps({"learn": "aucun moteur LLM disponible"}))
        return 1
    print(json.dumps({"learn": run_learn(cfg, llm)}, ensure_ascii=False))
    return 0


def cmd_session_check(args, cfg) -> int:
    """Local claims always; with --online one authenticated read (login and id only, nothing else printed)."""
    from vinted_mcp import session_info

    file = secrets().vinted_session_file or str(cfg.paths.data / "session" / "session.json")
    info = session_info(file)
    out = {k: info.get(k) for k in ("session_state", "domain", "source", "has_refresh_token")}
    code = 0 if info.get("logged_in") else 1
    if args.online and info.get("logged_in"):
        try:
            me = _vinted(cfg).me()
            out["online"] = {"login": me.get("login"), "id": me.get("id")}
        except Exception as exc:  # noqa: BLE001 - report, never crash the check
            out["online"] = f"échec : {type(exc).__name__}"
            code = 1
    print(json.dumps(out, ensure_ascii=False))
    return code


def _notifier():
    from .sourcing.alerts import ConsoleNotifier, TelegramNotifier

    sec = secrets()
    if sec.telegram_bot_token and sec.telegram_chat_id:
        tg = TelegramNotifier(sec.telegram_bot_token, sec.telegram_chat_id)
        return tg, tg
    return ConsoleNotifier(), None


def cmd_publish(args, cfg) -> int:
    from .workers.publish import Publisher

    pub = Publisher(cfg, _vinted(cfg))
    res = pub.run(args.limit, dry_run=args.dry_run, mode=args.mode)
    for r in res:
        logging.getLogger("publish").info("item", extra={"data": {"item": r.item_id, "label": r.label, "outcome": r.outcome,
                                                                    "detail": r.detail, **({"fields": str(r.fields)} if r.fields else {})}})
    if not res:
        print(json.dumps({"published": 0, "note": "no APPROVED item"}))
    return 1 if any(r.outcome in ("failed", "blocked", "uncertain") for r in res) else 0


def cmd_collect(args, cfg) -> int:
    from .db import session
    from .workers import collect

    if args.what == "own":
        api = _vinted(cfg)
        if getattr(args, "dates", False):
            print(json.dumps(collect.backfill_published_at(api, session=session, limit=args.limit)))
            return 0
        if getattr(args, "import_", False):
            listings = api.my_listings()
            print(json.dumps({**collect.import_own(listings, session=session),
                              **collect.collect_own(api, session=session, listings=listings)}))
        else:
            print(json.dumps(collect.collect_own(api)))
    else:
        from .vinted.api import RealVinted
        api = RealVinted.anonymous(cfg.vinted.domain)
        print(json.dumps({**collect.collect_market(api, cfg, session=session), **collect.check_gone(api, cfg, session=session),
                          **collect.fetch_details(api, cfg, session=session)}))
    return 0


def cmd_engage(args, cfg) -> int:
    from .db import session
    from .workers.engage import preview_like_messages

    print(json.dumps(preview_like_messages(_vinted(cfg), cfg, session=session), ensure_ascii=False, indent=1))
    return 0


def cmd_keywords(args, cfg) -> int:
    from . import keywords

    print(json.dumps({"keywords": keywords.refresh()}))
    return 0


def cmd_booster(args, cfg) -> int:
    from .workers import booster

    api = _vinted(cfg)
    if args.what == "propose":
        made = booster.propose_all(cfg, api)
        print(json.dumps([{"item": m.item_id, "kind": m.kind, "params": m.params, "reason": m.reason} for m in made],
                         ensure_ascii=False, indent=2))
    else:
        for r in booster.execute_approved(cfg, api):
            print(json.dumps(r.__dict__, ensure_ascii=False))
    return 0


def cmd_sourcing(args, cfg) -> int:
    from .sourcing.url import BadSearchUrl, parse_search_url

    if args.what == "parse-url":
        try:
            p = parse_search_url(args.url)
        except BadSearchUrl as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"filters": p.filters, "ignored": p.ignored, "summary": p.summary()}, ensure_ascii=False, indent=2))
        return 0
    from .sourcing.runner import Sourcing
    from .vinted.api import RealVinted

    notifier, _ = _notifier()
    rep, _cards = Sourcing(cfg, RealVinted.anonymous(cfg.vinted.domain), notifier=notifier).run_once(dry_run=args.dry_run)
    print(json.dumps(rep.__dict__, ensure_ascii=False))
    return 1 if rep.paused else 0


def cmd_serve(args, cfg) -> int:
    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(cfg, secrets().core_api_token), host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_worker(args, cfg) -> int:
    from .vinted.api import RealVinted
    from .workers.daemon import Deps, Worker, loop

    notifier, telegram = _notifier()
    lazy: dict[str, object] = {}

    def account():
        if "a" not in lazy:
            lazy["a"] = _vinted(cfg)
        return lazy["a"]

    def anon():
        if "n" not in lazy:
            lazy["n"] = RealVinted.anonymous(cfg.vinted.domain)
        return lazy["n"]

    deps = Deps(account=account, anon=anon, llm_for=_llm_factory(cfg), notifier=notifier, telegram=telegram)
    loop(Worker(cfg, deps))
    return 0


def cmd_contact_sheet(args, cfg) -> int:
    """Numbered sheets of any folder, without database or LLM: to check what the model will see."""
    from .intake.contact_sheet import plan_sheets, render_sheet
    from .intake.derive import derive
    from .intake.manifest import capture_order, scan_folder

    scan = scan_folder(Path(args.folder))
    tmp = Path(args.out) / "derived"
    good = capture_order([r for r in scan.photos if r.readable])
    small = [derive(r, tmp, upload_max_px=cfg.intake.upload_max_px, llm_max_px=cfg.intake.llm_max_px,
                    llm_quality=cfg.intake.llm_jpeg_quality)[1] for r in good]
    for k, rng in enumerate(plan_sheets([r.taken_at for r in good], cfg.intake.contact_sheet_size), 1):
        dest = Path(args.out) / f"sheet-{k}.jpg"
        render_sheet([small[i] for i in rng]).save(dest, quality=85)
        print(json.dumps({"sheet": str(dest), "photos": {i - rng.start + 1: good[i].path.name for i in rng}},
                         ensure_ascii=False))
    for r in scan.photos:
        if not r.readable:
            print(json.dumps({"unreadable": r.path.name, "error": r.error}, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="autolister")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--config", type=Path, help="config.yaml (default: $AUTOLISTER_CONFIG or ./config.yaml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply db/migrations").set_defaults(fn=cmd_migrate)
    a = sub.add_parser("intake", help="take stable inbox folders")
    a.add_argument("--watch", action="store_true", help="keep scanning every intake.scan_every_s")
    a.set_defaults(fn=cmd_intake)
    sub.add_parser("status", help="items by state, LLM spend today, items waiting for review").set_defaults(fn=cmd_status)
    pr = sub.add_parser("prepare", help="enrich and describe GROUPED items (Vinted + one LLM call each)")
    pr.add_argument("--limit", type=int, default=10)
    pr.set_defaults(fn=cmd_prepare)
    sub.add_parser("learn", help="condense review corrections into learnings.md").set_defaults(fn=cmd_learn)
    se = sub.add_parser("session", help="Vinted session")
    se_sub = se.add_subparsers(dest="session_cmd", required=True)
    ck = se_sub.add_parser("check", help="is the session usable? (--online: one authenticated read)")
    ck.add_argument("--online", action="store_true")
    ck.set_defaults(fn=cmd_session_check)
    pu = sub.add_parser("publish", help="publish APPROVED items (draft by default); --dry-run shows what would be sent")
    pu.add_argument("--limit", type=int, default=1)
    pu.add_argument("--dry-run", action="store_true")
    pu.add_argument("--mode", choices=["draft", "publish"])
    pu.set_defaults(fn=cmd_publish)
    co = sub.add_parser("collect", help="read my listings (own) or the market watch queries (market)")
    co.add_argument("what", choices=["own", "market"])
    co.add_argument("--dates", action="store_true",
                    help="own: read the publication date of listings that miss it (one read each, at most --limit)")
    co.add_argument("--limit", type=int, default=50)
    co.add_argument("--import", dest="import_", action="store_true",
                    help="own: first add to the database my listings and drafts it does not know (nothing sent to Vinted)")
    co.set_defaults(fn=cmd_collect)
    en = sub.add_parser("engage", help="preview the messages to people who liked a listing (nothing is sent)")
    en.add_argument("what", choices=["preview"])
    en.set_defaults(fn=cmd_engage)
    sub.add_parser("keywords", help="recompute keyword scores from the market watch").set_defaults(fn=cmd_keywords)
    bo = sub.add_parser("booster", help="propose actions for stale listings, or run the approved ones")
    bo.add_argument("what", choices=["propose", "run"])
    bo.set_defaults(fn=cmd_booster)
    so = sub.add_parser("sourcing", help="deal watch: run one cycle (--dry-run prints cards) or parse a search URL")
    so.add_argument("what", choices=["run", "parse-url"])
    so.add_argument("url", nargs="?")
    so.add_argument("--once", action="store_true", help="one cycle (the default; the worker loops)")
    so.add_argument("--dry-run", action="store_true")
    so.set_defaults(fn=cmd_sourcing)
    sv = sub.add_parser("serve", help="Core HTTP API for the Studio (needs CORE_API_TOKEN)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8100)
    sv.set_defaults(fn=cmd_serve)
    sub.add_parser("worker", help="the one process that talks to Vinted: jobs and scheduled tasks").set_defaults(fn=cmd_worker)
    c = sub.add_parser("contact-sheet", help="render numbered sheets of a folder (no DB, no LLM)")
    c.add_argument("folder")
    c.add_argument("--out", default="./data/sheets-preview")
    c.set_defaults(fn=cmd_contact_sheet)
    args = p.parse_args(argv)
    _logging(args.verbose)
    cfg = load_settings(args.config)
    if getattr(args, "out", None):
        Path(args.out).mkdir(parents=True, exist_ok=True)
    return args.fn(args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
