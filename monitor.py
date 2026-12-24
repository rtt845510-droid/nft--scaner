import os
import re
import html
import asyncio
import inspect
import importlib
import importlib.metadata
import statistics
import colorsys
from io import BytesIO
from urllib.parse import urlparse

import aiohttp
import aportalsmp as portals
from aportalsmp import update_auth
from supabase import create_client

try:
    from PIL import Image, ImageFile, ImageOps
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    PIL_AVAILABLE = True
except ImportError:
    Image = None
    ImageFile = None
    ImageOps = None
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
    SELL_FEE_RATE = float(
        os.environ.get("PORTAL_SELL_FEE_RATE", "0")
    )
except (ValueError, TypeError):
    SELL_FEE_RATE = 0.0

SELL_FEE_RATE = max(0.0, min(SELL_FEE_RATE, 0.5))

MAX_CROSS_COLLECTIONS = 6
MIN_COMPARABLES = 3
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_DOWNLOAD_ATTEMPTS = 3
IMAGE_TIMEOUT = 25
IMAGE_ANALYSIS_SIZE = (240, 240)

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
    """
    Ищет номер только по понятным названиям полей.
    Не интерпретирует случайные числовые значения
    объекта как номер подарка.
    """
    if depth > 4:
        return None

    if isinstance(data, dict):
        preferred = (
            "number",
            "gift_number",
            "serial_number",
            "serial",
            "gift_num",
            "num",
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
        (
            "number",
            "gift_number",
            "serial_number",
            "serial",
            "gift_num",
            "num",
        ),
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
    value = first_value(
        gift,
        ("model", "model_name", "gift_model"),
    )
    return readable_value(value)


def get_backdrop(gift):
    value = first_value(
        gift,
        (
            "backdrop",
            "background",
            "backdrop_name",
            "background_name",
        ),
    )
    return readable_value(value)


def get_collection(gift, alert):
    value = first_value(
        gift,
        ("collection_name", "gift_name", "collection"),
    )

    if value is None:
        value = alert.get("collection_name")

    return readable_value(value) or "Any"


def get_image_url(gift):
    names = (
        "photo_url",
        "image_url",
        "image",
        "photo",
        "thumbnail_url",
        "preview_url",
        "picture",
        "thumbnail",
    )

    for name in names:
        value = field(gift, name)

        if not value:
            continue

        if isinstance(value, str):
            candidate = value
        else:
            candidate = first_value(
                value,
                ("url", "src", "href", "image_url"),
            )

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
    return safe_float(
        first_value(
            item,
            ("price", "price_gram", "amount"),
        ),
        0,
    )


def debug_gift_structure(gift, index):
    """
    Выводит названия полей первого объекта.
    Не выводит значения, токены или пользовательские данные.
    """
    data = to_dict(gift)

    if not data:
        print(
            f"Gift #{index}: структура объекта недоступна."
        )
        return

    print(
        f"Gift #{index} top-level fields:",
        sorted(str(key) for key in data.keys()),
    )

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
        return {
            "type": None,
            "score": 0,
            "reason": "Номер не определён",
        }

    s = str(number).strip().lstrip("#")

    if not s.isdigit():
        return {
            "type": None,
            "score": 0,
            "reason": "Некорректный номер",
        }

    n = int(s)

    if n <= 0:
        return {
            "type": None,
            "score": 0,
            "reason": "Некорректный номер",
        }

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
        ascending = all(
            digits[i + 1] - digits[i] == 1
            for i in range(length - 1)
        )

        descending = all(
            digits[i] - digits[i + 1] == 1
            for i in range(length - 1)
        )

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

    if (
        score == 0
        and any(
            s[i] == s[i + 1]
            for i in range(length - 1)
        )
    ):
        score = 15
        patterns.append("Есть повтор цифр")

    if score < 45:
        return {
            "type": None,
            "score": score,
            "reason": ", ".join(patterns) or "Обычный номер",
        }

    priority = [
        "Очень низкий номер",
        "Одинаковые цифры",
        "Последовательность",
        "Зеркальный номер",
        "Повторяющийся блок",
        "Чередующиеся пары",
        "Две одинаковые пары",
        "Круглый номер",
        "Редкий низкий номер",
        "Низкий номер",
    ]

    selected = next(
        (
            item for item in priority
            if item in patterns
        ),
        patterns[0] if patterns else "Особенный номер",
    )

    return {
        "type": selected,
        "score": score,
        "reason": ", ".join(patterns),
    }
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
                raise RuntimeError(
                    "update_auth вернул пустой токен"
                )

            new_token = result.strip()

            old_response = (
                supabase.table("portal_tokens")
                .select("token")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )

            old_token = (
                old_response.data[0].get("token")
                if old_response.data
                else None
            )

            if new_token != old_token:
                supabase.table("portal_tokens").insert(
                    {"token": new_token}
                ).execute()

            print("Portal authData обновлён.")
            return new_token

        except Exception as error:
            print(
                "Ошибка обновления Portal authData:",
                repr(error),
            )

    response = (
        supabase.table("portal_tokens")
        .select("token")
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )

    if not response.data or not response.data[0].get("token"):
        raise RuntimeError(
            "В portal_tokens нет рабочего токена"
        )

    print("Используем сохранённый Portal token.")
    return response.data[0]["token"]


# ============================================================
# COLLECTIONS
# ============================================================

def get_internal_mapping():
    try:
        module = importlib.import_module(
            "aportalsmp.utils.collections_ids"
        )
    except Exception as error:
        print(
            "Ошибка импорта collections_ids:",
            repr(error),
        )
        return None

    preferred = getattr(
        module,
        "collections_ids",
        None,
    )

    if isinstance(preferred, dict):
        return preferred

    dictionaries = [
        value
        for value in vars(module).values()
        if isinstance(value, dict)
    ]

    return max(
        dictionaries,
        key=len,
    ) if dictionaries else None


def extract_collection_mapping(data):
    result = {}

    def walk(node):
        if isinstance(node, dict):
            name = (
                node.get("name")
                or node.get("title")
                or node.get("collection_name")
                or node.get("gift_name")
            )

            collection_id = (
                node.get("id")
                or node.get("collection_id")
                or node.get("gift_id")
            )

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

    collections_func = getattr(
        portals,
        "collections",
        None,
    )

    if callable(collections_func):
        try:
            data = collections_func(
                limit=100,
                authData=auth_data,
            )

            if inspect.isawaitable(data):
                data = await data

            discovered = extract_collection_mapping(data)

        except Exception as error:
            print(
                "Ошибка получения коллекций:",
                repr(error),
            )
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

    min_price = safe_float(
        alert.get("min_price_ton"),
        0,
    )

    max_price = safe_float(
        alert.get("max_price_ton"),
        999999,
    )

    mapping = get_internal_mapping()
    gift_name = ""

    if collection not in ("", "__ALL__", "Любой"):
        resolved = resolve_name(
            collection,
            mapping,
        )

        if not resolved:
            raise RuntimeError(
                f"Коллекция {collection!r} не найдена"
            )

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
# MONOCHROME ANALYSIS
# ============================================================

def color_distance(color_a, color_b):
    return (
        (color_a[0] - color_b[0]) ** 2
        + (color_a[1] - color_b[1]) ** 2
        + (color_a[2] - color_b[2]) ** 2
    ) ** 0.5


def median_color(pixels):
    if not pixels:
        return None

    channels = [[], [], []]

    for pixel in pixels:
        for index in range(3):
            channels[index].append(pixel[index])

    return tuple(
        sorted(channel)[len(channel) // 2]
        for channel in channels
    )


def color_similarity(color_a, color_b):
    if color_a is None or color_b is None:
        return 0

    rgb_a = tuple(channel / 255 for channel in color_a)
    rgb_b = tuple(channel / 255 for channel in color_b)

    hsv_a = colorsys.rgb_to_hsv(*rgb_a)
    hsv_b = colorsys.rgb_to_hsv(*rgb_b)

    hue_a = hsv_a[0] * 360
    hue_b = hsv_b[0] * 360

    hue_difference = abs(hue_a - hue_b)
    hue_difference = min(
        hue_difference,
        360 - hue_difference,
    )

    saturation_difference = abs(
        hsv_a[1] - hsv_b[1]
    )

    brightness_difference = abs(
        hsv_a[2] - hsv_b[2]
    )

    saturation_average = (
        hsv_a[1] + hsv_b[1]
    ) / 2

    hue_weight = 0.55 * saturation_average
    saturation_weight = 0.25
    brightness_weight = 0.20

    penalty = (
        (hue_difference / 180) * 100 * hue_weight
        + saturation_difference * 100 * saturation_weight
        + brightness_difference * 100 * brightness_weight
    )

    return max(
        0,
        min(100, round(100 - penalty)),
    )


def unknown_monochrome(reason):
    return {
        "is_monochrome": None,
        "score": 0,
        "confidence": "none",
        "reason": reason,
    }


def analyze_image_monochrome(image_bytes):
    if not PIL_AVAILABLE:
        return unknown_monochrome(
            "Pillow не установлен"
        )

    if not image_bytes:
        return unknown_monochrome(
            "Пустое изображение"
        )

    try:
        image = Image.open(
            BytesIO(image_bytes)
        )

        image.load()
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGBA")
        image.thumbnail(IMAGE_ANALYSIS_SIZE)

        width, height = image.size

        if width < 30 or height < 30:
            return unknown_monochrome(
                "Изображение слишком маленькое"
            )

        pixels = image.load()

        border_width = max(
            2,
            int(min(width, height) * 0.08),
        )

        border_pixels = []

        for y in range(height):
            for x in range(width):
                if (
                    x < border_width
                    or x >= width - border_width
                    or y < border_width
                    or y >= height - border_width
                ):
                    r, g, b, alpha = pixels[x, y]

                    if alpha >= 180:
                        border_pixels.append((r, g, b))

        background_color = median_color(
            border_pixels
        )

        if background_color is None:
            return unknown_monochrome(
                "Не удалось определить цвет фона"
            )

        x1 = int(width * 0.12)
        x2 = int(width * 0.88)
        y1 = int(height * 0.12)
        y2 = int(height * 0.88)

        object_pixels = []
        total_pixels = 0

        for y in range(y1, y2):
            for x in range(x1, x2):
                r, g, b, alpha = pixels[x, y]

                if alpha < 180:
                    continue

                total_pixels += 1
                pixel = (r, g, b)

                if color_distance(
                    pixel,
                    background_color,
                ) >= 35:
                    object_pixels.append(pixel)

        if total_pixels == 0:
            return unknown_monochrome(
                "Нет подходящих пикселей"
            )

        object_ratio = (
            len(object_pixels) / total_pixels
        )

        if object_ratio < 0.05:
            return unknown_monochrome(
                "Не удалось выделить объект"
            )

        if object_ratio > 0.90:
            return unknown_monochrome(
                "Объект и фон невозможно разделить"
            )

        object_color = median_color(
            object_pixels
        )

        if object_color is None:
            return unknown_monochrome(
                "Не удалось определить цвет объекта"
            )

        score = color_similarity(
            object_color,
            background_color,
        )

        confidence = "medium"

        if object_ratio < 0.10 or object_ratio > 0.80:
            confidence = "low"

        if confidence == "low":
            is_monochrome = None
        else:
            is_monochrome = score >= 82

        return {
            "is_monochrome": is_monochrome,
            "score": score,
            "confidence": confidence,
            "reason": (
                f"Сходство цветов объекта и фона: {score}%"
            ),
        }

    except Exception as error:
        print(
            "Ошибка анализа изображения:",
            repr(error),
        )

        return unknown_monochrome(
            "Ошибка декодирования или анализа изображения"
        )


# ВАЖНО: download_image — отдельная функция верхнего уровня.
# Она не находится внутри analyze_image_monochrome().
async def download_image(photo_url):
    """
    Повторяет загрузку при сетевых ошибках и неполных ответах.
    Возвращает байты либо выбрасывает последнюю ошибку.
    """
    timeout = aiohttp.ClientTimeout(
        total=IMAGE_TIMEOUT,
        connect=10,
        sock_read=15,
    )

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
                async with session.get(
                    photo_url
                ) as response:

                    if response.status != 200:
                        raise RuntimeError(
                            f"HTTP {response.status}"
                        )

                    content_length = response.headers.get(
                        "Content-Length"
                    )

                    if content_length:
                        expected = safe_float(
                            content_length,
                            0,
                        )

                        if expected > MAX_IMAGE_BYTES:
                            raise RuntimeError(
                                "Изображение превышает лимит размера"
                            )

                    image_bytes = await response.content.read(
                        MAX_IMAGE_BYTES + 1
                    )

                    if len(image_bytes) > MAX_IMAGE_BYTES:
                        raise RuntimeError(
                            "Изображение превышает лимит размера"
                        )

                    if len(image_bytes) < 100:
                        raise RuntimeError(
                            "Слишком мало данных изображения"
                        )

                    return image_bytes

        except Exception as error:
            last_error = error

            print(
                f"Загрузка изображения: попытка "
                f"{attempt}/{IMAGE_DOWNLOAD_ATTEMPTS}:",
                repr(error),
            )

            if attempt < IMAGE_DOWNLOAD_ATTEMPTS:
                await asyncio.sleep(attempt * 0.8)

    raise RuntimeError(
        f"Не удалось загрузить изображение: {last_error!r}"
    )


async def get_monochrome_analysis(photo_url, cache):
    if not photo_url:
        return unknown_monochrome(
            "Нет ссылки на изображение"
        )

    if photo_url in cache:
        return cache[photo_url]

    if not PIL_AVAILABLE:
        result = unknown_monochrome(
            "Pillow не установлен"
        )
        cache[photo_url] = result
        return result

    try:
        image_bytes = await download_image(
            photo_url
        )

        result = analyze_image_monochrome(
            image_bytes
        )

    except Exception as error:
        print(
            "Не удалось скачать изображение:",
            repr(error),
        )

        result = unknown_monochrome(
            "Изображение недоступно после повторных попыток"
        )

    cache[photo_url] = result
    return result


# ============================================================
# MARKET ANALYSIS
# ============================================================

def get_floor_from_lots(lots):
    prices = [
        get_lot_price(item)
        for item in lots
        if get_lot_price(item) > 0
    ]

    if not prices:
        return None

    prices.sort()

    return statistics.median(
        prices[:min(10, len(prices))]
    )


async def search_collection_lots(
    collection_name,
    model,
    backdrop,
    auth_data,
):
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
        print(
            "Ошибка поиска коллекции",
            collection_name,
            repr(error),
        )
        return []

    valid = []

    for item in lots:
        price = get_lot_price(item)

        if price <= 0:
            continue

        item_model = get_model(item)
        item_backdrop = get_backdrop(item)

        if model:
            if not item_model:
                continue

            if normalize(item_model) != normalize(model):
                continue

        if backdrop:
            if not item_backdrop:
                continue

            if normalize(item_backdrop) != normalize(backdrop):
                continue

        valid.append(item)

    return valid


async def search_comparables(
    collection,
    model,
    backdrop,
    auth_data,
    cache,
):
    mapping = get_internal_mapping()
    resolved = resolve_name(collection, mapping)

    if not resolved:
        return {
            "same_prices": [],
            "cross_prices": [],
            "source": "none",
            "collections": [],
        }

    if not model or not backdrop:
        return {
            "same_prices": [],
            "cross_prices": [],
            "source": "insufficient_metadata",
            "collections": [],
        }

    cache_key = (
        "target",
        normalize(resolved),
        normalize(model),
        normalize(backdrop),
    )

    if cache_key not in cache:
        cache[cache_key] = await search_collection_lots(
            resolved,
            model,
            backdrop,
            auth_data,
        )

    target_lots = cache[cache_key]

    same_prices = [
        get_lot_price(item)
        for item in target_lots
        if get_lot_price(item) > 0
    ]

    same_floor = get_floor_from_lots(
        target_lots
    )

    cross_prices = []
    used_collections = []

    if same_prices:
        used_collections.append(resolved)

    if len(same_prices) < MIN_COMPARABLES:
        other_collections = [
            name
            for name in mapping.keys()
            if normalize(name) != normalize(resolved)
        ]

        checked = 0

        for other_name in other_collections:
            if checked >= MAX_CROSS_COLLECTIONS:
                break

            checked += 1

            other_key = (
                "cross",
                normalize(other_name),
                normalize(model),
                normalize(backdrop),
            )

            if other_key not in cache:
                cache[other_key] = await search_collection_lots(
                    other_name,
                    model,
                    backdrop,
                    auth_data,
                )

            other_lots = cache[other_key]

            if len(other_lots) < MIN_COMPARABLES:
                continue

            other_floor = get_floor_from_lots(
                other_lots
            )

            if not other_floor or other_floor <= 0:
                continue

            if same_floor and same_floor > 0:
                for item in other_lots:
                    price = get_lot_price(item)

                    if price <= 0:
                        continue

                    relative_price = (
                        price / other_floor
                    ) * same_floor

                    cross_prices.append(
                        relative_price
                    )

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

    collection = get_collection(
        gift,
        alert,
    )

    model = get_model(gift)
    backdrop = get_backdrop(gift)

    if purchase_price <= 0:
        return {
            "reliable": False,
            "sample": 0,
            "resale": None,
            "gross": None,
            "net": None,
            "roi": None,
            "cross_sample": 0,
            "cross_reference": None,
            "source": "invalid_price",
            "collections": [],
        }

    cache_key = (
        "analysis",
        normalize(collection),
        normalize(model or ""),
        normalize(backdrop or ""),
    )

    if cache_key not in cache:
        cache[cache_key] = await search_comparables(
            collection,
            model,
            backdrop,
            auth_data,
            cache,
        )

    result = cache[cache_key]

    same_prices = result["same_prices"]
    cross_prices = result["cross_prices"]

    reliable = len(same_prices) >= MIN_COMPARABLES

    resale_price = None
    gross_profit = None
    net_profit = None
    roi = None

    if reliable:
        resale_price = statistics.median(
            same_prices
        )

        gross_profit = (
            resale_price - purchase_price
        )

        net_sale = (
            resale_price * (1 - SELL_FEE_RATE)
        )

        net_profit = (
            net_sale - purchase_price
        )

        roi = (
            net_profit / purchase_price * 100
        )

    cross_reference = (
        statistics.median(cross_prices)
        if cross_prices
        else None
    )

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
        return (
            "📊 <b>Анализ рынка</b>\n"
            "Анализ не выполнен."
        )

    cross_sample = analysis.get(
        "cross_sample",
        0,
    )

    cross_reference = analysis.get(
        "cross_reference"
    )

    cross_text = ""

    if cross_reference is not None:
        cross_text = (
            "\nДополнительный ориентир по другим "
            "коллекциям: "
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
            "<i>Данные других коллекций не используются "
            "как прямая цена продажи.</i>"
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
        if SELL_FEE_RATE > 0
        else "Комиссия продажи не учтена"
    )

    roi_text = (
        f"{roi:+.1f}%"
        if roi is not None
        else "—"
    )

    source_names = (
        analysis.get("collections") or []
    )

    source_text = ", ".join(
        source_names[:4]
    ) or "—"

    return (
        "📊 <b>Оценка по активным объявлениям</b>\n"
        f"Ориентир продажи: <b>{format_gram(resale)} GRAM</b>\n"
        f"Валовая прибыль: <b>{gross:+.2f} GRAM</b>\n"
        f"Расчётная прибыль: <b>{net:+.2f} GRAM</b>\n"
        f"Доходность: <b>{roi_text}</b>\n"
        f"Аналогов в коллекции: {sample}\n"
        f"Аналогов из других коллекций: {cross_sample}\n"
        f"Коллекции: {html.escape(source_text)}\n"
        f"{fee_note}"
        f"{cross_text}\n\n"
        f"<b>{verdict}</b>\n"
        "<i>Это цены активных объявлений, "
        "а не подтверждённые сделки.</i>"
    )


# ============================================================
# TELEGRAM
# ============================================================

async def telegram_request(method, payload):
    url = (
        f"https://api.telegram.org/"
        f"bot{TG_BOT_TOKEN}/{method}"
    )

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        async with session.post(
            url,
            json=payload,
        ) as response:

            body = await response.text()

            if response.status != 200:
                print(
                    f"Telegram {method} error:",
                    response.status,
                    body,
                )
                return False

            try:
                data = await response.json()
            except Exception:
                return False

            if not data.get("ok"):
                print(
                    "Telegram API error:",
                    data,
                )
                return False

            return True


async def send_telegram(
    chat_id,
    message,
    item_url=None,
    photo_url=None,
):
    keyboard = None

    if item_url:
        keyboard = {
            "inline_keyboard": [[
                {
                    "text": "🛒 Открыть Portal",
                    "url": item_url,
                }
            ]]
        }

    if photo_url:
        short_caption = (
            "🎁 <b>LOOTIX | Найден NFT-подарок</b>"
        )

        photo_payload = {
            "chat_id": chat_id,
            "photo": photo_url,
            "caption": short_caption,
            "parse_mode": "HTML",
        }

        if keyboard:
            photo_payload["reply_markup"] = keyboard

        sent_photo = await telegram_request(
            "sendPhoto",
            photo_payload,
        )

        if sent_photo:
            message_payload = {
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "HTML",
            }

            if keyboard:
                message_payload["reply_markup"] = keyboard

            return await telegram_request(
                "sendMessage",
                message_payload,
            )

    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
    }

    if keyboard:
        payload["reply_markup"] = keyboard

    return await telegram_request(
        "sendMessage",
        payload,
    )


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
    item_id = str(
        field(gift, "id", "") or ""
    )

    if not item_id:
        print("Пропущен лот без ID.")
        return False

    if await finding_exists(user_id, item_id):
        print("Дубликат:", item_id)
        return False

    price = get_lot_price(gift)

    name = readable_value(
        first_value(
            gift,
            ("name", "title"),
        )
    ) or item_id

    collection_name = get_collection(
        gift,
        alert,
    )

    number = get_number(gift)
    model = get_model(gift)
    backdrop = get_backdrop(gift)
    photo = get_image_url(gift)

    item_url = (
        f"https://t.me/portals?startapp=gift_{item_id}"
    )

    beauty_type = (
        number_analysis.get("type")
        if number_analysis
        else None
    )

    mono_value = (
        monochrome_analysis.get("is_monochrome")
        if monochrome_analysis
        else None
    )

    is_monochrome = mono_value is True

    print("Gift:", name)
    print("Number:", number or "—")

    print(
        "Number score:",
        (number_analysis or {}).get("score", 0),
    )

    print("Model:", model or "—")
    print("Backdrop:", backdrop or "—")

    print(
        "Monochrome:",
        "YES" if mono_value is True
        else "NO" if mono_value is False
        else "UNKNOWN",
    )

    print(
        "Monochrome score:",
        (monochrome_analysis or {}).get("score", 0),
    )

    try:
        analysis = await analyze_offer(
            gift,
            alert,
            auth_data,
            analysis_cache,
        )

    except Exception as error:
        print(
            "Market analysis error:",
            repr(error),
        )

        analysis = {
            "reliable": False,
            "sample": 0,
            "cross_sample": 0,
            "resale": None,
            "gross": None,
            "net": None,
            "roi": None,
            "source": "error",
            "collections": [],
        }

    # Используем только существующие колонки Supabase.
    # Неизвестный результат сохраняется как False в старой
    # boolean-колонке; точный статус UNKNOWN остаётся в уведомлении.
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

    response = (
        supabase.table("findings")
        .insert(payload)
        .execute()
    )

    if not response.data:
        print(
            "Supabase не подтвердил сохранение:",
            item_id,
        )
        return False

    number_text = (
        f"#{html.escape(str(number))}"
        if number is not None
        else "Не указан"
    )

    number_score = (
        number_analysis.get("score", 0)
        if number_analysis
        else 0
    )

    number_reason = (
        number_analysis.get("reason", "")
        if number_analysis
        else ""
    )

    mono_score = (
        monochrome_analysis.get("score", 0)
        if monochrome_analysis
        else 0
    )

    mono_confidence = (
        monochrome_analysis.get("confidence", "none")
        if monochrome_analysis
        else "none"
    )

    confidence_names = {
        "high": "Высокая",
        "medium": "Средняя",
        "low": "Низкая",
        "none": "Нет данных",
    }

    confidence_text = confidence_names.get(
        mono_confidence,
        "Неизвестна",
    )

    if mono_value is True:
        mono_status = "Да"
    elif mono_value is False:
        mono_status = "Нет"
    else:
        mono_status = "Не удалось определить"

    message = (
        "🎁 <b>LOOTIX | Найден NFT-подарок</b>\n\n"
        f"<b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Номер: <b>{number_text}</b>\n"
        f"Модель: {html.escape(str(model or '—'))}\n"
        f"Фон: {html.escape(str(backdrop or '—'))}\n\n"
        f"💰 Цена покупки: <b>{price:.2f} GRAM</b>\n\n"
        "🎨 <b>Анализ внешнего вида</b>\n"
        f"Монохром: <b>{mono_status}</b>\n"
        f"Сходство цветов: {mono_score}/100\n"
        f"Уверенность анализа: {confidence_text}\n\n"
        "🔢 <b>Анализ номера</b>\n"
        f"Оценка номера: <b>{number_score}/100</b>\n"
        f"Особенность: "
        f"{html.escape(str(number_reason or 'Обычный номер'))}\n\n"
        f"{analysis_text(analysis)}"
    )

    if beauty_type:
        message += (
            "\n\n✨ Особенный номер: "
            f"<b>{html.escape(str(beauty_type))}</b>"
        )

    sent = await send_telegram(
        user_id,
        message,
        item_url=item_url,
        photo_url=photo or None,
    )

    print(
        "Telegram notification:"
        # ============================================================
# MAIN
# ============================================================

async def main():
    print("\n======================================")
    print("LOOTIX NFT PORTAL MONITOR")
    print("======================================")

    try:
        version = importlib.metadata.version(
            "faportalsmp"
        )
    except Exception:
        version = "unknown"

    print("faportalsmp version:", version)

    print(
        "Portal module:",
        getattr(portals, "__file__", "unknown"),
    )

    print(
        "Sell fee:",
        f"{SELL_FEE_RATE * 100:.1f}%",
    )

    print(
        "Pillow available:",
        PIL_AVAILABLE,
    )

    print(
        "Truncated image support:",
        PIL_AVAILABLE,
    )

    try:
        print(
            "Search signature:",
            inspect.signature(portals.search),
        )
    except Exception as error:
        print(
            "Search signature unavailable:",
            repr(error),
        )

    # Авторизация Portal.
    try:
        auth_data = await get_portal_token()

    except Exception as error:
        print(
            "AUTH ERROR:",
            repr(error),
        )
        return

    # Обновляем коллекции.
    mapping = await refresh_collections(
        auth_data
    )

    if not mapping:
        print(
            "ВНИМАНИЕ: словарь коллекций недоступен."
        )

    # Загружаем активные поиски.
    try:
        response = (
            supabase.table("user_alerts")
            .select("*")
            .eq("is_active", True)
            .execute()
        )

        alerts = response.data or []

    except Exception as error:
        print(
            "Supabase alerts error:",
            repr(error),
        )
        return

    if not alerts:
        print("Нет активных запросов.")
        return

    print(
        "Активных алертов:",
        len(alerts),
    )

    analysis_cache = {}
    monochrome_cache = {}

    # Диагностика структуры первых двух подарков
    # за весь запуск, чтобы не засорять GitHub Actions.
    debugged_gifts = 0

    for alert in alerts:
        owner_id = str(alert["user_id"])
        alert_id = alert["id"]

        is_once = bool(
            alert.get("is_once")
        )

        is_beauty = bool(
            alert.get("is_beauty")
        )

        wants_monochrome = bool(
            alert.get("is_monochrome")
        )

        min_price = safe_float(
            alert.get("min_price_ton"),
            0,
        )

        max_price = safe_float(
            alert.get("max_price_ton"),
            999999,
        )

        print(
            f"\n--- ALERT {alert_id} "
            f"user={owner_id} "
            f"collection={alert.get('collection_name')} "
            f"once={is_once} ---"
        )

        try:
            lots = await portal_search(
                alert,
                auth_data,
            )

            print(
                "Получено лотов:",
                len(lots),
            )

            found_count = 0
            checked_count = 0
            skipped_monochrome_unknown = 0
            skipped_monochrome_false = 0

            for gift in lots:
                if debugged_gifts < 2:
                    debug_gift_structure(
                        gift,
                        debugged_gifts + 1,
                    )
                    debugged_gifts += 1

                item_id = field(
                    gift,
                    "id",
                )

                if not item_id:
                    continue

                price = get_lot_price(gift)

                if price < min_price or price > max_price:
                    continue

                checked_count += 1

                # Анализ красивого номера.
                number = get_number(gift)

                number_analysis = get_number_analysis(
                    number
                )

                if (
                    is_beauty
                    and number_analysis["score"] < 45
                ):
                    continue

                # Анализ монохрома.
                photo = get_image_url(gift)

                monochrome_analysis = (
                    await get_monochrome_analysis(
                        photo,
                        monochrome_cache,
                    )
                )

                mono_value = monochrome_analysis.get(
                    "is_monochrome"
                )

                if wants_monochrome:
                    if mono_value is None:
                        skipped_monochrome_unknown += 1
                        print(
                            "Пропуск: монохром не удалось определить.",
                            item_id,
                        )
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

            print(
                "Проверено лотов:",
                checked_count,
            )

            print(
                "Новых находок:",
                found_count,
            )

            print(
                "Пропущено: монохром не определён:",
                skipped_monochrome_unknown,
            )

            print(
                "Пропущено: не монохром:",
                skipped_monochrome_false,
            )

            # Одноразовый запрос отключаем только после
            # успешного сохранения хотя бы одной находки.
            #
            # Пустой результат, неподходящие подарки,
            # неизвестный монохром, дубликаты и ошибки
            # не отключают запрос.
            if is_once and found_count > 0:
                update_response = (
                    supabase.table("user_alerts")
                    .update({
                        "is_active": False
                    })
                    .eq("id", alert_id)
                    .execute()
                )

                if update_response.data:
                    print(
                        "Одноразовый запрос завершён."
                    )
                else:
                    print(
                        "Не удалось отключить одноразовый запрос."
                    )

            elif is_once:
                print(
                    "Одноразовый запрос оставлен активным: "
                    "новых находок не сохранено."
                )

        except Exception as error:
            print(
                f"[{owner_id}] Portal/search error:",
                repr(error),
            )

            if is_once:
                print(
                    "Одноразовый запрос оставлен активным "
                    "из-за ошибки."
                )

        await asyncio.sleep(0.5)

    print(
        "\n========== MONITOR FINISHED =========="
    )


if __name__ == "__main__":
    asyncio.run(main())
        "sent" if sent else "failed",
        item_id,
    )

    print(
        "Новая находка сохранена:",
        item_id,
    )

    return True
