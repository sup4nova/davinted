"""A pasted vinted search URL becomes structured filters, shown to the user before saving.

Written from the public shape of the URLs (``search_text``, ``catalog[]``, ``brand_ids[]``...), no code reused.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

LISTS = {"catalog[]": "catalog_ids", "catalog": "catalog_ids", "catalog_ids[]": "catalog_ids", "brand_ids[]": "brand_ids",
         "brand_ids": "brand_ids", "size_ids[]": "size_ids", "size_ids": "size_ids", "color_ids[]": "color_ids",
         "color_ids": "color_ids", "status_ids[]": "conditions", "status_ids": "conditions", "status[]": "conditions"}
NUMBERS = {"price_from": "price_from", "price_to": "price_to"}


class BadSearchUrl(ValueError):
    pass


@dataclass
class ParsedSearch:
    filters: dict[str, object] = field(default_factory=dict)
    ignored: dict[str, list[str]] = field(default_factory=dict)  # parameters we do not use, shown to the user

    def summary(self) -> str:
        f, out = self.filters, []
        if f.get("text"):
            out.append(f"texte « {f['text']} »")
        for key, label in (("catalog_ids", "catégories"), ("brand_ids", "marques"), ("size_ids", "tailles"),
                           ("color_ids", "couleurs"), ("conditions", "états")):
            if f.get(key):
                out.append(f"{label} {', '.join(map(str, f[key]))}")
        if f.get("price_from") is not None or f.get("price_to") is not None:
            out.append(f"prix {f.get('price_from', '…')} – {f.get('price_to', '…')} €")
        return " · ".join(out) or "aucun filtre (toutes les annonces)"


def _ints(values: list[str]) -> list[int]:
    out: list[int] = []
    for v in values:
        for part in v.split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
    return out


def parse_search_url(url: str) -> ParsedSearch:
    p = urlparse(url.strip())
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or not (host.startswith(("www.vinted.", "vinted."))):
        raise BadSearchUrl("ce n'est pas une adresse de recherche vinted")
    q = parse_qs(p.query, keep_blank_values=False)
    res = ParsedSearch()
    for key, values in q.items():
        if key == "search_text":
            res.filters["text"] = values[0].strip()
        elif key in LISTS:
            res.filters.setdefault(LISTS[key], [])
            res.filters[LISTS[key]] = sorted({*res.filters[LISTS[key]], *_ints(values)})  # type: ignore[arg-type]
        elif key in NUMBERS:
            try:
                res.filters[NUMBERS[key]] = float(values[0].replace(",", "."))
            except ValueError:
                res.ignored[key] = values
        else:
            res.ignored[key] = values
    for k in list(res.filters):
        if res.filters[k] in ([], "", None):
            del res.filters[k]
    return res
