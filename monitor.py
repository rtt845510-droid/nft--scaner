
import os
import re
import html
import asyncio
import inspect
import importlib
import importlib.metadata
import statistics
from urllib.parse import urlparse

import aiohttp
import aportalsmp as portals
from aportalsmp import update_auth
from supabase import create_client


# ============================================================
# CONFIG
# ============================================================

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
TG_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

TG_API_ID = os.environ.get("TG_API_ID")
TG_API_HASH = os.environ.get("TG_API_HASH")
TG_SESSION_STRING = os.environ.get("TG_SESSION_STRING")

# Комиссия продажи в долях:
# 0.05 = 5%, 0.03 = 3%.
# По умолчанию комиссия не учитывается.
try:
    SELL_FEE_RATE = float(
        os.environ.get("PORTAL_SELL_FEE_RATE", "0")
    )
except (ValueError, TypeError):
    SELL_FEE_RATE = 0.0

SELL_FEE_RATE = max(0.0, min(SELL_FEE_RATE, 0.5))

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


# ============================================================
# HELPERS
# ============================================================

ALIASES = {
    "мифическая маска": "myth mask",
    "миф маска": "myth mask",
    "mythical mask": "myth mask",
    "chill flame": "chill flame",
    "berry box": "berry box",
}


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


def get_number(gift):
    return first_value(
        gift,
        (
            "number",
            "gift_number",
            "serial_number",
            "num",
        ),
    )


def get_model(gift):
    value = first_value(
        gift,
        (
            "model",
            "model_name",
            "gift_model",
        ),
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
        (
            "collection_name",
            "gift_name",
            "collection",
        ),
    )

    if value is None:
        value = alert.get("collection_name")

    return readable_value(value) or "Any"


def get_image_url(gift):
    """
    Ищет URL изображения в разных полях объекта Portal.
    """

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


def get_beauty(number):
    try:
        n = int(number)
    except (ValueError, TypeError):
        return None

    if n <= 0:
        return None

    s = str(n)

    if n <= 100:
        return "Elite"

    if len(set(s)) == 1:
        return "Repdigit"

    if s == s[::-1]:
        return "Palindrome"

    if n <= 1000:
        return "Special"

    if n % 1000 == 0 or n % 100 == 0:
        return "Round"

    return None


def format_gram(value):
    try:
        return f"{float(value):.2f}"
    except (ValueError, TypeError):
        return "—"


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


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

            if not result:
                raise RuntimeError("Пустой authData")

            supabase.table("portal_tokens").insert(
                {"token": result}
            ).execute()

            print("Portal authData обновлён.")
            return result

        except Exception as error:
            print("Не удалось обновить токен:", repr(error))

    print("Используем Portal token из Supabase.")

    response = (
        supabase.table("portal_tokens")
        .select("token")
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )

    if not response.data:
        raise RuntimeError("В portal_tokens нет токена")

    token = response.data[0].get("token")

    if not token:
        raise RuntimeError("В Supabase найден пустой токен")

    print("Portal token загружен. Длина:", len(token))
    return token


# ============================================================
# COLLECTIONS
# ============================================================

def get_internal_mapping():
    try:
        module = importlib.import_module(
            "aportalsmp.utils.collections_ids"
        )

    except Exception as error:
        print("Ошибка импорта collections_ids:", repr(error))
        return None

    print("Collections module:", module.__file__)

    preferred = getattr(module, "collections_ids", None)

    if isinstance(preferred, dict):
        return preferred

    dictionaries = [
        value
        for value in vars(module).values()
        if isinstance(value, dict)
    ]

    if not dictionaries:
        return None

    return max(dictionaries, key=len)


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

                elif isinstance(item, list):
                    walk(item)

    converted = to_dict(data)
    walk(converted if converted is not None else data)

    return result


async def refresh_collections(auth_data):
    print("\n========== PORTAL COLLECTIONS ==========")

    collections_func = getattr(portals, "collections", None)

    if not callable(collections_func):
        print("portals.collections() отсутствует.")
        return get_internal_mapping()

    try:
        data = collections_func(
            limit=100,
            authData=auth_data,
        )

        if inspect.isawaitable(data):
            data = await data

        print("Collections response type:", type(data))

        discovered = extract_collection_mapping(data)

        print("Извлечено пар название/ID:", len(discovered))

        for name, collection_id in list(discovered.items())[:30]:
            print(f"{name} -> {collection_id}")

    except Exception as error:
        print("Ошибка portals.collections():", repr(error))
        discovered = {}

    mapping = get_internal_mapping()

    if not isinstance(mapping, dict):
        print("Внутренний словарь коллекций не найден.")
        return None

    print("Коллекций в библиотеке до обновления:", len(mapping))

    for name, collection_id in discovered.items():
        mapping[name] = collection_id

    print("Коллекций после обновления:", len(mapping))

    for name in ("Myth Mask", "Chill Flame", "Berry Box"):
        print(
            name,
            "=>",
            resolve_name(name, mapping) or "NOT FOUND"
        )

    print("========== END COLLECTIONS ==========\n")

    return mapping


# ============================================================
# PORTAL SEARCH
# ============================================================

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
            available = (
                list(mapping.keys())[:30]
                if isinstance(mapping, dict)
                else []
            )

            raise RuntimeError(
                f"Коллекция {collection!r} не найдена. "
                f"Доступные: {available}"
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

    print("Search:", kwargs["gift_name"] or "ALL")
    print("Price:", min_price, "-", max_price)
    print("Backdrop:", background or "ALL")

    result = portals.search(**kwargs)

    if inspect.isawaitable(result):
        result = await result

    return result or []


# ============================================================
# MARKET ANALYSIS
# ============================================================

async def search_comparables(
    collection,
    model,
    backdrop,
    auth_data,
):
    """
    Ищет похожие подарки для оценки цены перепродажи.

    Сначала пробует модель + фон.
    Если результатов мало, расширяет поиск.
    """

    mapping = get_internal_mapping()
    resolved = resolve_name(collection, mapping)

    if not resolved:
        return []

    attempts = []

    if model and backdrop:
        attempts.append({
            "model": [model],
            "backdrop": [backdrop],
        })

    if model:
        attempts.append({
            "model": [model],
        })

    if backdrop:
        attempts.append({
            "backdrop": [backdrop],
        })

    attempts.append({})

    for filters in attempts:
        kwargs = {
            "gift_name": resolved,
            "min_price": 0,
            "max_price": 999999,
            "limit": 50,
            "authData": auth_data,
        }

        kwargs.update(filters)

        try:
            result = portals.search(**kwargs)

            if inspect.isawaitable(result):
                result = await result

            result = result or []

            valid = []

            for item in result:
                price = safe_float(field(item, "price"), 0)

                if price <= 0:
                    continue

                item_model = get_model(item)
                item_backdrop = get_backdrop(item)

                if model and item_model:
                    if normalize(item_model) != normalize(model):
                        continue

                if backdrop and item_backdrop:
                    if normalize(item_backdrop) != normalize(backdrop):
                        continue

                valid.append(item)

            if len(valid) >= 3:
                return valid

        except Exception as error:
            print(
                "Comparable search error:",
                repr(error)
            )

    return []


async def analyze_offer(gift, alert, auth_data, cache):
    """
    Оценивает перепродажу по медианной цене похожих лотов.
    """

    purchase_price = safe_float(
        field(gift, "price"),
        0,
    )

    collection = get_collection(gift, alert)
    model = get_model(gift)
    backdrop = get_backdrop(gift)

    cache_key = (
        normalize(collection),
        normalize(model or ""),
        normalize(backdrop or ""),
    )

    if cache_key not in cache:
        print(
            "Анализ рынка:",
            collection,
            model or "ALL MODELS",
            backdrop or "ALL BACKDROPS",
        )

        comparables = await search_comparables(
            collection,
            model,
            backdrop,
            auth_data,
        )

        cache[cache_key] = comparables

    comparables = cache[cache_key]

    item_id = str(field(gift, "id", "") or "")

    prices = []

    for item in comparables:
        comparable_id = str(field(item, "id", "") or "")

        if comparable_id == item_id:
            continue

        price = safe_float(field(item, "price"), 0)

        if price > 0:
            prices.append(price)

    if len(prices) < 3:
        return {
            "reliable": False,
            "sample": len(prices),
            "resale": None,
            "gross": None,
            "net": None,
            "roi": None,
        }

    median_price = statistics.median(prices)

    # Используем медиану, а не самый дорогой лот.
    resale_price = median_price

    gross_profit = resale_price - purchase_price

    net_sale = resale_price * (1 - SELL_FEE_RATE)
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
    }


def analysis_text(analysis):
    if not analysis or not analysis.get("reliable"):
        count = (analysis or {}).get("sample", 0)

        return (
            "📊 <b>Анализ рынка</b>\n"
            "Недостаточно похожих лотов для надёжной оценки.\n"
            f"Сопоставимых предложений: {count}\n"
            "Цена перепродажи не определена."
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

    return (
        "📊 <b>Анализ перепродажи</b>\n"
        f"Оценка продажи: <b>{format_gram(resale)} GRAM</b>\n"
        f"Валовая прибыль: <b>{gross:+.2f} GRAM</b>\n"
        f"Расчётная прибыль: <b>{net:+.2f} GRAM</b>\n"
        f"Доходность: <b>{roi_text}</b>\n"
        f"Сравнено лотов: {sample}\n"
        f"{fee_note}\n\n"
        f"<b>{verdict}</b>"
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
                print("Telegram returned invalid JSON:", body)
                return False

            if not data.get("ok"):
                print("Telegram API error:", data)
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
        caption = message

        if len(caption) > 1000:
            caption = caption[:990] + "\n..."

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
            print("Telegram: фото отправлено.")
            return True

        print(
            "Не удалось отправить фото. "
            "Пробуем отправить текст."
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


async def save_finding(
    user_id,
    alert,
    gift,
    beauty_type,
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

    price = safe_float(field(gift, "price"), 0)

    name = readable_value(
        first_value(gift, ("name", "title"))
    ) or item_id

    collection_name = get_collection(gift, alert)
    number = get_number(gift)
    model = get_model(gift)
    backdrop = get_backdrop(gift)
    photo = get_image_url(gift)

    item_url = f"https://t.me/portals?startapp=gift_{item_id}"

    print("Gift:", name)
    print("Number:", number or "—")
    print("Model:", model or "—")
    print("Backdrop:", backdrop or "—")
    print("Photo:", "YES" if photo else "NO")

    try:
        analysis = await analyze_offer(
            gift,
            alert,
            auth_data,
            analysis_cache,
        )
    except Exception as error:
        print("Market analysis error:", repr(error))
        analysis = {
            "reliable": False,
            "sample": 0,
        }

    payload = {
        "user_id": str(user_id),
        "collection_name": collection_name,
        "item_id": item_id,
        "price_ton": price,
        "background": backdrop,
        "is_monochrome": bool(alert.get("is_monochrome")),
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
        print("Supabase не подтвердил сохранение:", item_id)
        return False

    number_text = (
        f"#{html.escape(str(number))}"
        if number is not None
        else "Не указан"
    )

    message = (
        "🎁 <b>NEXO | Найден NFT-подарок</b>\n\n"
        f"<b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Номер: <b>{number_text}</b>\n"
        f"Модель: {html.escape(str(model or '—'))}\n"
        f"Фон: {html.escape(str(backdrop or '—'))}\n\n"
        f"💰 Цена покупки: <b>{price:.2f} GRAM</b>\n\n"
        f"{analysis_text(analysis)}"
    )

    if beauty_type:
        message += (
            "\n\n"
            f"✨ Особенный номер: "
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

    print("Новая находка сохранена:", item_id)
    return True


# ============================================================
# MAIN
# ============================================================


async def save_finding(
    user_id,
    alert,
    gift,
    beauty_type,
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

    price = safe_float(field(gift, "price"), 0)

    name = readable_value(
        first_value(gift, ("name", "title"))
    ) or item_id

    collection_name = get_collection(gift, alert)
    number = get_number(gift)
    model = get_model(gift)
    backdrop = get_backdrop(gift)
    photo = get_image_url(gift)

    item_url = f"https://t.me/portals?startapp=gift_{item_id}"

    print("Gift:", name)
    print("Number:", number or "—")
    print("Model:", model or "—")
    print("Backdrop:", backdrop or "—")
    print("Photo:", "YES" if photo else "NO")

    try:
        analysis = await analyze_offer(
            gift,
            alert,
            auth_data,
            analysis_cache,
        )
    except Exception as error:
        print("Market analysis error:", repr(error))
        analysis = {
            "reliable": False,
            "sample": 0,
        }

    payload = {
        "user_id": str(user_id),
        "collection_name": collection_name,
        "item_id": item_id,
        "price_ton": price,
        "background": backdrop,
        "is_monochrome": bool(alert.get("is_monochrome")),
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
        print("Supabase не подтвердил сохранение:", item_id)
        return False

    number_text = (
        f"#{html.escape(str(number))}"
        if number is not None
        else "Не указан"
    )

    message = (
        "🎁 <b>NEXO | Найден NFT-подарок</b>\n\n"
        f"<b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Номер: <b>{number_text}</b>\n"
        f"Модель: {html.escape(str(model or '—'))}\n"
        f"Фон: {html.escape(str(backdrop or '—'))}\n\n"
        f"💰 Цена покупки: <b>{price:.2f} GRAM</b>\n\n"
        f"{analysis_text(analysis)}"
    )

    if beauty_type:
        message += (
            "\n\n"
            f"✨ Особенный номер: "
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

    print("Новая находка сохранена:", item_id)
    return True


# ============================================================
# MAIN
# ============================================================

async def main():
    print("\n======================================")
    print("NEXO NFT PORTAL MONITOR")
    print("======================================")

    try:
        version = importlib.metadata.version("faportalsmp")
    except Exception:
        version = "unknown"

    print("faportalsmp version:", version)
    print("Portal module:", getattr(portals, "__file__", "unknown"))

    print("Sell fee:", f"{SELL_FEE_RATE * 100:.1f}%")

    try:
        print("Search signature:", inspect.signature(portals.search))
    except Exception as error:
        print("Search signature unavailable:", repr(error))

    try:
        auth_data = await get_portal_token()
    except Exception as error:
        print("AUTH ERROR:", repr(error))
        return

    await refresh_collections(auth_data)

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

    for alert in alerts:
        owner_id = str(alert["user_id"])
        alert_id = alert["id"]

        is_once = bool(alert.get("is_once"))
        is_beauty = bool(alert.get("is_beauty"))

        min_price = safe_float(alert.get("min_price_ton"), 0)
        max_price = safe_float(alert.get("max_price_ton"), 999999)

        print(
            f"\n--- ALERT {alert_id} "
            f"user={owner_id} "
            f"collection={alert.get('collection_name')} "
            f"once={is_once} ---"
        )

        try:
            lots = await portal_search(alert, auth_data)
            print("Получено лотов:", len(lots))

            found_count = 0

            for gift in lots:
                item_id = field(gift, "id")

                if not item_id:
                    continue

                price = safe_float(field(gift, "price"), 0)

                if price < min_price or price > max_price:
                    continue

                beauty_type = None

                if is_beauty:
                    beauty_type = get_beauty(get_number(gift))

                    if not beauty_type:
                        continue

                saved = await save_finding(
                    owner_id,
                    alert,
                    gift,
                    beauty_type,
                    auth_data,
                    analysis_cache,
                )

                if saved:
                    found_count += 1

                await asyncio.sleep(0.3)

            print("Новых находок:", found_count)

            if is_once:
                (
                    supabase.table("user_alerts")
                    .update({"is_active": False})
                    .eq("id", alert_id)
                    .execute()
                )

                print("Одноразовый запрос завершён.")

        except Exception as error:
            print(
                f"[{owner_id}] Portal/search error:",
                repr(error),
            )

        await asyncio.sleep(0.5)

    print("\n========== MONITOR FINISHED ==========")


if __name__ == "__main__":
    asyncio.run(main())

                
