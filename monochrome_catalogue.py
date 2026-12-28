"""Audited Telegram gift monochrome classifier.

Based on the public GiftFinder approach: classify exact collection/model/backdrop
combinations using a conservative, precomputed visual catalogue. The catalogue
was generated from 7,940 model images and 80 Telegram backdrops; only positively
matched combinations are allow-listed. Unknown/new models remain UNKNOWN.
Source project and data: https://github.com/Misha20062006/giftfinder
Source licence: UNLICENSE (public domain dedication).
"""
import json
import re
from functools import lru_cache
from pathlib import Path

RULE_VERSION = "giftfinder-audited-pairs-2026-11-01"
BASE = Path(__file__).resolve().parent


def canonical(value):
    value = str(value or "").replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", value).strip().casefold()


def collection_key(value):
    return re.sub(r"[^a-z0-9]", "", canonical(value))


def _strip_collection_number(value):
    return re.sub(r"\s*#?\d+\s*$", "", str(value or "").strip())


@lru_cache(maxsize=1)
def _load():
    pairs = json.loads((BASE / "monochrome_pairs.json").read_text(encoding="utf-8"))
    model_index = json.loads((BASE / "monochrome_model_index.json").read_text(encoding="utf-8"))
    if pairs.get("schema") != 1 or not isinstance(pairs.get("models"), list):
        raise ValueError("Invalid monochrome pair catalogue")
    if model_index.get("schema") != 1 or not isinstance(model_index.get("collections"), dict):
        raise ValueError("Invalid monochrome model index")

    pairs_by_key = {}
    for row in pairs["models"]:
        key = (collection_key(row.get("collection")), canonical(row.get("model")))
        if not all(key):
            continue
        pairs_by_key[key] = {
            "family": row.get("family", ""),
            "backdrops": tuple(row.get("backdrops") or ()),
            "backdrop_keys": frozenset(canonical(x) for x in row.get("backdrops") or ()),
        }

    known = {}
    names = {}
    for collection, models in model_index["collections"].items():
        ckey = collection_key(collection)
        names[ckey] = collection
        known[ckey] = frozenset(canonical(model) for model in models if model)
    return pairs, pairs_by_key, known, names


def resolve_collection(value):
    """Resolve a Portal collection field or title like Ice Cream #123."""
    _, _, _, names = _load()
    candidate = _strip_collection_number(value)
    key = collection_key(candidate)
    if not key:
        return None
    if key in names:
        return names[key]
    matches = [name for compact, name in names.items() if key.startswith(compact) and key[len(compact):].isdigit()]
    return max(matches, key=len) if matches else None


def classify(collection, model, backdrop):
    pairs, pairs_by_key, known, _ = _load()
    resolved_collection = resolve_collection(collection)
    if not resolved_collection or not model or not backdrop:
        return {
            "is_monochrome": None, "score": None, "confidence": "none",
            "reason": "Недостаточно точных атрибутов коллекции, модели или фона",
            "mono_rule_version": RULE_VERSION, "analysis_source": "audited_pair_catalogue",
        }

    ckey = collection_key(resolved_collection)
    mkey = canonical(model)
    bkey = canonical(backdrop)
    pair = pairs_by_key.get((ckey, mkey))

    if pair is not None:
        accepted = bkey in pair["backdrop_keys"]
        return {
            "is_monochrome": accepted,
            "score": 100.0 if accepted else 0.0,
            "confidence": "high",
            "reason": (
                "Точная пара коллекция/модель/фон есть в проверенном монохромном каталоге"
                if accepted else
                "Модель известна, но этот фон не входит в проверенные монохромные сочетания"
            ),
            "mono_rule_version": RULE_VERSION,
            "analysis_source": "audited_pair_catalogue",
            "color_family": pair["family"],
            "allowed_backdrops": list(pair["backdrops"]),
            "catalog_version": pairs.get("version", "unknown"),
            "catalog_coverage": pairs.get("coverage", {}),
        }

    if mkey in known.get(ckey, frozenset()):
        return {
            "is_monochrome": False, "score": 0.0, "confidence": "high",
            "reason": "Модель проверена в каталоге, но не прошла консервативный монохромный отбор",
            "mono_rule_version": RULE_VERSION,
            "analysis_source": "audited_pair_catalogue",
            "color_family": None, "allowed_backdrops": [],
            "catalog_version": pairs.get("version", "unknown"),
        }

    return {
        "is_monochrome": None, "score": None, "confidence": "none",
        "reason": "Новая или неизвестная модель: в каталоге нет проверенного результата",
        "mono_rule_version": RULE_VERSION,
        "analysis_source": "audited_pair_catalogue",
        "catalog_version": pairs.get("version", "unknown"),
    }


def coverage():
    pairs, _, known, _ = _load()
    return {
        **(pairs.get("coverage") or {}),
        "collections_in_model_index": len(known),
        "version": pairs.get("version", "unknown"),
    }
