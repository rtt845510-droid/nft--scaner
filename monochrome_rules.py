"""Deterministic, area-weighted monochrome scoring for Portal gift artwork.

The rule compares each visible gift pixel with the estimated backdrop at the
same location. It tolerates small neutral details (metal, highlights, sticks)
but requires a majority of the visible gift area to share the backdrop's
perceptual colour family.
"""
from math import isfinite

MONO_RULE_VERSION = "area-lab-v2"

# Calibrated against the user's Portal examples:
# warm red on coral and green on green pass; red on copper and orange on
# rosewood fail. These are perceptual tolerances, not exact RGB equality.
MATCH_DELTA_E_MAX = 42.0
MATCH_HUE_GAP_MAX = 0.095       # normalized hue circle: 0.095 ~= 34 degrees
NEUTRAL_CHROMA_MAX = 18.0       # C* in CIE Lab
NEUTRAL_ACCENT_WEIGHT = 0.25    # neutral metal/highlights count as small accents
MONO_TRUE_AREA_RATIO = 0.52
MONO_FALSE_AREA_RATIO = 0.30


def pixel_match_weight(delta_e, hue_gap, object_chroma, background_chroma):
    """Return an area weight in [0, 1] for one visible object pixel."""
    values = (delta_e, hue_gap, object_chroma, background_chroma)
    try:
        de, hue, obj_c, bg_c = (float(value) for value in values)
    except (TypeError, ValueError):
        return 0.0
    if not all(isfinite(value) for value in (de, hue, obj_c, bg_c)):
        return 0.0

    # Grey/white/black details have no stable hue. They are allowed as accents,
    # but never let a neutral-only object pass as a backdrop-colour match.
    if obj_c < NEUTRAL_CHROMA_MAX:
        if bg_c < NEUTRAL_CHROMA_MAX and de <= MATCH_DELTA_E_MAX:
            return 1.0
        return NEUTRAL_ACCENT_WEIGHT

    # A saturated gift pixel cannot be a colour match to a neutral backdrop.
    if bg_c < NEUTRAL_CHROMA_MAX:
        return 0.0

    return 1.0 if de <= MATCH_DELTA_E_MAX and hue <= MATCH_HUE_GAP_MAX else 0.0


def score_area_similarity(delta_es, hue_gaps, object_chromas, background_chromas):
    """Score the share of the whole segmented gift area matching its backdrop.

    Returns the weighted score plus transparent diagnostics for tests/logging.
    Inputs must contain one value per visible object pixel.
    """
    lengths = {
        len(delta_es),
        len(hue_gaps),
        len(object_chromas),
        len(background_chromas),
    }
    if len(lengths) != 1:
        raise ValueError("All pixel feature arrays must have equal length")
    total = len(delta_es)
    if total == 0:
        raise ValueError("Cannot score an empty object mask")

    weighted = 0.0
    matched = 0
    neutral = 0
    mismatched = 0
    for de, hue, obj_c, bg_c in zip(
        delta_es, hue_gaps, object_chromas, background_chromas
    ):
        weight = pixel_match_weight(de, hue, obj_c, bg_c)
        weighted += weight
        if weight >= 1.0:
            matched += 1
        elif weight > 0.0:
            neutral += 1
        else:
            mismatched += 1

    score = weighted / total
    if score >= MONO_TRUE_AREA_RATIO:
        verdict = True
    elif score <= MONO_FALSE_AREA_RATIO:
        verdict = False
    else:
        verdict = None

    return {
        "score": score,
        "is_monochrome": verdict,
        "matched_ratio": matched / total,
        "neutral_accent_ratio": neutral / total,
        "mismatched_ratio": mismatched / total,
        "weighted_points": weighted,
        "total_pixels": total,
    }
