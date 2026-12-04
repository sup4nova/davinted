"""A small, mockable view of Vinted. Everything returns plain dicts; tests use a fake.

``RealVinted`` wraps the pinned vinted-mcp client. Its pacing lock and 429 handling stay in force;
a refusal (403, anti-bot, 429) raises :class:`VintedBlocked`, which stops the run: we never
retry around a block.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol


class VintedError(Exception):
    """A request failed; the item can be tried again later."""


class VintedBlocked(VintedError):
    """Vinted refused (403, anti-bot, 429). The run stops here."""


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

    @classmethod
    def from_session(cls, session_file: str | None = None) -> RealVinted:
        from vinted_mcp import build_client

        return cls(build_client(required=True, path=session_file or None))

    # -- helpers -----------------------------------------------------------------------

    def _ok(self, r: Any, what: str) -> Any:
        if r.ok:
            return r
        reason = getattr(r, "error_reason", "") or f"HTTP {getattr(r, 'status', 0)}"
        if getattr(r, "blocked", False) or getattr(r, "status", 0) in (403, 429):
            raise VintedBlocked(f"{what}: {reason}"[:200])
        raise VintedError(f"{what}: {reason}"[:200])

    def _call(self, what: str, fn, *a, **kw):
        from vinted_mcp.http import ApiError

        try:
            return fn(*a, **kw)
        except ApiError as exc:
            text = str(exc)
            if getattr(exc, "status", 0) in (403, 429) or "anti-bot" in text:
                raise VintedBlocked(f"{what}: {text[:160]}") from exc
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
