"""Lottie-first monochrome analysis for Telegram collectible gifts.

Inspired by the public research approach described in:
https://github.com/bleach-hub/monochrome_gifts

This module is an independent implementation. The referenced repository has no
license file, so none of its source code is copied here.
"""
import colorsys
import json
import math
from io import BytesIO

try:
    from PIL import Image, ImageStat
except ImportError:
    Image = None
    ImageStat = None

try:
    from rlottie_python import LottieAnimation
except Exception:
    LottieAnimation = None

try:
    from colorspacious import cspace_convert, deltaE
except Exception:
    cspace_convert = None
    deltaE = None

Lottie_AVAILABLE = LottieAnimation is not None and Image is not None
CAM_AVAILABLE = cspace_convert is not None and deltaE is not None
MONO_LOTTIE_VERSION = "fragment-lottie-dominant-v1"
MONO_TRUE_THRESHOLD = 80.0
MONO_FALSE_THRESHOLD = 62.0
REMOVED_LAYER_NAMES = {"background", "pattern", "color icon"}


def _walk_shapes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_shapes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_shapes(child)


def _unit_rgb(values):
    if not isinstance(values, (list, tuple)) or len(values) < 3:
        return None
    try:
        rgb = tuple(max(0, min(255, int(round(float(v) * 255)))) for v in values[:3])
    except (TypeError, ValueError, OverflowError):
        return None
    return rgb


def extract_background_rgb(animation_data):
    """Read the exact backdrop fill from the Lottie Background layer."""
    if not isinstance(animation_data, dict):
        return None
    for layer in animation_data.get("layers", []):
        if not isinstance(layer, dict) or str(layer.get("nm", "")).strip().casefold() != "background":
            continue
        for node in _walk_shapes(layer.get("shapes", [])):
            kind = node.get("ty")
            if kind == "gf":
                key = node.get("g", {}).get("k", {}).get("k", [])
                if isinstance(key, list) and len(key) >= 4:
                    color = _unit_rgb(key[1:4])
                    if color is not None:
                        return color
            if kind == "fl":
                key = node.get("c", {}).get("k", [])
                if isinstance(key, list) and len(key) >= 3 and not isinstance(key[0], list):
                    color = _unit_rgb(key[:3])
                    if color is not None:
                        return color
    return None


def remove_non_gift_layers(animation_data):
    """Return a detached Lottie document without backdrop/pattern/icon layers."""
    if not isinstance(animation_data, dict):
        raise ValueError("Lottie document must be an object")
    cleaned = dict(animation_data)
    layers = animation_data.get("layers")
    if not isinstance(layers, list):
        raise ValueError("Lottie document has no layers array")
    cleaned["layers"] = [
        layer for layer in layers
        if not (
            isinstance(layer, dict)
            and str(layer.get("nm", "")).strip().casefold() in REMOVED_LAYER_NAMES
        )
    ]
    if len(cleaned["layers"]) == len(layers):
        raise ValueError("Lottie backdrop layers were not found")
    if not cleaned["layers"]:
        raise ValueError("Lottie has no gift layers after backdrop removal")
    return cleaned


def _dominant_rgba(image):
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    alpha_values = list(alpha.getdata())
    visible = sum(value >= 180 for value in alpha_values)
    total = max(1, len(alpha_values))
    visible_ratio = visible / total
    if visible < 25 or visible_ratio > 0.97:
        raise ValueError("Rendered gift layer has no reliable transparent mask")

    bbox = alpha.getbbox()
    if not bbox:
        raise ValueError("Rendered gift layer is empty")
    rgba = rgba.crop(bbox)
    alpha = rgba.getchannel("A").point(lambda value: 255 if value >= 180 else 0)
    stats = ImageStat.Stat(rgba.convert("RGB"), mask=alpha)
    if not stats.count or stats.count[0] <= 0:
        raise ValueError("No opaque gift pixels")
    return tuple(int(round(channel)) for channel in stats.mean[:3]), visible_ratio


def render_gift_dominant_color(animation_data):
    """Render the isolated gift layer and calculate its alpha-masked mean color."""
    if not Lottie_AVAILABLE:
        raise RuntimeError("rlottie-python/Pillow unavailable")
    cleaned = remove_non_gift_layers(animation_data)
    animation = LottieAnimation.from_data(json.dumps(cleaned, separators=(",", ":")))
    try:
        frame_count = int(animation.lottie_animation_get_totalframe())
    except Exception:
        frame_count = 4
    frame = min(3, max(0, frame_count - 1))
    rendered = animation.render_pillow_frame(frame_num=frame)
    return _dominant_rgba(rendered)


def _fallback_cam_delta(rgb_a, rgb_b):
    # CIE Lab fallback when colorspacious is not installed.
    def lab(rgb):
        channels = []
        for value in rgb:
            v = value / 255.0
            channels.append(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4)
        r, g, b = channels
        x = (r * .4124564 + g * .3575761 + b * .1804375) / .95047
        y = (r * .2126729 + g * .7151522 + b * .0721750)
        z = (r * .0193339 + g * .1191920 + b * .9503041) / 1.08883
        def p(v):
            return v ** (1 / 3) if v > .008856451679 else 7.787037037 * v + 16 / 116
        fx, fy, fz = p(x), p(y), p(z)
        return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))
    a, b = lab(rgb_a), lab(rgb_b)
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def compare_dominant_colors(background_rgb, gift_rgb):
    """Independent weighted CAM02-UCS/RGB/HSV similarity calculation."""
    if CAM_AVAILABLE:
        bg_cam = cspace_convert(background_rgb, "sRGB255", "CAM02-UCS")
        fg_cam = cspace_convert(gift_rgb, "sRGB255", "CAM02-UCS")
        cam_delta = float(deltaE(bg_cam, fg_cam))
        metric = "CAM02-UCS"
    else:
        cam_delta = _fallback_cam_delta(background_rgb, gift_rgb)
        metric = "CIE Lab fallback"

    rgb_distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(background_rgb, gift_rgb)))
    bg_hsv = colorsys.rgb_to_hsv(*(value / 255.0 for value in background_rgb))
    fg_hsv = colorsys.rgb_to_hsv(*(value / 255.0 for value in gift_rgb))
    raw_hue = abs(bg_hsv[0] - fg_hsv[0]) * 360.0
    hue_difference = min(raw_hue, 360.0 - raw_hue)
    saturation_difference = abs(bg_hsv[1] - fg_hsv[1])

    cam_similarity = 100.0 * math.exp(-(cam_delta ** 2) / (2.0 * 18.04))
    rgb_similarity = max(0.0, 100.0 - rgb_distance / 150.0 * 100.0)
    hue_similarity = 100.0 - min(100.0, hue_difference / 45.0 * 100.0)
    chroma_similarity = 100.0 - min(100.0, saturation_difference / 0.30 * 100.0)

    if bg_hsv[1] < 0.20 and fg_hsv[1] < 0.20:
        weights = (0.40, 0.30, 0.20, 0.10)
    else:
        weights = (0.50, 0.20, 0.20, 0.10)
    score = sum(weight * value for weight, value in zip(
        weights, (cam_similarity, rgb_similarity, hue_similarity, chroma_similarity)
    ))
    score = round(max(0.0, min(100.0, score)), 2)

    if score >= MONO_TRUE_THRESHOLD:
        verdict = True
    elif score <= MONO_FALSE_THRESHOLD:
        verdict = False
    else:
        verdict = None

    return {
        "is_monochrome": verdict,
        "score": score,
        "confidence": "high" if verdict is not None else "medium",
        "reason": "Сравнение доминирующего цвета модели с точным цветом Lottie-фона",
        "mono_rule_version": MONO_LOTTIE_VERSION,
        "background_rgb": tuple(background_rgb),
        "gift_rgb": tuple(gift_rgb),
        "cam_delta": round(cam_delta, 3),
        "rgb_distance": round(rgb_distance, 2),
        "hue_difference": round(hue_difference, 2),
        "saturation_difference": round(saturation_difference, 4),
        "color_metric": metric,
    }


def analyze_lottie_document(animation_data):
    background = extract_background_rgb(animation_data)
    if background is None:
        raise ValueError("Could not extract exact Background layer color")
    gift, visible_ratio = render_gift_dominant_color(animation_data)
    result = compare_dominant_colors(background, gift)
    result["visible_ratio"] = round(visible_ratio, 4)
    return result
