"""Turns the LLM's answer and Vinted's proposals into listing fields, and decides review or ready.

Pure: no database, no network. The rules, all of which send the item to the human instead of
guessing:

- an id the LLM gives that is not in the list it was offered is dropped (verbatim list or nothing);
- a required attribute without a value, a missing condition or price, an unknown brand;
- a low confidence on a field the seller did not state in notes.txt;
- questions from the LLM or from unreadable notes;
- a price that only the LLM estimated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..config import PrepareCfg, PricingCfg
from ..intake.notes import CONDITION_LABELS, fold
from ..llm.schemas import DescribeOutput
from ..pricing import choose_price

_OUTSIDE_VINTED = re.compile(r"(https?://|www\.|\b\w+@\w+\.\w+|whats\s?app|telegram|paypal|virement|\b0\d(?:[ .]?\d{2}){4}\b)",
                             re.IGNORECASE)


@dataclass
class Assembled:
    fields: dict[str, Any] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.reasons and not self.questions


def _match_size(options: list[dict[str, Any]], wanted: str) -> int | None:
    """Notes say "M" or "W32"; Vinted options read "M / 38 / 10". Match a whole token only."""
    w = fold(wanted)
    for o in options:
        tokens = {fold(t) for t in re.split(r"[/|,]", o["title"])}
        if w == fold(o["title"]) or w in tokens:
            return o["id"]
    return None


def assemble(*, out: DescribeOutput, notes: dict[str, Any], enrichment: dict[str, Any], attributes: list[dict[str, Any]],
             attributes_category: int | None, categories: dict[int, dict[str, Any]], package_sizes: list[dict[str, Any]],
             brand: dict[str, Any] | None, price_rec: dict[str, Any] | None, prepare: PrepareCfg,
             pricing: PricingCfg) -> Assembled:
    a = Assembled()
    f = a.fields
    low = prepare.min_confidence
    conf = out.confidence

    def doubt(name: str) -> None:
        v = conf.get(name)
        if v is not None and v < low:
            a.reasons.append(f"confiance faible : {name} ({v:.2f})")

    # -- category: only an id Vinted proposed
    cands = [c["id"] for c in enrichment.get("category_candidates") or []]
    cat = out.category_id if out.category_id in cands else None
    if not cands:
        a.reasons.append("Vinted n'a proposé aucune catégorie")
    elif cat is None:
        cat = cands[0]
        a.reasons.append("catégorie choisie par défaut (la première proposée par Vinted)")
    else:
        doubt("category")
    if cat is not None:
        f["catalog_id"] = cat
        f["category_path"] = (categories.get(cat) or {}).get("path")

    # -- condition: notes win
    cond = notes.get("condition_id") or (out.condition_id if out.condition_id in CONDITION_LABELS else None)
    if cond is None:
        a.reasons.append("état de l'article inconnu")
    else:
        f["condition_id"] = cond
        if not notes.get("condition_id"):
            doubt("condition")

    # -- attributes, verbatim ids only; the list belongs to the category it was fetched for
    values: dict[str, list[int]] = {}
    if cat is not None and cat != attributes_category:
        a.reasons.append("catégorie différente de celle des attributs demandés : à vérifier")
    elif cat is not None:
        for attr in attributes:
            code, opts = attr["code"], attr["options"]
            valid = {o["id"] for o in opts}
            given = out.attributes.get(code, [])
            kept = [i for i in dict.fromkeys(given) if i in valid]
            if len(kept) < len(given):
                a.reasons.append(f"valeur refusée pour « {attr['title']} » (hors de la liste Vinted)")
            if code == "size" and notes.get("size"):
                forced = _match_size(opts, notes["size"])
                if forced is None:
                    a.questions.append(f"Taille « {notes['size']} » introuvable dans la liste Vinted : laquelle choisir ?")
                else:
                    kept = [forced]
            if kept:
                values[code] = kept
            elif attr["required"]:
                a.reasons.append(f"attribut requis manquant : {attr['title']}")
        if attributes:
            doubt("attributes")
    f["attributes"] = values
    f["size_id"] = (values.get("size") or [None])[0]
    f["color_ids"] = values.get("color", [])

    # -- brand: notes win; only an exact Vinted match is stored as an id
    name = notes.get("brand") or out.brand
    if name:
        if brand:
            f["brand_id"], f["brand_title"] = brand["id"], brand["title"]
            if not notes.get("brand"):
                doubt("brand")
        else:
            f["brand_id"], f["brand_title"] = None, name
            a.reasons.append(f"marque non reconnue par Vinted : {name}")

    # -- package size
    if package_sizes:
        pick = None
        if len(package_sizes) == 1:
            pick = package_sizes[0]
        elif prepare.default_package:
            pick = next((p for p in package_sizes if fold(p["title"] or "") == fold(prepare.default_package)), None)
        if pick:
            f["package_size_id"] = pick["id"]
        else:
            a.reasons.append("format de colis à choisir")

    # -- price
    nprice = notes.get("price")
    price = choose_price(notes_price=Decimal(str(nprice)) if nprice else None, vinted=price_rec,
                         llm_estimate=out.price_estimate, discount_pct=pricing.discount_pct, rounding=pricing.rounding)
    if price is None:
        a.reasons.append("aucun prix : ni notes, ni suggestion Vinted, ni estimation")
    else:
        f["price"], f["price_source"] = price.amount, price.source
        if price.source == "llm":
            a.reasons.append("prix estimé par l'IA seulement")
        if price.source != "notes":
            doubt("price")
    if notes.get("floor_price"):
        f["floor_price"] = Decimal(str(notes["floor_price"]))

    # -- text
    f["title"], f["description"] = out.title.strip(), out.description.strip()
    if _OUTSIDE_VINTED.search(out.title + " " + out.description):
        a.reasons.append("lien, e-mail, téléphone ou paiement hors Vinted dans le texte")
    a.questions.extend(q for q in out.questions if q)
    f["confidence"] = conf
    a.reasons = list(dict.fromkeys(a.reasons))
    a.questions = list(dict.fromkeys(a.questions))
    return a
