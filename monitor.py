
import os
import re
import html
import asyncio
import inspect
import importlib
import importlib.metadata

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


def extract_collection_mapping(data):
    """
    Извлекает название и ID коллекции из разных
    возможных структур ответа Portal.
    """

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
    """
    Ищет настоящий словарь collections_ids
    во внутреннем модуле установленной библиотеки.
    """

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

        if isinstance(data, list):
            print("Collections received:", len(data))
            for item in data[:10]:
                print(to_dict(item) or str(item))

        elif isinstance(data, dict):
            print("Collections response:", str(data)[:5000])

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

    min_price = float(alert.get("min_price_ton") or 0)
    max_price = float(alert.get("max_price_ton") or 999999)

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
# TELEGRAM
# ============================================================

async def send_telegram(chat_id, message, item_url=None):
    url = (
        f"https://api.telegram.org/"
        f"bot{TG_BOT_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
    }

    if item_url:
        payload["reply_markup"] = {
            "inline_keyboard": [[
                {
                    "text": "🛒 Открыть Portal",
                    "url": item_url,
                }
            ]]
        }

    try:
        timeout = aiohttp.ClientTimeout(total=20)

        async with aiohttp.ClientSession(
            timeout=timeout
        ) as session:
            async with session.post(
                url,
                json=payload
            ) as response:
                if response.status != 200:
                    print(
                        "Telegram error:",
                        response.status,
                        await response.text()
                    )

    except Exception as error:
        print("Telegram connection error:", repr(error))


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


async def save_finding(user_id, alert, gift, beauty_type):
    item_id = str(field(gift, "id", "") or "")

    if not item_id:
        print("Пропущен лот без ID.")
        return False

    if await finding_exists(user_id, item_id):
        print("Дубликат:", item_id)
        return False

    price = float(field(gift, "price", 0) or 0)

    name = field(gift, "name") or item_id

    collection_name = (
        field(gift, "collection_name")
        or alert.get("collection_name")
        or "Any"
    )

    backdrop = (
        field(gift, "backdrop")
        or alert.get("target_background")
    )

    photo = field(gift, "photo_url", "") or ""

    item_url = (
        f"https://t.me/portals?startapp=gift_{item_id}"
    )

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

    message = (
        f"🎁 <b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Цена: <b>{price:.2f} GRAM</b>\n"
        f"Фон: {html.escape(str(backdrop or '—'))}"
    )

    await send_telegram(user_id, message, item_url)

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

    for alert in alerts:
        owner_id = str(alert["user_id"])
        alert_id = alert["id"]

        is_once = bool(alert.get("is_once"))
        is_beauty = bool(alert.get("is_beauty"))

        min_price = float(alert.get("min_price_ton") or 0)
        max_price = float(alert.get("max_price_ton") or 999999)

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

                try:
                    price = float(field(gift, "price", 0) or 0)
                except (ValueError, TypeError):
                    continue

                if price < min_price or price > max_price:
                    continue

                beauty_type = None

                if is_beauty:
                    beauty_type = get_beauty(
                        field(gift, "number")
                    )

                    if not beauty_type:
                        continue

                saved = await save_finding(
                    owner_id,
                    alert,
                    gift,
                    beauty_type,
                )

                if saved:
                    found_count += 1

            print("Новых находок:", found_count)

            # Выключаем разовый запрос только после того,
            # как Portal search завершился без ошибки.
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
                repr(error)
            )

        await asyncio.sleep(0.5)

    print("\n========== MONITOR FINISHED ==========")


if __name__ == "__main__":
    asyncio.run(main())
