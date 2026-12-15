"""A small, mockable view of Vinted. Everything returns plain dicts; tests use a fake.

``RealVinted`` wraps the pinned vinted-mcp client. Its pacing lock and 429 handling stay in force;
a refusal (403, anti-bot, 429) raises :class:`VintedBlocked`, which stops the run: we never
retry around a block.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Protocol


class VintedError(Exception):
    """A request failed; the item can be tried again later."""


class VintedBlocked(VintedError):
    """Vinted refused (403, anti-bot, 429). The run stops here."""


class VintedRateLimited(VintedBlocked):
    """A 429: too many requests. Waiting before the next one is allowed; a 403 or anti-bot page is not that."""


class UncertainOutcome(VintedError):
    """A write may or may not have gone through. Never retried: check Vinted first."""


class ValidationRejected(VintedError):
    """Vinted refused the content (readable field errors in the message). Retrying cannot help."""


class VintedApi(Protocol):
    def me(self) -> dict[str, Any]: ...
    def categories(self) -> list[dict[str, Any]]: ...   # [{id, title, path, leaf}]
    def upload_photo(self, path: Path, session_id: str) -> dict[str, Any]: ...  # {id, hr_id}
    def category_candidates(self, session_id: str, image_metadata: list[dict]) -> list[int]: ...
    def attributes(self, catalog_id: int) -> list[dict[str, Any]]: ...  # [{code, title, required, options:[{id,title}]}]
    def package_sizes(self, catalog_id: int) -> list[dict[str, Any]]: ...
    def colors(self) -> list[dict[str, Any]]: ...  # [{id, title}], the same for every category
    def find_brand(self, name: str, catalog_id: int) -> dict[str, Any] | None: ...  # {id, title}
    def price_suggestion(self, catalog_id: int, brand_id: int | None, condition_id: int | None,
                         image_metadata: list[dict]) -> dict[str, Any] | None: ...  # {minimum, midpoint, maximum}

    # -- my own listings (publish, collect, booster) --
    def create_listing(self, fields: dict[str, Any], photo_paths: list[Path], draft: bool) -> dict[str, Any]: ...
    def my_listings(self) -> list[dict[str, Any]]: ...  # {id, title, price, views, favourites, is_draft, is_closed, ...}
    def set_price(self, vinted_id: int, price: float) -> None: ...
    def likers(self, vinted_id: int) -> list[dict[str, Any]]: ...  # {user_id, login, at}
    def offer_to_liker(self, vinted_id: int, user_id: int, price: float, text: str | None) -> None: ...
    def relist(self, vinted_id: int, photo_paths: list[Path], description: str | None = None) -> dict[str, Any]: ...  # {id}

    # -- market watch --
    def search_listings(self, *, text: str = "", catalog_id: int | None = None, brand_id: int | None = None,
                        catalog_ids: list[int] | None = None, brand_ids: list[int] | None = None,
                        size_ids: list[int] | None = None, color_ids: list[int] | None = None,
                        conditions: list[int] | None = None, price_from: float | None = None,
                        price_to: float | None = None, pages: int = 1) -> list[dict[str, Any]]: ...
    def listing_exists(self, vinted_id: int) -> bool: ...

    # -- sourcing: actions on the account (a human decided each one) --
    def listing_detail(self, vinted_id: int) -> dict[str, Any]: ...
    def set_favourite(self, vinted_id: int, on: bool) -> None: ...
    def item_likers(self) -> list[dict[str, Any]]: ...   # [{item_id, user_id, login, at}], newest first
    def message_liker(self, vinted_id: int, user_id: int, text: str) -> None: ...
    def offer_constraints(self, vinted_id: int, price: float) -> dict[str, Any]: ...
    def send_offer(self, vinted_id: int, price: float) -> None: ...
    def checkout_prepare(self, vinted_id: int) -> dict[str, Any]: ...  # {purchase_id, total, checkout_url, ready, problems}
    def checkout_pay(self, purchase_id: str, confirmed_total: str) -> dict[str, Any]: ...  # {status, reason, checkout_url}


def _status(exc: Exception) -> int | None:
    """The HTTP status of a client error. Some client calls (the item page) give it only in the text."""
    status = getattr(exc, "status", None)
    if status is None:
        m = re.match(r"HTTP (\d{3})\b", str(exc))
        status = int(m.group(1)) if m else None
    return status


def _refusal(msg: str, *, status: int | None, text: str = "", blocked: bool = False) -> VintedBlocked | None:
    """The refusal to raise for a failed call, or None when it is an ordinary error."""
    if "anti-bot" in text or blocked or status == 403:
        return VintedBlocked(msg)
    if status == 429:
        return VintedRateLimited(msg)
    return None


def flat_options(opts: Any) -> list[dict[str, Any]]:
    """Options of an attribute, groups flattened, nothing truncated."""
    flat: list[dict[str, Any]] = []
    for o in opts or []:
        if o.get("options"):
            flat.extend(flat_options(o["options"]))
        elif o.get("type") != "group" and o.get("id") is not None:
            flat.append({"id": int(o["id"]), "title": o.get("title") or ""})
    return flat


class RealVinted:
    def __init__(self, client: Any) -> None:
        self.v = client
        self._codes: dict[str, str] = {}

    @classmethod
    def anonymous(cls, domain: str = "fr") -> RealVinted:
        """A client with no account cookies, for the market watch. Never carries the seller session."""
        from vinted_mcp import Vinted

        return cls(Vinted({}, domain=domain))

    @classmethod
    def from_session(cls, session_file: str | None = None) -> RealVinted:
        from vinted_mcp import build_client

        return cls(build_client(required=True, path=session_file or None))

    # -- helpers -----------------------------------------------------------------------

    def _ok(self, r: Any, what: str) -> Any:
        if r.ok:
            return r
        reason = getattr(r, "error_reason", "") or f"HTTP {getattr(r, 'status', 0)}"
        refusal = _refusal(f"{what}: {reason}"[:200], status=getattr(r, "status", None), text=str(reason),
                           blocked=bool(getattr(r, "blocked", False)))
        if refusal:
            raise refusal
        raise VintedError(f"{what}: {reason}"[:200])

    def _call(self, what: str, fn, *a, **kw):
        from vinted_mcp.http import ApiError

        try:
            return fn(*a, **kw)
        except ApiError as exc:
            text = str(exc)
            refusal = _refusal(f"{what}: {text[:160]}", status=_status(exc), text=text)
            if refusal:
                raise refusal from exc
            raise VintedError(f"{what}: {text[:160]}") from exc

    # -- VintedApi ---------------------------------------------------------------------

    def me(self) -> dict[str, Any]:
        return self._call("me", self.v.me, True)

    def categories(self) -> list[dict[str, Any]]:
        return self._call("categories", self.v.categories)

    def upload_photo(self, path: Path, session_id: str) -> dict[str, Any]:
        r = self._call("upload_photo", self.v.upload_photo, str(path), session_id)
        self._ok(r, "upload_photo")
        return {"id": int(r.data["id"]), "hr_id": (r.data.get("high_resolution") or {}).get("id")}

    def category_candidates(self, session_id: str, image_metadata: list[dict]) -> list[int]:
        r = self._call("category_candidates", self.v.send, "POST", "core", "/item_upload/suggestions/categories",
                       {"image_metadata": image_metadata, "upload_session_id": session_id})
        if not r.ok:
            return []  # a missing suggestion is not an error: the LLM and the search can still choose
        raw = r.data.get("prefill_categories") or r.data.get("categories") or []
        return [int(c["id"] if isinstance(c, dict) else c) for c in raw]

    def attributes(self, catalog_id: int) -> list[dict[str, Any]]:
        r = self._ok(self._call("attributes", self.v.upload_attributes, catalog_id), "attributes")
        out = []
        for a in r.data.get("attributes") or []:
            conf = a.get("configuration") or {}
            out.append({"code": a.get("code"), "title": conf.get("title") or a.get("code"),
                        "required": bool(conf.get("required")), "options": flat_options(conf.get("options"))})
        return out

    def package_sizes(self, catalog_id: int) -> list[dict[str, Any]]:
        r = self._call("package_sizes", self.v.package_sizes, catalog_id)
        return [{"id": s.get("id"), "title": s.get("title")} for s in (r.data.get("package_sizes") or [])] if r.ok else []

    def colors(self) -> list[dict[str, Any]]:
        r = self._ok(self._call("colors", self.v.colors), "colors")
        return [{"id": int(c["id"]), "title": c.get("title") or ""} for c in r.data.get("colors") or []]

    def find_brand(self, name: str, catalog_id: int) -> dict[str, Any] | None:
        r = self._call("brands", self.v.brands, name, catalog_id)
        if not r.ok:
            return None
        found = r.data.get("brands") or []
        exact = [b for b in found if (b.get("title") or "").casefold() == name.casefold()]
        pick = (exact or [None])[0]  # only an exact match: a near match would put a wrong brand on a listing
        return {"id": int(pick["id"]), "title": pick.get("title")} if pick else None

    def price_suggestion(self, catalog_id: int, brand_id: int | None, condition_id: int | None,
                         image_metadata: list[dict]) -> dict[str, Any] | None:
        body = {"category_id": int(catalog_id), "brand_id": int(brand_id) if brand_id else None,
                "condition_id": condition_id, "model_metadata": None, "image_metadata": image_metadata,
                "attributes": []}
        r = self._call("price", self.v.send, "POST", "edge", "/upload-form-suggestions/item_price_suggestions", body)
        ps = r.data.get("price_suggestion") if r.ok else None
        if not ps:
            return None
        return {k: (ps.get(k) or {}).get("amount") for k in ("minimum", "midpoint", "maximum")}

    # -- my own listings ---------------------------------------------------------------

    @staticmethod
    def _created_id(data: Any) -> int | None:
        """The new listing's id, wherever Vinted puts it (item, draft or top level). None when absent."""
        if isinstance(data, dict):
            for key in ("item", "draft"):
                node = data.get(key)
                if isinstance(node, dict) and node.get("id"):
                    return int(node["id"])
            if data.get("id"):
                return int(data["id"])
        return None

    def create_listing(self, fields: dict[str, Any], photo_paths: list[Path], draft: bool) -> dict[str, Any]:
        from vinted_mcp.http import UnknownOutcomeError

        try:
            r = self.v.publish(photo_paths=[str(p) for p in photo_paths], draft=draft, **fields)
        except UnknownOutcomeError as exc:
            raise UncertainOutcome(f"create_listing: {exc}"[:200]) from exc
        except Exception as exc:
            if type(exc).__name__ == "ApiError":
                raise VintedError(f"create_listing: {exc}"[:200]) from exc
            raise UncertainOutcome(f"create_listing: {type(exc).__name__}") from exc
        if not r.ok:
            if getattr(r, "blocked", False) or r.status in (403, 429):
                raise VintedBlocked(f"create_listing: {r.error_reason}"[:200])
            if 400 <= r.status < 500:
                raise ValidationRejected(f"{r.error_reason}"[:300])
            raise VintedError(f"create_listing: {r.error_reason}"[:200])
        new_id = self._created_id(r.data)
        if new_id is None:  # accepted but we cannot say which listing it is: do not retry, look it up
            raise UncertainOutcome("create_listing: accepted, but no id in the answer")
        return {"id": new_id, "is_draft": draft}

    MY_LISTINGS_MAX_PAGES = 10

    def my_listings(self) -> list[dict[str, Any]]:
        """Every entry of my wardrobe (drafts included), all pages, at most ``MY_LISTINGS_MAX_PAGES`` reads."""
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            r = self._ok(self._call("my_listings", self.v.user_items, self.v.my_id(), page=page, per_page=96),
                         "my_listings")
            for it in r.data.get("items") or []:
                price = it.get("price")
                amount = price.get("amount") if isinstance(price, dict) else price
                photo = it.get("photo") if isinstance(it.get("photo"), dict) else None
                if photo is None:  # the wardrobe gives a "photos" list; the main photo comes first
                    photos = [p for p in (it.get("photos") or []) if isinstance(p, dict)]
                    photo = next((p for p in photos if p.get("is_main")), photos[0] if photos else {})
                out.append({"id": int(it["id"]), "title": it.get("title") or "", "price": amount,
                            "views": it.get("view_count"), "favourites": it.get("favourite_count"),
                            "is_draft": bool(it.get("is_draft")), "is_closed": bool(it.get("is_closed")),
                            "is_reserved": bool(it.get("is_reserved")), "is_hidden": bool(it.get("is_hidden")),
                            "brand": it.get("brand_title") or it.get("brand") or None,
                            "size": it.get("size_title") or it.get("size") or None,
                            # when the listing went online, if Vinted says so; else the main photo's upload time
                            "created_at": it.get("created_at_ts") or it.get("created_at"),
                            "photo_ts": (photo.get("high_resolution") or {}).get("timestamp")})
            total = ((r.data.get("pagination") or {}).get("total_pages")) or 1
            if page >= total or page >= self.MY_LISTINGS_MAX_PAGES or not r.data.get("items"):
                return out
            page += 1

    def set_price(self, vinted_id: int, price: float) -> None:
        try:
            r = self.v.edit_item(vinted_id, price=price)
        except Exception as exc:
            raise UncertainOutcome(f"set_price: {type(exc).__name__}") from exc
        self._ok(r, "set_price")

    def likers(self, vinted_id: int) -> list[dict[str, Any]]:
        return self._call("likers", self.v.item_likers, vinted_id)

    def offer_to_liker(self, vinted_id: int, user_id: int, price: float, text: str | None) -> None:
        try:
            r = self.v.offer_to_liker(vinted_id, user_id, price=price, text=text)
        except Exception as exc:
            raise UncertainOutcome(f"offer_to_liker: {type(exc).__name__}") from exc
        self._ok(r, "offer_to_liker")

    def relist(self, vinted_id: int, photo_paths: list[Path], description: str | None = None) -> dict[str, Any]:
        """Delete and publish again; ``description`` replaces the text of the new listing when given."""
        from vinted_mcp import automation

        changes = {"description": description} if description else {}
        try:
            out = automation.relist(self.v, vinted_id, photo_paths=[str(p) for p in photo_paths], **changes)
        except Exception as exc:
            raise UncertainOutcome(f"relist: {type(exc).__name__}: {exc}"[:200]) from exc
        # the old listing is already deleted at this point: anything but a clean new id needs a human
        new_id = out.get("new_item_id") if isinstance(out, dict) else None
        if not new_id:
            raise UncertainOutcome(f"relist: old listing deleted, new one not confirmed ({str(out)[:120]})")
        return {"id": int(new_id)}

    # -- market watch ------------------------------------------------------------------

    def search_listings(self, *, text: str = "", catalog_id: int | None = None, brand_id: int | None = None,
                        catalog_ids: list[int] | None = None, brand_ids: list[int] | None = None,
                        size_ids: list[int] | None = None, color_ids: list[int] | None = None,
                        conditions: list[int] | None = None, price_from: float | None = None,
                        price_to: float | None = None, pages: int = 1) -> list[dict[str, Any]]:
        cats = catalog_ids or ([catalog_id] if catalog_id else None)
        brands = brand_ids or ([brand_id] if brand_id else None)
        items = self._call("search", self.v.search_items, text, pages=pages, order="newest_first", catalog_ids=cats,
                           brand_ids=brands, size_ids=size_ids, color_ids=color_ids, conditions=conditions,
                           price_from=price_from, price_to=price_to)
        return [i.to_dict() for i in items]

    def listing_exists(self, vinted_id: int) -> bool:
        from vinted_mcp.http import ApiError

        try:
            self.v.item(vinted_id)
        except ApiError as exc:
            if getattr(exc, "status", None) == 404:
                return False
            refusal = _refusal(f"item {vinted_id}: {exc}"[:200], status=_status(exc), text=str(exc))
            if refusal:
                raise refusal from exc
            raise VintedError(f"item {vinted_id}: {exc}"[:200]) from exc
        return True

    # -- sourcing: account actions -----------------------------------------------------

    def listing_detail(self, vinted_id: int) -> dict[str, Any]:
        """Description, photo count and what the page shows of the seller. Unknown fields stay None."""
        d = self._call("item", self.v.item, vinted_id)
        user = d.get("user") or {}
        photos = d.get("photos") or []
        return {"description": d.get("description"), "photo_count": len(photos) if photos else None,
                "seller_id": user.get("id"), "seller_rating": user.get("feedback_reputation"),
                "seller_reviews": user.get("feedback_count") or user.get("total_items_count"),
                "seller_country": user.get("country_iso_code") or user.get("country_code"),
                "seller_created_at": user.get("created_at"), "published_at": d.get("created_at_ts") or d.get("created_at"),
                "shipping": d.get("shipping_details") or d.get("shipping_price")}

    def set_favourite(self, vinted_id: int, on: bool) -> None:
        try:
            r = self.v.set_favorite(vinted_id, on)
        except Exception as exc:
            raise UncertainOutcome(f"set_favourite: {type(exc).__name__}") from exc
        self._ok(r, "set_favourite")

    def item_likers(self) -> list[dict[str, Any]]:
        return [{"item_id": int(x["item_id"]), "user_id": int(x["user_id"]), "login": x.get("login"), "at": x.get("at")}
                for x in self._call("item_likers", self.v.item_likers)]

    def message_liker(self, vinted_id: int, user_id: int, text: str) -> None:
        try:
            r = self.v.offer_to_liker(vinted_id, user_id, None, text)
        except Exception as exc:
            raise UncertainOutcome(f"message_liker: {type(exc).__name__}") from exc
        self._ok(r, "message_liker")

    def offer_constraints(self, vinted_id: int, price: float) -> dict[str, Any]:
        r = self._ok(self._call("offer_constraints", self.v.offer_constraints, vinted_id, price), "offer_constraints")
        return r.data if isinstance(r.data, dict) else {}

    def send_offer(self, vinted_id: int, price: float) -> None:
        try:
            r = self.v.send_offer(vinted_id, price)
        except Exception as exc:
            raise UncertainOutcome(f"send_offer: {type(exc).__name__}") from exc
        self._ok(r, "send_offer")

    def checkout_prepare(self, vinted_id: int) -> dict[str, Any]:
        """Quote only. The one-time code stays in memory here; it is never stored nor sent anywhere."""
        from vinted_mcp import checkout

        try:
            out = checkout.prepare(self.v, vinted_id)
        except Exception as exc:
            raise VintedError(f"checkout_prepare: {type(exc).__name__}: {exc}"[:200]) from exc
        code = out.pop("confirmation_code", None)
        if code:
            self._codes[str(out["purchase_id"])] = code
        total = out.get("total")
        amount = total.get("amount") if isinstance(total, dict) else total
        return {"purchase_id": str(out["purchase_id"]), "total": str(amount) if amount is not None else None,
                "checkout_url": out.get("checkout_url"), "ready": bool(out.get("ready_to_pay") and code),
                "problems": out.get("problems") or [], "currency": (total or {}).get("currency") if isinstance(total, dict) else None}

    def checkout_pay(self, purchase_id: str, confirmed_total: str) -> dict[str, Any]:
        from vinted_mcp import checkout
        from vinted_mcp.http import UnknownOutcomeError

        code = self._codes.get(str(purchase_id))
        if not code:
            raise VintedError("checkout_pay: no prepared checkout in memory; prepare again")
        try:
            out = checkout.pay(self.v, purchase_id, code, confirmed_total)
        except checkout.CheckoutError as exc:  # raised only before any payment request was sent
            raise VintedError(f"checkout_pay: {exc}"[:200]) from exc
        except UnknownOutcomeError as exc:
            raise UncertainOutcome(f"checkout_pay: {exc}"[:200]) from exc
        finally:
            self._codes.pop(str(purchase_id), None)  # a code is good for one attempt
        return {"status": out.get("status"), "reason": out.get("reason"), "checkout_url": out.get("checkout_url")}
