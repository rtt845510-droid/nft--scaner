import os
import re
import html
import asyncio
import inspect
import importlib
import importlib.metadata
import statistics
import colorsys
from collections import Counter
from urllib.parse import urlparse
from io import BytesIO

import aiohttp
import aportalsmp as portals
from aportalsmp import update_auth
from supabase import create_client

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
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

# Настройки анализа монохрома.
MONO_BORDER_SIZE = 0.12
MONO_COLOR_DISTANCE = 72
MONO_MIN_MATCH_RATIO = 0.62
MONO_MIN_FOREGROUND_RATIO = 0.025
MONO_MAX_FOREGROUND_RATIO = 0.78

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


def nested_value(obj, names, max_depth=3):
    """
    Ищет значение в объекте и нескольких уровнях вложенности.
    Не обходит произвольные бесконечные структуры.
    """
    if obj is None:
        return None

    direct = first_value(obj, names)

    if direct is not None:
        return direct

    if max_depth <= 0:
        return None

    data = to_dict(obj)

    if not isinstance(data, dict):
        return None

    for key, value in data.items():
        if isinstance(value, dict):
            result = nested_value(
                value,
                names,
                max_depth - 1,
            )

            if result is not None:
                return result

    return None


def get_number(gift):
    """
    В Portal номер NFT может приходить в:
    external_collection_number или tg_id.
    Дополнительно проверяем альтернативные названия.
    """
    value = nested_value(
        gift,
        (
            "external_collection_number",
            "tg_id",
            "number",
            "gift_number",
            "serial_number",
            "num",
        ),
        max_depth=4,
    )

    if value is None:
        return None

    # Если номер пришёл объектом.
    if not isinstance(value, (str, int, float)):
        value = first_value(
            value,
            (
                "external_collection_number",
                "number",
                "value",
                "id",
            ),
        )

    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    # Номер должен быть числовым.
    match = re.search(r"\d+", text)

    return match.group(0) if match else None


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
        return float(value)
    except (ValueError, TypeError):
        return default


def format_gram(value):
    try:
        return f"{float(value):.2f}"
    except (ValueError, TypeError):
        return "—"


# ============================================================
# BEAUTIFUL NUMBER ANALYSIS
# ============================================================

def get_number_analysis(number):
    try:
        n = int(number)
    except (ValueError, TypeError):
        return {
            "type": None,
            "score": 0,
            "reason": "Номер не определён",
        }

    if n <= 0:
        return {
            "type": None,
            "score": 0,
            "reason": "Некорректный номер",
        }

    s = str(n)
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
        score = max(score, 40)
        patterns.append("Номер до 1000")

    if len(set(s)) == 1:
        score = max(score, 95)
        patterns.append("Repdigit")

    if len(s) >= 3 and s == s[::-1]:
        score = max(score, 85)
        patterns.append("Palindrome")

    digits = [int(x) for x in s]

    if len(digits) >= 3:
        ascending = all(
            digits[i + 1] - digits[i] == 1
            for i in range(len(digits) - 1)
        )

        descending = all(
            digits[i] - digits[i + 1] == 1
            for i in range(len(digits) - 1)
        )

        if ascending or descending:
            score = max(score, 90)
            patterns.append("Sequence")

    if len(s) == 4 and s[0] == s[1] and s[2] == s[3]:
        score = max(score, 75)
        patterns.append("Double pairs")

    if any(
        s[i] == s[i + 1]
        for i in range(len(s) - 1)
    ):
        score = max(score, 45)
        patterns.append("Repeated digits")

    if n % 1000 == 0:
        score = max(score, 85)
        patterns.append("Round 1000")
    elif n % 100 == 0:
        score = max(score, 70)
        patterns.append("Round 100")
    elif n % 10 == 0:
        score = max(score, 35)
        patterns.append("Round 10")

    if len(s) == 4 and s[0] == s[3] and s[1] == s[2]:
        score = max(score, 85)
        patterns.append("Mirror")

    if score < 45:
        return {
            "type": None,
            "score": score,
            "reason": ", ".join(patterns) or "Обычный номер",
        }

    priority = [
        "Очень низкий номер",
        "Repdigit",
        "Sequence",
        "Palindrome",
        "Mirror",
        "Double pairs",
        "Round 1000",
        "Round 100",
        "Низкий номер",
    ]

    selected = next(
        (
            item for item in priority
            if item in patterns
        ),
        patterns[0] if patterns else "Special",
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
        resolved = resolve_name(collection, mapping)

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
        int(statistics.median(channel))
        for channel in channels
    )


def get_border_pixels(image):
    width, height = image.size
    pixels = image.load()

    border_x = max(2, int(width * MONO_BORDER_SIZE))
    border_y = max(2, int(height * MONO_BORDER_SIZE))

    result = []

    for y in range(height):
        for x in range(width):
            is_border = (
                x < border_x
                or x >= width - border_x
                or y < border_y
                or y >= height - border_y
            )

            if not is_border:
                continue

            r, g, b, alpha = pixels[x, y]

            if alpha < 180:
                continue

            result.append((r, g, b))

    return result


def rgb_to_hsv(color):
    return colorsys.rgb_to_hsv(
        color[0] / 255,
        color[1] / 255,
        color[2] / 255,
    )


def hsv_color_distance(color_a, color_b):
    """
    Сравнение цветов в HSV.
    Учитывает оттенок, насыщенность и яркость.
    """
    h1, s1, v1 = rgb_to_hsv(color_a)
    h2, s2, v2 = rgb_to_hsv(color_b)

    hue_delta = abs(h1 - h2)
    hue_delta = min(hue_delta, 1 - hue_delta)

    hue_component = hue_delta * 255
    saturation_component = abs(s1 - s2) * 255
    value_component = abs(v1 - v2) * 255

    return (
        hue_component * 0.55
        + saturation_component * 0.25
        + value_component * 0.20
    )


def analyze_image_monochrome(image_bytes):
    """
    Консервативный анализ:
    1. Определяем цвет фона по краям изображения.
    2. Ищем пиксели, отличающиеся от фона.
    3. Проверяем, какая доля объекта близка к цвету фона.
    4. Не засчитываем изображения с недостаточной уверенностью.

    Это эвристика, а не полноценная сегментация объекта.
    """

    if not PIL_AVAILABLE:
        return {
            "is_monochrome": False,
            "score": 0,
            "confidence": "none",
            "reason": "Pillow не установлен",
        }

    try:
        image = Image.open(
            BytesIO(image_bytes)
        ).convert("RGBA")

        image.thumbnail((220, 220))

        width, height = image.size

        if width < 30 or height < 30:
            raise ValueError(
                "Изображение слишком маленькое"
            )

        pixels = image.load()

        # Цвет фона определяем по краям.
        border_pixels = get_border_pixels(image)
        background_color = median_color(border_pixels)

        if background_color is None:
            raise ValueError(
                "Не удалось определить цвет фона"
            )

        foreground_pixels = []

        total_valid = 0

        for y in range(height):
            for x in range(width):
                r, g, b, alpha = pixels[x, y]

                if alpha < 180:
                    continue

                total_valid += 1

                pixel = (r, g, b)

                distance = color_distance(
                    pixel,
                    background_color,
                )

                # Пиксели, заметно отличающиеся от фона,
                # считаем возможной частью объекта.
                if distance > 42:
                    foreground_pixels.append(pixel)

        if total_valid == 0:
            raise ValueError(
                "Нет непрозрачных пикселей"
            )

        foreground_ratio = (
            len(foreground_pixels) / total_valid
        )

        # Слишком мало отличающихся пикселей:
        # объект не удалось выделить.
        if foreground_ratio < MONO_MIN_FOREGROUND_RATIO:
            return {
                "is_monochrome": False,
                "score": 0,
                "confidence": "low",
                "reason": "Объект не удалось надёжно выделить",
            }

        # Почти всё изображение отличается от фона:
        # фон мог быть определён неверно.
        if foreground_ratio > MONO_MAX_FOREGROUND_RATIO:
            return {
                "is_monochrome": False,
                "score": 0,
                "confidence": "low",
                "reason": "Не удалось надёжно отделить фон",
            }

        # Проверяем пиксели объекта:
        # насколько они близки к цвету фона.
        matching_pixels = 0
        distances = []

        for pixel in foreground_pixels:
            distance = hsv_color_distance(
                pixel,
                background_color,
            )

            distances.append(distance)

            if distance <= MONO_COLOR_DISTANCE:
                matching_pixels += 1

        match_ratio = (
            matching_pixels / len(foreground_pixels)
        )

        median_distance = statistics.median(distances)

        # Чем больше пикселей объекта близки к фону,
        # тем выше сходство.
        score = round(match_ratio * 100)

        # Дополнительное ограничение:
        # если медианное различие слишком велико,
        # подарок не может считаться монохромным.
        is_monochrome = (
            match_ratio >= MONO_MIN_MATCH_RATIO
            and median_distance <= 85
        )

        if is_monochrome:
            confidence = (
                "high" if match_ratio >= 0.78
                else "medium"
            )

            reason = (
                f"Совпадение цветов объекта и фона: "
                f"{score}%"
            )
        else:
            confidence = "medium"

            reason = (
                f"Недостаточное совпадение цветов: "
                f"{score}%"
            )

        return {
            "is_monochrome": is_monochrome,
            "score": score,
            "confidence": confidence,
            "reason": reason,
            "foreground_ratio": round(
                foreground_ratio,
                3,
            ),
            "median_color_distance": round(
                median_distance,
                2,
            ),
        }

    except Exception as error:
        print(
            "Ошибка анализа изображения:",
            repr(error),
        )

        return {
            "is_monochrome": False,
            "score": 0,
            "confidence": "none",
            "reason": "Ошибка анализа изображения",
        }


async def get_monochrome_analysis(photo_url, cache):
    if not photo_url:
        return {
            "is_monochrome": False,
            "score": 0,
            "confidence": "none",
            "reason": "Нет изображения",
        }

    if photo_url in cache:
        return cache[photo_url]

    if not PIL_AVAILABLE:
        result = {
            "is_monochrome": False,
            "score": 0,
            "confidence": "none",
            "reason": "Pillow не установлен",
        }

        cache[photo_url] = result
        return result

    try:
        timeout = aiohttp.ClientTimeout(total=20)

        async with aiohttp.ClientSession(
            timeout=timeout
        ) as session:
            async with session.get(photo_url) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"HTTP {response.status}"
                    )

                image_bytes = await response.read()

        result = analyze_image_monochrome(
            image_bytes
        )

    except Exception as error:
        print(
            "Не удалось скачать изображение:",
            repr(error),
        )

        result = {
            "is_monochrome": False,
            "score": 0,
            "confidence": "none",
            "reason": "Изображение недоступно",
        }

    cache[photo_url] = result

    return result


# ============================================================
# MARKET ANALYSIS
# ============================================================

def get_lot_price(item):
    return safe_float(
        first_value(
            item,
            ("price", "price_gram", "amount"),
        ),
        0,
    )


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
            "prices": [],
            "source": "none",
            "collections": [],
        }

    if not model or not backdrop:
        return {
            "prices": [],
            "source": "insufficient_metadata",
            "collections": [],
        }

    target_lots = await search_collection_lots(
        resolved,
        model,
        backdrop,
        auth_data,
    )

    target_floor = get_floor_from_lots(
        target_lots
    )

    if not target_floor or target_floor <= 0:
        return {
            "prices": [],
            "source": "no_target_floor",
            "collections": [],
        }

    normalized_prices = []
    used_collections = []

    for item in target_lots:
        price = get_lot_price(item)

        if price > 0:
            normalized_prices.append(price)

    if normalized_prices:
        used_collections.append(resolved)

    if len(normalized_prices) < MIN_COMPARABLES:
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

            cache_key = (
                "cross",
                normalize(other_name),
                normalize(model),
                normalize(backdrop),
            )

            if cache_key not in cache:
                other_lots = await search_collection_lots(
                    other_name,
                    model,
                    backdrop,
                    auth_data,
                )

                cache[cache_key] = other_lots

            other_lots = cache[cache_key]

            if len(other_lots) < MIN_COMPARABLES:
                continue

            other_floor = get_floor_from_lots(
                other_lots
            )

            if not other_floor or other_floor <= 0:
                continue

            for item in other_lots:
                price = get_lot_price(item)

                if price <= 0:
                    continue

                normalized_price = (
                    price / other_floor
                ) * target_floor

                normalized_prices.append(
                    normalized_price
                )

            used_collections.append(other_name)

    source = (
        "same_and_cross_collection"
        if len(used_collections) > 1
        else "same_collection"
    )

    return {
        "prices": normalized_prices,
        "source": source,
        "collections": used_collections,
    }


async def analyze_offer(
    gift,
    alert,
    auth_data,
    cache,
):
    purchase_price = get_lot_price(gift)

    collection = get_collection(gift, alert)
    model = get_model(gift)
    backdrop = get_backdrop(gift)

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
    prices = result["prices"]

    if len(prices) < MIN_COMPARABLES:
        return {
            "reliable": False,
            "sample": len(prices),
            "resale": None,
            "gross": None,
            "net": None,
            "roi": None,
            "source": result["source"],
            "collections": result["collections"],
        }

    resale_price = statistics.median(prices)

    gross_profit = resale_price - purchase_price

    net_sale = resale_price * (
        1 - SELL_FEE_RATE
    )

    net_profit = net_sale - purchase_price

    roi = (
        net_profit / purchase_price * 100
        if purchase_price > 0
        else None
    )

    return {
        "reliable": True,
        "sample": len(prices),
        "resale": resale_price,
        "gross": gross_profit,
        "net": net_profit,
        "roi": roi,
        "source": result["source"],
        "collections": result["collections"],
    }


def analysis_text(analysis):
    if not analysis or not analysis.get("reliable"):
        count = (analysis or {}).get(
            "sample",
            0,
        )

        return (
            "📊 <b>Анализ рынка</b>\n"
            "Недостаточно сопоставимых лотов.\n"
            f"Найдено аналогов: {count}\n"
            "Оценка перепродажи не определена."
        )

    resale = analysis["resale"]
    gross = analysis["gross"]
    net = analysis["net"]
    roi = analysis["roi"]
    sample = analysis["sample"]

    if net > 0:
        if roi is not None and roi >= 20:
            verdict = "🟢 Выгодное предложение"
        elif roi is not None and roi >= 5:
            verdict = "🟡 Умеренно выгодное"
        else:
            verdict = "⚪ Небольшой запас прибыли"
    else:
        verdict = "🔴 Не выгодно по текущей оценке"

    fee_note = (
        f"Комиссия продажи: {SELL_FEE_RATE * 100:.1f}%"
        if SELL_FEE_RATE > 0
        else "Комиссия не учтена"
    )

    roi_text = (
        f"{roi:+.1f}%"
        if roi is not None
        else "—"
    )

    source_names = analysis.get("collections") or []
    source_text = ", ".join(source_names[:4]) or "—"

    return (
        "📊 <b>Оценка по активным объявлениям</b>\n"
        f"Ориентир продажи: <b>{format_gram(resale)} GRAM</b>\n"
        f"Валовая прибыль: <b>{gross:+.2f} GRAM</b>\n"
        f"Расчётная прибыль: <b>{net:+.2f} GRAM</b>\n"
        f"Доходность: <b>{roi_text}</b>\n"
        f"Сопоставимых лотов: {sample}\n"
        f"Коллекции: {html.escape(source_text)}\n"
        f"{fee_note}\n\n"
        f"<b>{verdict}</b>\n"
        "<i>Это цены объявлений, а не подтверждённые сделки.</i>"
    )# ============================================================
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
        caption = message[:1000]

        payload = {
            "chat_id": chat_id,
            "photo": photo_url,
            "caption": caption,
            "parse_mode": "HTML",
        }

        if keyboard:
            payload["reply_markup"] = keyboard

        sent = await telegram_request(
            "sendPhoto",
            payload,
        )

        if sent:
            return True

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

    is_monochrome = bool(
        monochrome_analysis
        and monochrome_analysis.get("is_monochrome")
    )

    print("Gift:", name)
    print("Item ID:", item_id)
    print("Number:", number or "—")
    print(
        "Number score:",
        (number_analysis or {}).get("score", 0),
    )
    print("Model:", model or "—")
    print("Backdrop:", backdrop or "—")
    print("Monochrome:", is_monochrome)
    print(
        "Monochrome score:",
        (monochrome_analysis or {}).get("score", 0),
    )
    print(
        "Monochrome confidence:",
        (monochrome_analysis or {}).get(
            "confidence",
            "none",
        ),
    )

    if number is None:
        data = to_dict(gift) or {}

        print(
            "DEBUG: поля объекта без номера:",
            list(data.keys())[:60],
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
        }

    # Используем только существующие колонки Supabase.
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

    mono_status = (
        "Да"
        if is_monochrome
        else "Нет / не подтверждено"
    )

    mono_reason = (
        monochrome_analysis.get("reason", "")
        if monochrome_analysis
        else ""
    )

    message = (
        "🎁 <b>NEXO | Найден NFT-подарок</b>\n\n"
        f"<b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Номер: <b>{number_text}</b>\n"
        f"Модель: {html.escape(str(model or '—'))}\n"
        f"Фон: {html.escape(str(backdrop or '—'))}\n\n"
        f"💰 Цена покупки: <b>{price:.2f} GRAM</b>\n\n"
        "🎨 <b>Анализ внешнего вида</b>\n"
        f"Монохром: <b>{mono_status}</b>\n"
        f"Сходство цветов: {mono_score}/100\n"
        f"<i>{html.escape(str(mono_reason))}</i>\n\n"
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
        "Telegram notification:",
        "sent" if sent else "failed",
        item_id,
    )

    print(
        "Новая находка сохранена:",
        item_id,
    )

    return True


# ============================================================
# MAIN
# ============================================================

async def main():
    print("\n======================================")
    print("NEXO NFT PORTAL MONITOR")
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
    print("Pillow available:", PIL_AVAILABLE)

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
        print("AUTH ERROR:", repr(error))
        return

    # Обновляем коллекции.
    await refresh_collections(auth_data)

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

    print("Активных алертов:", len(alerts))

    # Кеши действуют в рамках одного запуска.
    analysis_cache = {}
    monochrome_cache = {}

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
            # Если Portal вернёт ошибку, одноразовый
            # запрос останется активным.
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

            for gift in lots:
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

                if (
                    wants_monochrome
                    and not monochrome_analysis["is_monochrome"]
                ):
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

            # Одноразовый запрос отключаем только тогда,
            # когда Portal действительно вернул лоты
            # и обработка завершилась без ошибки.
            if is_once and len(lots) > 0:
                (
                    supabase.table("user_alerts")
                    .update({"is_active": False})
                    .eq("id", alert_id)
                    .execute()
                )

                print(
                    "Одноразовый запрос завершён."
                )

            elif is_once:
                print(
                    "Одноразовый запрос оставлен активным: "
                    "Portal не вернул лоты."
                )

        except Exception as error:
            print(
                f"[{owner_id}] Portal/search error:",
                repr(error),
            )

            if is_once:
                print(
                    "Одноразовый запрос сохранён: "
                    "поиск завершился ошибкой."
                )

        await asyncio.sleep(0.5)

    print(
        "\n========== MONITOR FINISHED =========="
    )


if __name__ == "__main__":
    asyncio.run(main())
