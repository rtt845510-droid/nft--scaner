import os
import re
import html
import asyncio
import inspect
import importlib
import importlib.metadata
import statistics
import colorsys
from collections import deque
from io import BytesIO
from urllib.parse import urlparse

import aiohttp
import aportalsmp as portals
from aportalsmp import update_auth
from supabase import create_client
from monochrome_rules import MONO_RULE_VERSION, score_area_similarity

try:
    from PIL import Image, ImageFile, ImageOps, ImageFilter
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    PIL_AVAILABLE = True
except ImportError:
    Image = None
    ImageFile = None
    ImageOps = None
    ImageFilter = None
    PIL_AVAILABLE = False


# ============================================================
# CONFIG
# ============================================================

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
TG_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

TG_API_ID = os.environ.get("TG_API_ID")
TG_API_HASH = os.environ.get("TG_API_HASH")
TG_SESSION_STRING = os.environ.get("TG_SESSION_STRING")

try:
    SELL_FEE_RATE = float(os.environ.get("PORTAL_SELL_FEE_RATE", "0"))
except (ValueError, TypeError):
    SELL_FEE_RATE = 0.0

SELL_FEE_RATE = max(0.0, min(SELL_FEE_RATE, 0.5))

MAX_CROSS_COLLECTIONS = 6
MIN_COMPARABLES = 3
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_DOWNLOAD_ATTEMPTS = 3
IMAGE_TIMEOUT = 25
IMAGE_ANALYSIS_SIZE = (192, 192)

# Настройки цветового анализа. Это не «магические» универсальные числа:
# они используются вместе с оценкой качества фона и уверенности сегментации.
MONO_MASK_DELTA_E = 12.0
MONO_BORDER_RATIO = 0.10
MONO_CENTER_MARGIN = 0.10
MONO_MIN_OBJECT_RATIO = 0.025
MONO_MAX_OBJECT_RATIO = 0.88
# Area-colour thresholds are defined centrally in monochrome_rules.py.

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

ALIASES = {
    "мифическая маска": "myth mask",
    "миф маска": "myth mask",
    "mythical mask": "myth mask",
    "chill flame": "chill flame",
    "berry box": "berry box",
}


# ============================================================
# HELPERS
# ============================================================

def normalize(value):
    value = str(value or "").lower().strip()
    value = value.replace("ё", "е")
    value = re.sub(r"[\s_-]+", " ", value)
    value = re.sub(r"[^\w ]", "", value)
    return value.strip()


def resolve_name(name, mapping):
    if not name or not isinstance(mapping, dict):
        return None

    wanted = normalize(name)
    wanted = normalize(ALIASES.get(wanted, wanted))

    for key in mapping:
        if normalize(key) == wanted:
            return key

    return None


def field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def to_dict(obj):
    if isinstance(obj, dict):
        return obj

    for method_name in ("toDict", "model_dump", "dict"):
        method = getattr(obj, method_name, None)
        if callable(method):
            try:
                result = method()
                if isinstance(result, dict):
                    return result
            except Exception:
                pass

    if hasattr(obj, "__dict__"):
        try:
            return vars(obj)
        except Exception:
            pass

    return None


def first_value(obj, names, default=None):
    for name in names:
        value = field(obj, name)
        if value is not None and value != "":
            return value
    return default


def readable_value(value):
    if value is None:
        return None

    if isinstance(value, (str, int, float)):
        return str(value)

    for name in ("name", "title", "value", "slug"):
        result = field(value, name)
        if result is not None:
            return str(result)

    return str(value)


def find_nested_number(data, depth=0):
    """Ищет номер только по понятным названиям полей."""
    if depth > 4:
        return None

    if isinstance(data, dict):
        preferred = (
            "external_collection_number", "number", "gift_number",
            "serial_number", "serial", "gift_num", "num",
        )
        for key in preferred:
            value = data.get(key)
            if value is not None and not isinstance(value, (dict, list)):
                text = str(value).strip().lstrip("#")
                if text.isdigit():
                    return text

        for value in data.values():
            if isinstance(value, (dict, list)):
                result = find_nested_number(value, depth + 1)
                if result is not None:
                    return result

    elif isinstance(data, list):
        for value in data[:20]:
            result = find_nested_number(value, depth + 1)
            if result is not None:
                return result

    return None


def get_number(gift):
    value = first_value(
        gift,
        ("external_collection_number", "number", "gift_number", "serial_number", "serial", "gift_num", "num"),
    )
    if value is None:
        data = to_dict(gift)
        if data:
            value = find_nested_number(data)
    if value is None:
        return None
    result = str(value).strip().lstrip("#")
    return result or None


def get_model(gift):
    return readable_value(first_value(gift, ("model", "model_name", "gift_model")))


def get_backdrop(gift):
    return readable_value(first_value(
        gift,
        ("backdrop", "background", "backdrop_name", "background_name"),
    ))


def get_collection(gift, alert):
    value = first_value(gift, ("collection_name", "gift_name", "collection"))
    if value is None:
        value = alert.get("collection_name")
    return readable_value(value) or "Any"


def get_image_url(gift):
    names = (
        "photo_url", "image_url", "image", "photo", "thumbnail_url",
        "preview_url", "picture", "thumbnail",
    )
    for name in names:
        value = field(gift, name)
        if not value:
            continue
        if isinstance(value, str):
            candidate = value
        else:
            candidate = first_value(value, ("url", "src", "href", "image_url"))
        if not candidate:
            continue
        candidate = str(candidate).strip()
        parsed = urlparse(candidate)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return candidate
    return ""


def safe_float(value, default=0.0):
    try:
        result = float(value)
        if result != result:
            return default
        return result
    except (ValueError, TypeError):
        return default


def format_gram(value):
    try:
        return f"{float(value):.2f}"
    except (ValueError, TypeError):
        return "—"


def get_lot_price(item):
    return safe_float(first_value(item, ("price", "price_gram", "amount")), 0)


def debug_gift_structure(gift, index):
    """Выводит имена полей без пользовательских данных и секретов."""
    data = to_dict(gift)
    if not data:
        print(f"Gift #{index}: структура объекта недоступна.")
        return
    print(f"Gift #{index} top-level fields:", sorted(str(key) for key in data.keys()))
    for key, value in data.items():
        if isinstance(value, dict):
            print(
                f"Gift #{index} nested fields [{key}]:",
                sorted(str(item) for item in value.keys()),
            )


# ============================================================
# BEAUTIFUL NUMBER ANALYSIS
# ============================================================

def get_number_analysis(number):
    if number is None:
        return {"type": None, "score": 0, "reason": "Номер не определён"}

    s = str(number).strip().lstrip("#")
    if not s.isdigit():
        return {"type": None, "score": 0, "reason": "Некорректный номер"}

    n = int(s)
    if n <= 0:
        return {"type": None, "score": 0, "reason": "Некорректный номер"}

    score = 0
    patterns = []

    if n <= 10:
        score = max(score, 100)
        patterns.append("Очень низкий номер")
    elif n <= 50:
        score = max(score, 90)
        patterns.append("Редкий низкий номер")
    elif n <= 100:
        score = max(score, 80)
        patterns.append("Низкий номер")
    elif n <= 500:
        score = max(score, 55)
        patterns.append("Номер до 500")
    elif n <= 1000:
        score = max(score, 35)
        patterns.append("Номер до 1000")

    digits = [int(x) for x in s]
    length = len(s)

    if length >= 3 and len(set(s)) == 1:
        score = max(score, 100)
        patterns.append("Одинаковые цифры")
    if length >= 3 and s == s[::-1]:
        score = max(score, 88)
        patterns.append("Зеркальный номер")
    if length >= 3:
        ascending = all(digits[i + 1] - digits[i] == 1 for i in range(length - 1))
        descending = all(digits[i] - digits[i + 1] == 1 for i in range(length - 1))
        if ascending or descending:
            score = max(score, 92)
            patterns.append("Последовательность")
    if length >= 4 and length % 2 == 0:
        half = length // 2
        if s[:half] == s[half:]:
            score = max(score, 82)
            patterns.append("Повторяющийся блок")
    if length == 4:
        if s[0] == s[1] and s[2] == s[3]:
            score = max(score, 78)
            patterns.append("Две одинаковые пары")
        if s[0] == s[2] and s[1] == s[3]:
            score = max(score, 82)
            patterns.append("Чередующиеся пары")

    if n % 10000 == 0:
        score = max(score, 90)
        patterns.append("Круглый номер")
    elif n % 1000 == 0:
        score = max(score, 85)
        patterns.append("Круглый номер")
    elif n % 100 == 0:
        score = max(score, 70)
        patterns.append("Круглый номер")
    elif n % 10 == 0:
        score = max(score, 30)
        patterns.append("Окончание на ноль")

    if score == 0 and any(s[i] == s[i + 1] for i in range(length - 1)):
        score = 15
        patterns.append("Есть повтор цифр")

    if score < 45:
        return {
            "type": None,
            "score": score,
            "reason": ", ".join(patterns) or "Обычный номер",
        }

    priority = [
        "Очень низкий номер", "Одинаковые цифры", "Последовательность",
        "Зеркальный номер", "Повторяющийся блок", "Чередующиеся пары",
        "Две одинаковые пары", "Круглый номер", "Редкий низкий номер",
        "Низкий номер",
    ]
    selected = next((item for item in priority if item in patterns),
                    patterns[0] if patterns else "Особенный номер")
    return {"type": selected, "score": score, "reason": ", ".join(patterns)}


# ============================================================
# PORTAL AUTH
# ============================================================

async def get_portal_token():
    if TG_API_ID and TG_API_HASH and TG_SESSION_STRING:
        try:
            print("Обновляем Portal authData...")
            result = update_auth(
                api_id=int(TG_API_ID),
                api_hash=TG_API_HASH,
                session_string=TG_SESSION_STRING,
                session_name="portal_session",
            )
            if inspect.isawaitable(result):
                result = await result
            if not isinstance(result, str) or not result.strip():
                raise RuntimeError("update_auth вернул пустой токен")

            new_token = result.strip()
            old_response = (
                supabase.table("portal_tokens")
                .select("token")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            old_token = old_response.data[0].get("token") if old_response.data else None
            if new_token != old_token:
                supabase.table("portal_tokens").insert({"token": new_token}).execute()
            print("Portal authData обновлён.")
            return new_token
        except Exception as error:
            print("Ошибка обновления Portal authData:", repr(error))

    response = (
        supabase.table("portal_tokens")
        .select("token")
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )
    if not response.data or not response.data[0].get("token"):
        raise RuntimeError("В portal_tokens нет рабочего токена")
    print("Используем сохранённый Portal token.")
    return response.data[0]["token"]


# ============================================================
# COLLECTIONS
# ============================================================

def get_internal_mapping():
    try:
        module = importlib.import_module("aportalsmp.utils.collections_ids")
    except Exception as error:
        print("Ошибка импорта collections_ids:", repr(error))
        return None

    preferred = getattr(module, "collections_ids", None)
    if isinstance(preferred, dict):
        return preferred

    dictionaries = [value for value in vars(module).values() if isinstance(value, dict)]
    return max(dictionaries, key=len) if dictionaries else None


def extract_collection_mapping(data):
    result = {}

    def walk(node):
        if isinstance(node, dict):
            name = (node.get("name") or node.get("title") or
                    node.get("collection_name") or node.get("gift_name"))
            collection_id = node.get("id") or node.get("collection_id") or node.get("gift_id")
            if name is not None and collection_id is not None:
                result[str(name).strip()] = collection_id
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                converted = to_dict(item)
                if converted is not None:
                    walk(converted)

    walk(to_dict(data) or data)
    return result


async def refresh_collections(auth_data):
    print("\n========== PORTAL COLLECTIONS ==========")
    collections_func = getattr(portals, "collections", None)
    if callable(collections_func):
        try:
            data = collections_func(limit=100, authData=auth_data)
            if inspect.isawaitable(data):
                data = await data
            discovered = extract_collection_mapping(data)
        except Exception as error:
            print("Ошибка получения коллекций:", repr(error))
            discovered = {}
    else:
        discovered = {}

    mapping = get_internal_mapping()
    if not isinstance(mapping, dict):
        print("Словарь коллекций не найден.")
        return None
    mapping.update(discovered)
    print("Коллекций доступно:", len(mapping))
    print("========== END COLLECTIONS ==========\n")
    return mapping


# ============================================================
# PORTAL SEARCH
# ============================================================

async def run_portal_search(kwargs):
    result = portals.search(**kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result or []


async def portal_search(alert, auth_data):
    collection = alert.get("collection_name") or ""
    background = alert.get("target_background") or ""
    min_price = safe_float(alert.get("min_price_ton"), 0)
    max_price = safe_float(alert.get("max_price_ton"), 999999)

    mapping = get_internal_mapping()
    gift_name = ""
    if collection not in ("", "__ALL__", "Любой"):
        resolved = resolve_name(collection, mapping)
        if not resolved:
            raise RuntimeError(f"Коллекция {collection!r} не найдена")
        gift_name = resolved

    kwargs = {
        "gift_name": gift_name,
        "min_price": min_price,
        "max_price": max_price,
        "limit": 20,
        "authData": auth_data,
    }
    if background:
        kwargs["backdrop"] = [background]
    print("Поиск:", gift_name or "Все коллекции")
    print("Цена:", min_price, "-", max_price)
    return await run_portal_search(kwargs)


# ============================================================
# MONOCHROME ANALYSIS — MULTI-STAGE IMAGE ANALYSIS
# ============================================================


def _rgb_to_lab(rgb):
    """Преобразует sRGB в CIE Lab (D65), чтобы сравнивать цвета perceptually."""
    r, g, b = [max(0.0, min(1.0, float(v) / 255.0)) for v in rgb]

    def linearize(value):
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = linearize(r), linearize(g), linearize(b)
    x = (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047
    y = (r * 0.2126729 + g * 0.7151522 + b * 0.0721750) / 1.00000
    z = (r * 0.0193339 + g * 0.1191920 + b * 0.9503041) / 1.08883

    def pivot(value):
        return value ** (1 / 3) if value > 0.008856451679 else (7.787037037 * value) + (16 / 116)

    fx, fy, fz = pivot(x), pivot(y), pivot(z)
    return (
        116 * fy - 16,
        500 * (fx - fy),
        200 * (fy - fz),
    )


def _delta_e(color_a, color_b):
    lab_a = _rgb_to_lab(color_a)
    lab_b = _rgb_to_lab(color_b)
    return (
        (lab_a[0] - lab_b[0]) ** 2
        + (lab_a[1] - lab_b[1]) ** 2
        + (lab_a[2] - lab_b[2]) ** 2
    ) ** 0.5


def _percentile(values, percentile):
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * max(0.0, min(100.0, percentile)) / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _region_pixels(image, box, alpha_image=None, alpha_min=180):
    x1, y1, x2, y2 = box
    pixels = image.load()
    alpha_pixels = alpha_image.load() if alpha_image is not None else None
    result = []
    for y in range(max(0, y1), min(image.height, y2)):
        for x in range(max(0, x1), min(image.width, x2)):
            if alpha_pixels is not None and alpha_pixels[x, y] < alpha_min:
                continue
            result.append(pixels[x, y])
    return result


def _median_rgb(samples):
    if not samples:
        return None
    channels = [[], [], []]
    for rgb in samples:
        for channel in range(3):
            channels[channel].append(int(rgb[channel]))
    return tuple(int(statistics.median(channel)) for channel in channels)


def _corner_backgrounds(image, alpha_image=None):
    width, height = image.size
    patch_w = max(5, int(width * 0.16))
    patch_h = max(5, int(height * 0.16))

    boxes = (
        (0, 0, patch_w, patch_h),
        (width - patch_w, 0, width, patch_h),
        (0, height - patch_h, patch_w, height),
        (width - patch_w, height - patch_h, width, height),
    )

    colors = []
    for box in boxes:
        samples = _region_pixels(image, box, alpha_image, alpha_min=200)
        colors.append(_median_rgb(samples))

    usable = [color for color in colors if color is not None]
    if not usable:
        all_pixels = list(image.getdata())
        fallback = _median_rgb(all_pixels)
        return [fallback] * 4

    fallback = _median_rgb(usable)
    return [color if color is not None else fallback for color in colors]


def _bilinear_background(corners, x, y, width, height):
    tl, tr, bl, br = corners
    tx = x / max(1, width - 1)
    ty = y / max(1, height - 1)
    result = []
    for channel in range(3):
        top = tl[channel] * (1 - tx) + tr[channel] * tx
        bottom = bl[channel] * (1 - tx) + br[channel] * tx
        result.append(int(round(top * (1 - ty) + bottom * ty)))
    return tuple(result)


def _edge_coordinates(width, height, thickness):
    coords = []
    for y in range(height):
        for x in range(width):
            if (x < thickness or x >= width - thickness
                    or y < thickness or y >= height - thickness):
                coords.append((x, y))
    return coords


def _background_model(image):
    """Выбирает плоскую или bilinear-модель фона по ошибке на краях."""
    width, height = image.size
    thickness = max(3, int(min(width, height) * MONO_BORDER_RATIO))
    rgb_pixels = image.load()
    edge_coords = _edge_coordinates(width, height, thickness)
    edge_samples = [rgb_pixels[x, y] for x, y in edge_coords]

    flat_color = _median_rgb(edge_samples)
    corners = _corner_backgrounds(image)

    flat_errors = []
    gradient_errors = []
    step = max(1, len(edge_coords) // 1800)
    for x, y in edge_coords[::step]:
        actual = rgb_pixels[x, y]
        flat_errors.append(_delta_e(actual, flat_color))
        predicted = _bilinear_background(corners, x, y, width, height)
        gradient_errors.append(_delta_e(actual, predicted))

    flat_error = _percentile(flat_errors, 50)
    gradient_error = _percentile(gradient_errors, 50)

    if gradient_error + 1.5 < flat_error:
        return {
            "kind": "gradient",
            "corners": corners,
            "flat": flat_color,
            "residual": gradient_error,
        }

    return {
        "kind": "flat",
        "corners": corners,
        "flat": flat_color,
        "residual": flat_error,
    }


def _background_at(model, x, y, width, height):
    if model["kind"] == "gradient":
        return _bilinear_background(model["corners"], x, y, width, height)
    return model["flat"]


def _color_match_score(color_a, color_b):
    """
    Сравнивает именно цветовой тон, а не абсолютную яркость.

    У монохромного подарка объект может быть заметно светлее/темнее фона
    из-за бликов, теней и объёма. Поэтому полная Delta E (включая L*)
    не должна доминировать над оценкой. Для цветных областей главные
    признаки — круговая разница Hue и близость насыщенности.
    """
    delta = _delta_e(color_a, color_b)
    hsv_a = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in color_a))
    hsv_b = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in color_b))

    hue_gap = abs(hsv_a[0] - hsv_b[0])
    hue_gap = min(hue_gap, 1.0 - hue_gap)
    sat_a, sat_b = hsv_a[1], hsv_b[1]
    saturation_average = (sat_a + sat_b) / 2.0

    # Монохром — это не просто соседние оттенки одного Hue.
    # Сравниваем Hue, насыщенность и Lab-chroma, но игнорируем яркость L*:
    # блики и тени допустимы, заметно другая цветность — уже нет.
    if saturation_average < 0.10:
        hue_score = 100.0
    else:
        hue_score = max(0.0, 100.0 - hue_gap * 360.0)

    saturation_score = max(0.0, 100.0 - abs(sat_a - sat_b) * 150.0)

    # Сравниваем только цветность Lab (a*, b*), исключая яркость L*.
    lab_a = _rgb_to_lab(color_a)
    lab_b = _rgb_to_lab(color_b)
    chroma_delta = ((lab_a[1] - lab_b[1]) ** 2 + (lab_a[2] - lab_b[2]) ** 2) ** 0.5
    chroma_score = max(0.0, 100.0 - chroma_delta * 1.8)

    # Сильный вес цветности не позволяет принять просто гармонирующие цвета
    # за монохром. Яркость по-прежнему не участвует в штрафе.
    score = hue_score * 0.55 + saturation_score * 0.20 + chroma_score * 0.25
    return max(0.0, min(100.0, score)), delta


def _close_binary_mask(delta_values, width, height, threshold):
    raw = bytes(255 if value >= threshold else 0 for value in delta_values)
    mask = Image.frombytes("L", (width, height), raw)
    # Закрываем небольшие щели в контуре: dilation затем erosion.
    mask = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    return list(mask.getdata())


def _flood_background(mask, width, height):
    """Находит область фона, связанную с внешней рамкой изображения."""
    visited = bytearray(width * height)
    queue = deque()

    def add(index):
        if not visited[index] and mask[index] < 128:
            visited[index] = 1
            queue.append(index)

    for x in range(width):
        add(x)
        add((height - 1) * width + x)
    for y in range(height):
        add(y * width)
        add(y * width + width - 1)

    while queue:
        index = queue.popleft()
        x = index % width
        y = index // width
        if x > 0:
            add(index - 1)
        if x + 1 < width:
            add(index + 1)
        if y > 0:
            add(index - width)
        if y + 1 < height:
            add(index + width)

    return visited


def unknown_monochrome(reason, **metrics):
    result = {
        "is_monochrome": None,
        "score": 0,
        "confidence": "none",
        "reason": reason,
    }
    result.update(metrics)
    return result


def analyze_image_monochrome(image_bytes):
    """
    Определяет, совпадает ли цвет самого подарка с цветом его фона.

    Этапы:
      1. Нормализация ориентации, прозрачности и размера.
      2. Оценка фона по краям: плоский цвет или линейный градиент.
      3. Сегментация объекта по Delta E в CIE Lab и закрытие разрывов контура.
      4. Flood-fill фона от краёв, чтобы захватить и внутренности объекта.
      5. Сравнение распределения цветов объекта с локальным цветом фона.
      6. Оценка уверенности и отказ от угадывания при плохом изображении.

    Важно: если объект пиксельно неотличим от фона и не имеет видимого контура,
    никакой анализ одного изображения не сможет достоверно восстановить его цвет.
    В таких случаях возвращается UNKNOWN, а не случайное Да/Нет.
    """
    if not PIL_AVAILABLE:
        return unknown_monochrome("Pillow не установлен")
    if not image_bytes:
        return unknown_monochrome("Пустое изображение")

    try:
        source = Image.open(BytesIO(image_bytes))
        source.load()
        source = ImageOps.exif_transpose(source)
        resampling = getattr(Image, "Resampling", Image)
        source.thumbnail(IMAGE_ANALYSIS_SIZE, resampling.LANCZOS)
        rgba = source.convert("RGBA")
        width, height = rgba.size

        if width < 48 or height < 48:
            return unknown_monochrome("Изображение слишком маленькое")

        alpha = rgba.getchannel("A")
        alpha_values = list(alpha.getdata())
        opaque_ratio = sum(1 for value in alpha_values if value >= 180) / max(1, len(alpha_values))

        # Находим цвет под прозрачными областями по непрозрачным углам.
        initial_rgb = rgba.convert("RGB")
        corners = _corner_backgrounds(initial_rgb, alpha)
        transparent_base = _median_rgb([c for c in corners if c]) or (32, 32, 32)
        base = Image.new("RGBA", rgba.size, (*transparent_base, 255))
        base.alpha_composite(rgba)
        image = base.convert("RGB")

        if opaque_ratio < 0.15:
            return unknown_monochrome(
                "Слишком много прозрачных пикселей",
                opaque_ratio=round(opaque_ratio, 3),
            )

        model = _background_model(image)
        rgb_pixels = image.load()
        total = width * height
        delta_values = [0.0] * total
        local_backgrounds = [None] * total

        for y in range(height):
            row_offset = y * width
            for x in range(width):
                index = row_offset + x
                bg = _background_at(model, x, y, width, height)
                local_backgrounds[index] = bg
                delta_values[index] = _delta_e(rgb_pixels[x, y], bg)

        closed_mask = _close_binary_mask(
            delta_values,
            width,
            height,
            MONO_MASK_DELTA_E,
        )
        background_reachable = _flood_background(
            closed_mask,
            width,
            height,
        )

        margin_x = int(width * MONO_CENTER_MARGIN)
        margin_y = int(height * MONO_CENTER_MARGIN)
        x_min, x_max = margin_x, width - margin_x
        y_min, y_max = margin_y, height - margin_y

        enclosed_indices = []
        contour_indices = []
        for y in range(y_min, y_max):
            for x in range(x_min, x_max):
                index = y * width + x
                if not background_reachable[index]:
                    enclosed_indices.append(index)
                if delta_values[index] >= 7.0:
                    contour_indices.append(index)

        roi_area = max(1, (x_max - x_min) * (y_max - y_min))
        enclosed_ratio = len(enclosed_indices) / roi_area
        contour_ratio = len(contour_indices) / roi_area

        # Предпочитаем заполненную область, найденную внутри замкнутого контура.
        # Если контур не замкнулся, используем реальные пиксели контрастной части.
        if (MONO_MIN_OBJECT_RATIO <= enclosed_ratio <= MONO_MAX_OBJECT_RATIO
                and len(enclosed_indices) >= 100):
            object_indices = enclosed_indices
            segmentation = "контур + заполнение"
        elif (MONO_MIN_OBJECT_RATIO <= contour_ratio <= MONO_MAX_OBJECT_RATIO
              and len(contour_indices) >= 100):
            object_indices = contour_indices
            segmentation = "контрастные пиксели"
        else:
            return unknown_monochrome(
                "Не удалось надёжно отделить подарок от фона",
                background_model=model["kind"],
                background_residual=round(model["residual"], 2),
                object_ratio=round(enclosed_ratio, 3),
                contour_ratio=round(contour_ratio, 3),
            )

        object_colors = []
        background_colors = []
        pixel_scores = []
        pixel_deltas = []
        hue_gaps = []
        chroma_gaps = []
        saturation_gaps = []
        object_saturations = []
        background_saturations = []
        object_chromas = []
        background_chromas = []
        off_color_pixels = 0
        strong_off_color_pixels = 0
        for index in object_indices:
            x = index % width
            y = index // width
            color = rgb_pixels[x, y]
            bg_color = local_backgrounds[index]
            score, delta = _color_match_score(color, bg_color)
            object_colors.append(color)
            background_colors.append(bg_color)
            pixel_scores.append(score)
            pixel_deltas.append(delta)

            # Отдельно проверяем цветовую согласованность каждого участка.
            # Разница яркости (свет/тень/блик) допустима, но другой Hue —
            # признак цветной детали, а не монохромного оформления.
            hsv_obj = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in color))
            hsv_bg = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in bg_color))
            hue_gap = abs(hsv_obj[0] - hsv_bg[0])
            hue_gap = min(hue_gap, 1.0 - hue_gap)
            sat_obj = hsv_obj[1]
            sat_bg = hsv_bg[1]
            object_saturations.append(sat_obj)
            background_saturations.append(sat_bg)

            lab_obj = _rgb_to_lab(color)
            lab_bg = _rgb_to_lab(bg_color)
            object_chroma = (lab_obj[1] ** 2 + lab_obj[2] ** 2) ** 0.5
            background_chroma = (lab_bg[1] ** 2 + lab_bg[2] ** 2) ** 0.5
            object_chromas.append(object_chroma)
            background_chromas.append(background_chroma)
            chroma_gap = (
                (lab_obj[1] - lab_bg[1]) ** 2
                + (lab_obj[2] - lab_bg[2]) ** 2
            ) ** 0.5
            saturation_gap = abs(sat_obj - sat_bg)
            hue_gaps.append(hue_gap)
            chroma_gaps.append(chroma_gap)
            saturation_gaps.append(saturation_gap)

            # Не штрафуем почти серые блики/тени: Hue у них нестабилен.
            # Но если оба участка цветные, учитываем не только Hue,
            # но и отличие насыщенности/цветности. Это отделяет монохром
            # от двух разных, просто гармонирующих между собой цветов.
            both_colored = min(sat_obj, sat_bg) >= 0.22
            hue_mismatch = both_colored and hue_gap > 0.075
            saturation_mismatch = both_colored and saturation_gap > 0.24
            chroma_mismatch = both_colored and chroma_gap > 24.0

            if hue_mismatch or saturation_mismatch or chroma_mismatch:
                off_color_pixels += 1
                if (hue_gap > 0.12 or saturation_gap > 0.40
                        or chroma_gap > 40.0):
                    strong_off_color_pixels += 1

        off_color_ratio = off_color_pixels / max(1, len(object_indices))
        strong_off_color_ratio = strong_off_color_pixels / max(1, len(object_indices))

        object_color = _median_rgb(object_colors)
        background_color = _median_rgb(background_colors)
        if object_color is None or background_color is None:
            return unknown_monochrome("Не удалось получить цвета объекта и фона")

        dominant_score, dominant_delta = _color_match_score(
            object_color,
            background_color,
        )

        # Итоговая оценка — взвешенная доля ПЛОЩАДИ объекта, совпадающей
        # с локальным цветом фона в перцептивном Lab-пространстве.
        # ΔE учитывает и цветность, и заметное отличие яркости; Hue защищает
        # от ложного совпадения разных цветов с похожей яркостью.
        # Нейтральные детали (металл, блики, палочка) получают малый вес,
        # а не превращают весь подарок в «не монохром».
        area_score = score_area_similarity(
            pixel_deltas,
            hue_gaps,
            object_chromas,
            background_chromas,
        )
        similar_fraction = area_score["score"]
        base_score = similar_fraction * 100.0
        color_penalty = 0.0
        final_score = int(round(max(0, min(100, base_score))))

        object_ratio = len(object_indices) / roi_area
        border_quality = model["residual"]

        if (segmentation != "контур + заполнение"):
            # При незамкнутом контуре у нас есть только заметные краевые
            # пиксели, но нет надёжной площади всего подарка.
            confidence = "low"
        elif (border_quality <= 5.0 and 0.06 <= object_ratio <= 0.72
              and len(object_indices) >= 500 and opaque_ratio >= 0.90):
            confidence = "high"
        elif (border_quality <= 11.0 and 0.035 <= object_ratio <= 0.82
              and len(object_indices) >= 250):
            confidence = "medium"
        else:
            confidence = "low"

        is_monochrome = area_score["is_monochrome"]
        if confidence == "low":
            is_monochrome = None
            verdict_text = "Недостаточная уверенность в выделении всей площади подарка"
        elif is_monochrome is True:
            verdict_text = (
                "Большая часть площади подарка близка к цвету фона; "
                "малые нейтральные и контрастные детали допустимы"
            )
        elif is_monochrome is False:
            verdict_text = "Большая часть площади подарка отличается от цвета фона"
        else:
            verdict_text = "Пограничное сходство: доля совпадения недостаточна для уверенного вывода"

        return {
            "is_monochrome": is_monochrome,
            "score": final_score,
            "confidence": confidence,
            "reason": verdict_text,
            "background_model": model["kind"],
            "background_residual": round(border_quality, 2),
            "object_ratio": round(object_ratio, 3),
            "segmentation": segmentation,
            "dominant_delta_e": round(dominant_delta, 2),
            "similar_pixel_ratio": round(area_score["matched_ratio"], 3),
            "background_match_ratio": round(similar_fraction, 3),
            "matched_color_ratio": round(area_score["matched_ratio"], 3),
            "neutral_accent_ratio": round(area_score["neutral_accent_ratio"], 3),
            "mismatched_area_ratio": round(area_score["mismatched_ratio"], 3),
            "mono_rule_version": MONO_RULE_VERSION,
            "off_color_ratio": round(off_color_ratio, 3),
            "strong_off_color_ratio": round(strong_off_color_ratio, 3),
            "base_score": round(base_score, 1),
            "color_penalty": round(color_penalty, 1),
            "object_median_rgb": object_color,
            "background_median_rgb": background_color,
            "median_delta_e": round(_percentile(pixel_deltas, 50), 2),
            "p75_delta_e": round(_percentile(pixel_deltas, 75), 2),
            "median_hue_gap": round(_percentile(hue_gaps, 50), 4),
            "p85_hue_gap": round(_percentile(hue_gaps, 85), 4),
            "median_object_chroma": round(_percentile(object_chromas, 50), 2),
            "median_background_chroma": round(_percentile(background_chromas, 50), 2),
            "median_chroma_gap": round(_percentile(chroma_gaps, 50), 2),
            "p85_chroma_gap": round(_percentile(chroma_gaps, 85), 2),
            "median_saturation_gap": round(_percentile(saturation_gaps, 50), 3),
            "p85_saturation_gap": round(_percentile(saturation_gaps, 85), 3),
        }

    except Exception as error:
        print("Ошибка анализа изображения:", repr(error))
        return unknown_monochrome("Ошибка декодирования или анализа изображения")


async def download_image(photo_url):
    """Повторяет загрузку при сетевых ошибках и неполных ответах."""
    timeout = aiohttp.ClientTimeout(total=IMAGE_TIMEOUT, connect=10, sock_read=15)
    last_error = None

    for attempt in range(1, IMAGE_DOWNLOAD_ATTEMPTS + 1):
        try:
            async with aiohttp.ClientSession(
                timeout=timeout,
                headers={
                    "User-Agent": "Mozilla/5.0 LOOTIX/1.0",
                    "Accept": "image/avif,image/webp,image/png,image/*,*/*",
                },
            ) as session:
                async with session.get(photo_url) as response:
                    if response.status != 200:
                        raise RuntimeError(f"HTTP {response.status}")
                    content_length = response.headers.get("Content-Length")
                    if content_length:
                        expected = safe_float(content_length, 0)
                        if expected > MAX_IMAGE_BYTES:
                            raise RuntimeError("Изображение превышает лимит размера")
                    image_bytes = await response.content.read(MAX_IMAGE_BYTES + 1)
                    if len(image_bytes) > MAX_IMAGE_BYTES:
                        raise RuntimeError("Изображение превышает лимит размера")
                    if len(image_bytes) < 100:
                        raise RuntimeError("Слишком мало данных изображения")
                    return image_bytes
        except Exception as error:
            last_error = error
            print(
                f"Загрузка изображения: попытка {attempt}/{IMAGE_DOWNLOAD_ATTEMPTS}:",
                repr(error),
            )
            if attempt < IMAGE_DOWNLOAD_ATTEMPTS:
                await asyncio.sleep(attempt * 0.8)

    raise RuntimeError(f"Не удалось загрузить изображение: {last_error!r}")


async def get_monochrome_analysis(photo_url, cache):
    if not photo_url:
        return unknown_monochrome("Нет ссылки на изображение")
    if photo_url in cache:
        return cache[photo_url]
    if not PIL_AVAILABLE:
        result = unknown_monochrome("Pillow не установлен")
        cache[photo_url] = result
        return result

    try:
        image_bytes = await download_image(photo_url)
        result = analyze_image_monochrome(image_bytes)
    except Exception as error:
        print("Не удалось скачать изображение:", repr(error))
        result = unknown_monochrome(
            "Изображение недоступно после повторных попыток"
        )
    cache[photo_url] = result
    return result


# ============================================================
# MARKET ANALYSIS
# ============================================================

def get_floor_from_lots(lots):
    prices = [get_lot_price(item) for item in lots if get_lot_price(item) > 0]
    if not prices:
        return None
    prices.sort()
    return statistics.median(prices[:min(10, len(prices))])


async def search_collection_lots(collection_name, model, backdrop, auth_data):
    kwargs = {
        "gift_name": collection_name,
        "min_price": 0,
        "max_price": 999999,
        "limit": 50,
        "authData": auth_data,
    }
    if model:
        kwargs["model"] = [model]
    if backdrop:
        kwargs["backdrop"] = [backdrop]

    try:
        lots = await run_portal_search(kwargs)
    except Exception as error:
        print("Ошибка поиска коллекции", collection_name, repr(error))
        return []

    valid = []
    for item in lots:
        price = get_lot_price(item)
        if price <= 0:
            continue
        item_model = get_model(item)
        item_backdrop = get_backdrop(item)
        if model and (not item_model or normalize(item_model) != normalize(model)):
            continue
        if backdrop and (not item_backdrop or normalize(item_backdrop) != normalize(backdrop)):
            continue
        valid.append(item)
    return valid


async def search_comparables(collection, model, backdrop, auth_data, cache):
    mapping = get_internal_mapping()
    resolved = resolve_name(collection, mapping)
    if not resolved:
        return {"same_prices": [], "cross_prices": [], "source": "none", "collections": []}
    if not model or not backdrop:
        return {
            "same_prices": [], "cross_prices": [],
            "source": "insufficient_metadata", "collections": [],
        }

    cache_key = ("target", normalize(resolved), normalize(model), normalize(backdrop))
    if cache_key not in cache:
        cache[cache_key] = await search_collection_lots(
            resolved, model, backdrop, auth_data
        )
    target_lots = cache[cache_key]
    same_prices = [get_lot_price(item) for item in target_lots if get_lot_price(item) > 0]
    same_floor = get_floor_from_lots(target_lots)
    cross_prices = []
    used_collections = [resolved] if same_prices else []

    if len(same_prices) < MIN_COMPARABLES:
        other_collections = [
            name for name in mapping.keys()
            if normalize(name) != normalize(resolved)
        ]
        checked = 0
        for other_name in other_collections:
            if checked >= MAX_CROSS_COLLECTIONS:
                break
            checked += 1
            other_key = (
                "cross", normalize(other_name), normalize(model), normalize(backdrop)
            )
            if other_key not in cache:
                cache[other_key] = await search_collection_lots(
                    other_name, model, backdrop, auth_data
                )
            other_lots = cache[other_key]
            if len(other_lots) < MIN_COMPARABLES:
                continue
            other_floor = get_floor_from_lots(other_lots)
            if not other_floor or other_floor <= 0:
                continue
            if same_floor and same_floor > 0:
                for item in other_lots:
                    price = get_lot_price(item)
                    if price > 0:
                        cross_prices.append((price / other_floor) * same_floor)
            used_collections.append(other_name)

    if same_prices and cross_prices:
        source = "same_and_cross_collection"
    elif same_prices:
        source = "same_collection"
    elif cross_prices:
        source = "cross_collection_only"
    else:
        source = "no_comparables"

    return {
        "same_prices": same_prices,
        "cross_prices": cross_prices,
        "source": source,
        "collections": used_collections,
    }


async def analyze_offer(gift, alert, auth_data, cache):
    purchase_price = get_lot_price(gift)
    collection = get_collection(gift, alert)
    model = get_model(gift)
    backdrop = get_backdrop(gift)

    if purchase_price <= 0:
        return {
            "reliable": False, "sample": 0, "resale": None,
            "gross": None, "net": None, "roi": None,
            "cross_sample": 0, "cross_reference": None,
            "source": "invalid_price", "collections": [],
        }

    cache_key = (
        "analysis", normalize(collection), normalize(model or ""), normalize(backdrop or "")
    )
    if cache_key not in cache:
        cache[cache_key] = await search_comparables(
            collection, model, backdrop, auth_data, cache
        )

    result = cache[cache_key]
    same_prices = result["same_prices"]
    cross_prices = result["cross_prices"]
    reliable = len(same_prices) >= MIN_COMPARABLES

    resale_price = gross_profit = net_profit = roi = None
    if reliable:
        resale_price = statistics.median(same_prices)
        gross_profit = resale_price - purchase_price
        net_sale = resale_price * (1 - SELL_FEE_RATE)
        net_profit = net_sale - purchase_price
        roi = net_profit / purchase_price * 100

    cross_reference = statistics.median(cross_prices) if cross_prices else None
    return {
        "reliable": reliable,
        "sample": len(same_prices),
        "resale": resale_price,
        "gross": gross_profit,
        "net": net_profit,
        "roi": roi,
        "cross_sample": len(cross_prices),
        "cross_reference": cross_reference,
        "source": result["source"],
        "collections": result["collections"],
    }


# ============================================================
# MARKET MESSAGE
# ============================================================

def analysis_text(analysis):
    if not analysis:
        return "📊 <b>Анализ рынка</b>\nАнализ не выполнен."

    cross_sample = analysis.get("cross_sample", 0)
    cross_reference = analysis.get("cross_reference")
    cross_text = ""
    if cross_reference is not None:
        cross_text = (
            "\nДополнительный ориентир по другим коллекциям: "
            f"<b>{format_gram(cross_reference)} GRAM</b>"
            f"\nАналогов из других коллекций: {cross_sample}"
        )

    if not analysis.get("reliable"):
        count = analysis.get("sample", 0)
        return (
            "📊 <b>Анализ рынка</b>\n"
            "Недостаточно данных для надёжной оценки.\n"
            f"Аналогов в этой коллекции: {count}\n"
            f"Аналогов из других коллекций: {cross_sample}\n"
            "Цена перепродажи не определена."
            f"{cross_text}\n\n"
            "<i>Данные других коллекций не используются как прямая цена продажи.</i>"
        )

    resale = analysis["resale"]
    gross = analysis["gross"]
    net = analysis["net"]
    roi = analysis["roi"]
    sample = analysis["sample"]

    if net > 0:
        if roi is not None and roi >= 20:
            verdict = "🟢 Выгодное по текущим объявлениям"
        elif roi is not None and roi >= 5:
            verdict = "🟡 Умеренный запас прибыли"
        else:
            verdict = "⚪ Небольшой запас прибыли"
    else:
        verdict = "🔴 Не выгодно по текущей оценке"

    fee_note = (
        f"Комиссия продажи: {SELL_FEE_RATE * 100:.1f}%"
        if SELL_FEE_RATE > 0 else "Комиссия продажи не учтена"
    )
    roi_text = f"{roi:+.1f}%" if roi is not None else "—"
    source_names = analysis.get("collections") or []
    source_text = ", ".join(source_names[:4]) or "—"

    return (
        "📊 <b>Оценка по активным объявлениям</b>\n"
        f"Ориентир продажи: <b>{format_gram(resale)} GRAM</b>\n"
        f"Валовая прибыль: <b>{gross:+.2f} GRAM</b>\n"
        f"Расчётная прибыль: <b>{net:+.2f} GRAM</b>\n"
        f"Доходность: <b>{roi_text}</b>\n"
        f"Аналогов в коллекции: {sample}\n"
        f"Аналогов из других коллекций: {cross_sample}\n"
        f"Коллекции: {html.escape(source_text)}\n"
        f"{fee_note}{cross_text}\n\n"
        f"<b>{verdict}</b>\n"
        "<i>Это цены активных объявлений, а не подтверждённые сделки.</i>"
    )


# ============================================================
# TELEGRAM
# ============================================================

async def telegram_request(method, payload):
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/{method}"
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, json=payload) as response:
            body = await response.text()
            if response.status != 200:
                print(f"Telegram {method} error:", response.status, body)
                return False
            try:
                data = await response.json()
            except Exception:
                return False
            if not data.get("ok"):
                print("Telegram API error:", data)
                return False
            return True


async def send_telegram(chat_id, message, item_url=None, photo_url=None):
    keyboard = None
    if item_url:
        keyboard = {
            "inline_keyboard": [[
                {"text": "🛒 Открыть Portal", "url": item_url}
            ]]
        }

    if photo_url:
        # Фото и весь текст отправляются одним сообщением через caption.
        # Telegram допускает до 1024 символов в подписи к фотографии.
        photo_payload = {
            "chat_id": chat_id,
            "photo": photo_url,
            "caption": message,
            "parse_mode": "HTML",
        }
        if keyboard:
            photo_payload["reply_markup"] = keyboard
        return await telegram_request("sendPhoto", photo_payload)

    payload = {"chat_id": chat_id, "text": message, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = keyboard
    return await telegram_request("sendMessage", payload)


# ============================================================
# FINDINGS
# ============================================================

async def finding_exists(user_id, item_id):
    response = (
        supabase.table("findings")
        .select("id")
        .eq("user_id", str(user_id))
        .eq("item_id", str(item_id))
        .limit(1)
        .execute()
    )
    return bool(response.data)


async def save_finding(
    user_id,
    alert,
    gift,
    number_analysis,
    monochrome_analysis,
    auth_data,
    analysis_cache,
):
    item_id = str(field(gift, "id", "") or "")
    if not item_id:
        print("Пропущен лот без ID.")
        return False
    if await finding_exists(user_id, item_id):
        print("Дубликат:", item_id)
        return False

    price = get_lot_price(gift)
    name = readable_value(first_value(gift, ("name", "title"))) or item_id
    collection_name = get_collection(gift, alert)
    number = get_number(gift)
    model = get_model(gift)
    backdrop = get_backdrop(gift)
    photo = get_image_url(gift)
    item_url = f"https://t.me/portals?startapp=gift_{item_id}"

    beauty_type = number_analysis.get("type") if number_analysis else None
    mono_value = monochrome_analysis.get("is_monochrome") if monochrome_analysis else None
    is_monochrome = mono_value is True

    print("Gift:", name)
    print("Number:", number or "—")
    print("Number score:", (number_analysis or {}).get("score", 0))
    print("Model:", model or "—")
    print("Backdrop:", backdrop or "—")
    print(
        "Monochrome:",
        "YES" if mono_value is True else "NO" if mono_value is False else "UNKNOWN",
    )
    print("Monochrome score:", (monochrome_analysis or {}).get("score", 0))
    print("Monochrome confidence:", (monochrome_analysis or {}).get("confidence", "none"))
    print("Monochrome reason:", (monochrome_analysis or {}).get("reason", ""))

    try:
        analysis = await analyze_offer(gift, alert, auth_data, analysis_cache)
    except Exception as error:
        print("Market analysis error:", repr(error))
        analysis = {
            "reliable": False, "sample": 0, "cross_sample": 0,
            "resale": None, "gross": None, "net": None, "roi": None,
            "source": "error", "collections": [],
        }

    # Сохраняем только существующие колонки Supabase.
    # UNKNOWN остаётся в тексте уведомления; boolean-колонка получает False.
    payload = {
        "user_id": str(user_id),
        "collection_name": collection_name,
        "item_id": item_id,
        "price_ton": price,
        "background": backdrop,
        "is_monochrome": is_monochrome,
        "beauty_type": beauty_type,
        "item_address": item_url,
        "image_url": photo,
        "item_url": item_url,
    }
    response = supabase.table("findings").insert(payload).execute()
    if not response.data:
        print("Supabase не подтвердил сохранение:", item_id)
        return False

    number_text = f"#{html.escape(str(number))}" if number is not None else "Не указан"
    number_score = number_analysis.get("score", 0) if number_analysis else 0
    number_reason = number_analysis.get("reason", "") if number_analysis else ""
    mono_score = monochrome_analysis.get("score", 0) if monochrome_analysis else 0
    mono_confidence = monochrome_analysis.get("confidence", "none") if monochrome_analysis else "none"
    confidence_names = {
        "high": "Высокая", "medium": "Средняя",
        "low": "Низкая", "none": "Нет данных",
    }
    confidence_text = confidence_names.get(mono_confidence, "Неизвестна")

    if mono_value is True:
        mono_status = "Да"
    elif mono_value is False:
        mono_status = "Нет"
    else:
        mono_status = "Не удалось определить"

    extra_mono = ""
    if monochrome_analysis:
        extra_mono = (
            f"\nМетод сегментации: {html.escape(str(monochrome_analysis.get('segmentation', '—')))}"
            f"\nМодель фона: {html.escape(str(monochrome_analysis.get('background_model', '—')))}"
            f"\nΔE основного цвета: {html.escape(str(monochrome_analysis.get('dominant_delta_e', '—')))}"
        )

    # Короткая подпись гарантированно помещается в лимит Telegram для фото.
    message = (
        "🎁 <b>LOOTIX | Найден NFT-подарок</b>\n\n"
        f"<b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Номер: <b>{number_text}</b>\n"
        f"Модель: {html.escape(str(model or '—'))}\n"
        f"Фон: {html.escape(str(backdrop or '—'))}\n"
        f"Цена покупки: <b>{price:.2f} GRAM</b>\n"
        f"Монохром: <b>{mono_status}</b> ({mono_score}/100)\n"
        f"Совпадение основной площади с фоном: <b>{round((monochrome_analysis or {}).get('background_match_ratio', 0) * 100)}%</b>\n"
        f"Номер — оценка: <b>{number_score}/100</b>\n"
        f"Особенность: {html.escape(str(number_reason or 'Обычный номер'))}"
    )
    if beauty_type:
        message += f"\n✨ Особенный номер: <b>{html.escape(str(beauty_type))}</b>"

    sent = await send_telegram(
        user_id, message, item_url=item_url, photo_url=photo or None
    )
    print("Telegram notification:", "sent" if sent else "failed", item_id)
    print("Новая находка сохранена:", item_id)
    return True


# ============================================================
# MAIN
# ============================================================

async def main():
    print("\n======================================")
    print("LOOTIX NFT PORTAL MONITOR")
    print("======================================")

    try:
        version = importlib.metadata.version("faportalsmp")
    except Exception:
        version = "unknown"
    print("faportalsmp version:", version)
    print("Portal module:", getattr(portals, "__file__", "unknown"))
    print("Sell fee:", f"{SELL_FEE_RATE * 100:.1f}%")
    print("Pillow available:", PIL_AVAILABLE)
    print("Truncated image support:", PIL_AVAILABLE)

    try:
        print("Search signature:", inspect.signature(portals.search))
    except Exception as error:
        print("Search signature unavailable:", repr(error))

    try:
        auth_data = await get_portal_token()
    except Exception as error:
        print("AUTH ERROR:", repr(error))
        return

    mapping = await refresh_collections(auth_data)
    if not mapping:
        print("ВНИМАНИЕ: словарь коллекций недоступен.")

    try:
        response = (
            supabase.table("user_alerts")
            .select("*")
            .eq("is_active", True)
            .execute()
        )
        alerts = response.data or []
    except Exception as error:
        print("Supabase alerts error:", repr(error))
        return

    if not alerts:
        print("Нет активных запросов.")
        return

    print("Активных алертов:", len(alerts))
    analysis_cache = {}
    monochrome_cache = {}
    debugged_gifts = 0

    for alert in alerts:
        owner_id = str(alert["user_id"])
        alert_id = alert["id"]
        is_once = bool(alert.get("is_once"))
        is_beauty = bool(alert.get("is_beauty"))
        wants_monochrome = bool(alert.get("is_monochrome"))
        min_price = safe_float(alert.get("min_price_ton"), 0)
        max_price = safe_float(alert.get("max_price_ton"), 999999)

        print(
            f"\n--- ALERT {alert_id} user={owner_id} "
            f"collection={alert.get('collection_name')} once={is_once} ---"
        )

        try:
            lots = await portal_search(alert, auth_data)
            print("Получено лотов:", len(lots))
            found_count = 0
            checked_count = 0
            skipped_monochrome_unknown = 0
            skipped_monochrome_false = 0

            for gift in lots:
                if debugged_gifts < 2:
                    debug_gift_structure(gift, debugged_gifts + 1)
                    debugged_gifts += 1

                item_id = field(gift, "id")
                if not item_id:
                    continue

                price = get_lot_price(gift)
                if price < min_price or price > max_price:
                    continue
                checked_count += 1

                number = get_number(gift)
                number_analysis = get_number_analysis(number)
                if is_beauty and number_analysis["score"] < 45:
                    continue

                photo = get_image_url(gift)
                monochrome_analysis = await get_monochrome_analysis(
                    photo, monochrome_cache
                )
                mono_value = monochrome_analysis.get("is_monochrome")

                print(
                    "MONO DEBUG:",
                    "gift=", item_id,
                    "name=", readable_value(first_value(gift, ("name", "title"))) or "—",
                    "verdict=", "YES" if mono_value is True else "NO" if mono_value is False else "UNKNOWN",
                    "score=", monochrome_analysis.get("score", 0),
                    "confidence=", monochrome_analysis.get("confidence", "none"),
                    "reason=", monochrome_analysis.get("reason", ""),
                    "delta_e=", monochrome_analysis.get("dominant_delta_e", "—"),
                    "similar_pixels=", monochrome_analysis.get("similar_pixel_ratio", "—"),
                    "area_match=", monochrome_analysis.get("background_match_ratio", "—"),
                    "neutral_accents=", monochrome_analysis.get("neutral_accent_ratio", "—"),
                    "mono_rule=", monochrome_analysis.get("mono_rule_version", "—"),
                    "off_color=", monochrome_analysis.get("off_color_ratio", "—"),
                    "strong_off_color=", monochrome_analysis.get("strong_off_color_ratio", "—"),
                    "base_score=", monochrome_analysis.get("base_score", "—"),
                    "color_penalty=", monochrome_analysis.get("color_penalty", "—"),
                    "segmentation=", monochrome_analysis.get("segmentation", "—"),
                    "object_rgb=", monochrome_analysis.get("object_median_rgb", "—"),
                    "background_rgb=", monochrome_analysis.get("background_median_rgb", "—"),
                    "hue_p50/p85=", (
                        monochrome_analysis.get("median_hue_gap", "—"),
                        monochrome_analysis.get("p85_hue_gap", "—"),
                    ),
                    "chroma_p50/p85=", (
                        monochrome_analysis.get("median_chroma_gap", "—"),
                        monochrome_analysis.get("p85_chroma_gap", "—"),
                    ),
                    "sat_p50/p85=", (
                        monochrome_analysis.get("median_saturation_gap", "—"),
                        monochrome_analysis.get("p85_saturation_gap", "—"),
                    ),
                )

                if wants_monochrome:
                    if mono_value is None:
                        skipped_monochrome_unknown += 1
                        print("Пропуск: монохром не удалось определить.", item_id)
                        continue
                    if mono_value is not True:
                        skipped_monochrome_false += 1
                        continue

                saved = await save_finding(
                    owner_id,
                    alert,
                    gift,
                    number_analysis,
                    monochrome_analysis,
                    auth_data,
                    analysis_cache,
                )
                if saved:
                    found_count += 1
                await asyncio.sleep(0.3)

            print("Проверено лотов:", checked_count)
            print("Новых находок:", found_count)
            print("Пропущено: монохром не определён:", skipped_monochrome_unknown)
            print("Пропущено: не монохром:", skipped_monochrome_false)

            if is_once:
                # "Найти сейчас" — один проход по результатам Portal.
                # Не оставляем запрос висеть и повторяться каждые 5 минут,
                # если за этот проход подходящих подарков не нашлось.
                update_response = (
                    supabase.table("user_alerts")
                    .update({"is_active": False})
                    .eq("id", alert_id)
                    .execute()
                )
                if update_response.data:
                    if found_count > 0:
                        print("Одноразовый запрос завершён: найдены подарки.")
                    else:
                        print(
                            "Одноразовый запрос завершён: подходящих подарков "
                            "в текущей выдаче Portal не найдено."
                        )
                else:
                    print("Не удалось отключить одноразовый запрос.")

        except Exception as error:
            print(f"[{owner_id}] Portal/search error:", repr(error))
            if is_once:
                print("Одноразовый запрос оставлен активным из-за ошибки.")

        await asyncio.sleep(0.5)

    print("\n========== MONITOR FINISHED ==========")


if __name__ == "__main__":
    asyncio.run(main())
