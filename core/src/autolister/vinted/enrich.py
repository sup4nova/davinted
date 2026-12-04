"""Zero-token step: what Vinted itself proposes for an item, with a small disk cache.

Step one runs before the LLM (category candidates, required attributes). Step two, the price
suggestion, runs after it, once brand and condition are known: a better price for no token.
Only the main photo is uploaded here; all photos are uploaded again at publication.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from .api import VintedApi

CACHE_TTL_S = 7 * 24 * 3600


class Cache:
    """JSON files under data/cache, one per key, written atomically."""

    def __init__(self, root: Path, ttl_s: int = CACHE_TTL_S, clock=time.time) -> None:
        self.root, self.ttl_s, self.clock = root, ttl_s, clock

    def get_or_set(self, key: str, make):
        path = self.root / f"{key}.json"
        try:
            blob = json.loads(path.read_text(encoding="utf-8"))
            if self.clock() - blob["at"] < self.ttl_s:
                return blob["value"]
        except (OSError, ValueError, KeyError):
            pass
        value = make()
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"at": self.clock(), "value": value}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return value


class Enricher:
    def __init__(self, api: VintedApi, cache: Cache) -> None:
        self.api, self.cache = api, cache

    def categories(self) -> dict[int, dict[str, Any]]:
        flat = self.cache.get_or_set("categories", self.api.categories)
        return {int(c["id"]): c for c in flat}

    def attributes(self, catalog_id: int) -> list[dict[str, Any]]:
        return self.cache.get_or_set(f"attributes-{catalog_id}", lambda: self.api.attributes(catalog_id))

    def package_sizes(self, catalog_id: int) -> list[dict[str, Any]]:
        return self.cache.get_or_set(f"packages-{catalog_id}", lambda: self.api.package_sizes(catalog_id))

    def candidates(self, main_photo: Path) -> dict[str, Any]:
        """Upload the main photo and ask Vinted where it would put it."""
        session_id = str(uuid.uuid4())
        up = self.api.upload_photo(main_photo, session_id)
        meta = [{"image_id": up["hr_id"], "orientation": "0"}] if up.get("hr_id") else []
        cats = self.categories()
        ids = [c for c in self.api.category_candidates(session_id, meta) if c in cats][:5]
        return {"upload_session_id": session_id, "photo_ids": [up["id"]], "image_metadata": meta,
                "category_candidates": [{"id": c, "path": cats[c].get("path") or cats[c].get("title")} for c in ids]}

    def colors(self) -> list[dict[str, Any]]:
        return self.cache.get_or_set("colors", self.api.colors)

    def for_category(self, catalog_id: int) -> dict[str, Any]:
        """What the category asks for, every option kept, and its package sizes.

        Vinted lists ``condition`` as a required attribute and ``brand`` and ``color`` with no
        options: condition and brand have their own fields, and colours come from one shared list.
        """
        attrs = [a for a in self.attributes(catalog_id) if a["code"] not in ("brand", "condition", "color")]
        attrs.append({"code": "color", "title": "Couleur", "required": False, "options": self.colors()})
        return {"attributes": attrs, "package_sizes": self.package_sizes(catalog_id)}

    def price(self, enrichment: dict[str, Any], catalog_id: int, brand_id: int | None,
              condition_id: int | None) -> dict[str, Any] | None:
        return self.api.price_suggestion(catalog_id, brand_id, condition_id, enrichment.get("image_metadata") or [])
