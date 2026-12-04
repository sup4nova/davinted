"""Alert cards, anti-spam (instant vs digest, quiet hours) and the notifiers (console, Telegram)."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any, Protocol

from ..config import SourcingCfg

log = logging.getLogger("alerts")


def parse_window(text: str) -> tuple[time, time]:
    a, b = text.split("-")
    return time.fromisoformat(a), time.fromisoformat(b)


def in_window(now: datetime, window: str) -> bool:
    start, end = parse_window(window)
    t = now.time()
    return start <= t <= end if start <= end else (t >= start or t <= end)


def classify(score: float, cfg: SourcingCfg, now: datetime, *, weak: bool = False) -> str:
    """instant | digest. Quiet hours and weak estimates (too few comparables) turn instant alerts into digest entries."""
    if score >= cfg.instant_alert_score and not weak:
        return "digest" if in_window(now, cfg.quiet_hours) else "instant"
    return "digest"


@dataclass
class Card:
    vinted_item_id: int
    title: str
    price: str
    score: dict[str, Any]
    flags: list[str] = field(default_factory=list)
    monitor: str = ""
    url: str | None = None
    photo: str | None = None
    seller_id: int | None = None
    age_min: int | None = None

    def text(self) -> str:
        s = self.score
        lines = [f"{self.title}", f"Prix : {self.price} € (total acheteur {s.get('cost')} €"
                 + (", estimé" if s.get("cost_estimated") else "") + ")"]
        if s.get("resale"):
            lines.append(f"Revente estimée : {s['resale']} € [{s.get('p25')}–{s.get('p75')}] sur {s.get('comps')} annonces"
                         + (" — estimation faible" if s.get("weak") else ""))
            lines.append(f"Marge : {s.get('margin')} € · ROI {round((s.get('roi') or 0) * 100)} % · score {s.get('deal_score')}")
        else:
            lines.append("Pas assez de comparables pour estimer la revente.")
        if self.age_min is not None:
            lines.append(f"Publiée il y a {self.age_min} min")
        lines += [f"⚠ {f}" for f in self.flags]
        if self.url:
            lines.append(self.url)
        return "\n".join(lines)

    def keyboard(self) -> list[list[dict[str, str]]]:
        i = self.vinted_item_id
        return [[{"text": "❤️ Favori", "callback_data": f"fav:{i}"}, {"text": "💬 Offre", "callback_data": f"off:{i}"},
                 {"text": "🛒 Acheter", "callback_data": f"buy:{i}"}],
                [{"text": "🙈 Ignorer", "callback_data": f"ign:{i}"},
                 {"text": "🔇 Muter vendeur", "callback_data": f"mute:{self.seller_id or 0}"}]]


def digest_text(cards: list[Card]) -> str:
    cards = sorted(cards, key=lambda c: c.score.get("deal_score") or 0, reverse=True)
    rows = [f"{c.title} — {c.price} € → marge {c.score.get('margin')} € (score {c.score.get('deal_score')}) {c.url or ''}"
            for c in cards]
    return f"{len(cards)} annonce(s) à regarder :\n" + "\n".join(rows)


class Notifier(Protocol):
    def send_card(self, card: Card) -> None: ...
    def send_text(self, text: str) -> None: ...


class ConsoleNotifier:
    def send_card(self, card: Card) -> None:
        print("-" * 60 + "\n" + card.text())

    def send_text(self, text: str) -> None:
        print(text)


class TelegramNotifier:
    """Plain HTTPS calls to the Bot API. Buttons come back as callback_query, read by ``poll``."""

    def __init__(self, token: str, chat_id: str, timeout: float = 15) -> None:
        self._url = f"https://api.telegram.org/bot{token}/"  # the token never goes in a log line
        self.chat_id, self.timeout, self._offset = chat_id, timeout, 0

    def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(self._url + method, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            log.warning("telegram call failed", extra={"data": {"method": method, "error": type(exc).__name__}})
            return {"ok": False}

    def send_card(self, card: Card) -> None:
        self._call("sendMessage", {"chat_id": self.chat_id, "text": card.text()[:3900],
                                   "reply_markup": {"inline_keyboard": card.keyboard()}})

    def send_text(self, text: str) -> None:
        self._call("sendMessage", {"chat_id": self.chat_id, "text": text[:3900]})

    def poll(self) -> list[tuple[str, str]]:
        """New button presses as (callback id, data). Only the configured chat is listened to."""
        out = self._call("getUpdates", {"offset": self._offset, "timeout": 0, "allowed_updates": ["callback_query"]})
        presses: list[tuple[str, str]] = []
        for u in out.get("result", []) if out.get("ok") else []:
            self._offset = max(self._offset, u["update_id"] + 1)
            cb = u.get("callback_query") or {}
            if str((cb.get("message") or {}).get("chat", {}).get("id")) == str(self.chat_id) and cb.get("data"):
                presses.append((cb["id"], cb["data"]))
        return presses

    def answer(self, callback_id: str, text: str) -> None:
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})
