"""notes.txt: what the seller knows. Its values always beat the AI.

Format, one fact per line, keys in French or English, case and accents ignored:

    taille: M
    marque: Levi's
    état: très bon            (neuf avec étiquette | neuf sans étiquette | très bon | bon | satisfaisant)
    prix: 25                  (euros, "25,50 €" works)
    plancher: 18              (lowest price the booster may ever go to)
    défauts: petite tache manche gauche; ourlet décousu
    couleur: bleu
    matière: coton
    mesures: aisselle-aisselle 52 cm, longueur 70 cm
    emplacement: bac-2
    achat: 4                  (purchase cost, for margins)
    jamais porté              (a free line; also means "neuf sans étiquette" when no état is given)

Any other line is kept as a remark and shown to the LLM. Something that cannot be read safely
(an unknown state, a price that is not a number) becomes a question, never a guess.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict

#: Vinted condition ids (status ids used by search and uploads).
CONDITIONS = {
    "neuf avec etiquette": 6,
    "neuf sans etiquette": 1,
    "tres bon": 2,
    "bon": 3,
    "satisfaisant": 4,
}
CONDITION_LABELS = {
    6: "Neuf avec étiquette", 1: "Neuf sans étiquette", 2: "Très bon état", 3: "Bon état", 4: "Satisfaisant",
}

_KEYS = {
    "size": ("taille", "size", "pointure"),
    "brand": ("marque", "brand"),
    "condition": ("etat", "condition", "state"),
    "price": ("prix", "price", "prix de vente"),
    "floor_price": ("plancher", "prix plancher", "prix min", "prix minimum", "floor", "min"),
    "defects": ("defaut", "defauts", "defects", "defect", "default", "defauts visibles"),
    "color": ("couleur", "couleurs", "color", "colour"),
    "material": ("matiere", "matieres", "composition", "material"),
    "measurements": ("mesures", "dimensions", "measurements"),
    "location": ("emplacement", "bac", "rangement", "location"),
    "cost": ("achat", "cout", "prix d'achat", "cost"),
}
_ALIAS = {alias: field for field, aliases in _KEYS.items() for alias in aliases}


def fold(s: str) -> str:
    """Lowercase, no accents, single spaces."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.lower()).strip()


def parse_condition(text: str) -> int | None:
    t = fold(text).replace("etiquettes", "etiquette").replace(" etat", "").replace("etat ", "")
    for label, cid in CONDITIONS.items():  # dict order puts "tres bon" before "bon"
        if t == label or t.startswith(label + " ") or t == label + "s":
            return cid
    if t in ("jamais porte", "jamais portee", "jamais utilise", "jamais utilisee"):
        return 1
    return None


def parse_price(text: str) -> Decimal | None:
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|euros?)?\s*", fold(text).replace("€", " €"))
    if not m:
        return None
    try:
        v = Decimal(m.group(1).replace(",", "."))
    except InvalidOperation:
        return None
    return v if v > 0 else None


class Notes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: str | None = None
    brand: str | None = None
    condition_id: int | None = None
    price: Decimal | None = None
    floor_price: Decimal | None = None
    defects: list[str] = []
    color: str | None = None
    material: str | None = None
    measurements: str | None = None
    location: str | None = None
    cost: Decimal | None = None
    never_worn: bool = False
    remarks: list[str] = []
    questions: list[str] = []  # what could not be read safely

    def for_llm(self) -> str:
        """Compact text block for the describe prompt (empty when nothing is known)."""
        parts = []
        for key in ("brand", "size", "color", "material", "measurements"):
            v = getattr(self, key)
            if v:
                parts.append(f"{key}: {v}")
        if self.condition_id:
            parts.append(f"condition: {CONDITION_LABELS[self.condition_id]}")
        if self.never_worn:
            parts.append("never worn")
        if self.defects:
            parts.append("defects: " + "; ".join(self.defects))
        parts.extend(f"note: {r}" for r in self.remarks)
        return "\n".join(parts)


def parse_notes(text: str | None) -> Notes:
    n = Notes()
    if not text:
        return n
    state_text: str | None = None
    for raw in text.splitlines():
        line = raw.strip().lstrip("-•*").strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(":")
        field = _ALIAS.get(fold(key)) if sep else None
        value = value.strip()
        if field is None:
            if fold(line) in ("jamais porte", "jamais portee", "jamais utilise", "jamais utilisee"):
                n.never_worn = True
            else:
                n.remarks.append(line)
            continue
        if not value:
            continue
        if field == "condition":
            state_text = value
        elif field in ("price", "floor_price", "cost"):
            p = parse_price(value)
            if p is None:
                n.questions.append(f"notes.txt: « {key.strip()}: {value} » n'est pas un montant lisible.")
            else:
                setattr(n, field, p)
        elif field == "defects":
            n.defects.extend(d.strip() for d in value.split(";") if d.strip())
        else:
            setattr(n, field, value)
    if state_text is not None:
        cid = parse_condition(state_text)
        if cid is None:
            n.questions.append(
                f"notes.txt: état « {state_text} » inconnu. Valeurs possibles : "
                "neuf avec étiquette, neuf sans étiquette, très bon, bon, satisfaisant."
            )
        else:
            n.condition_id = cid
    elif n.never_worn:
        n.condition_id = CONDITIONS["neuf sans etiquette"]
    if n.price is not None and n.floor_price is not None and n.floor_price > n.price:
        n.questions.append("notes.txt: le prix plancher est au-dessus du prix.")
    return n
