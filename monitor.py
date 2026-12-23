
import os
import re
import asyncio
import inspect
import html
import importlib
import importlib.metadata
import aiohttp

from supabase import create_client, Client

import aportalsmp as portals
from aportalsmp import update_auth


# ============================================================
# CONFIGURATION
# ============================================================

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
TG_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

TG_API_ID = os.environ.get("TG_API_ID")
TG_API_HASH = os.environ.get("TG_API_HASH")
TG_SESSION_STRING = os.environ.get("TG_SESSION_STRING")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


# ============================================================
# HELPERS
# ============================================================

def normalize_name(value):
    if value is None:
        return ""

    value = str(value).strip().lower()
    value = value.replace("ё", "е")
    value = re.sub(r"[\s_\-]+", " ", value)
    value = re.sub(r"[^\w ]", "", value)

    return value.strip()


COLLECTION_ALIASES = {
    "мифическая маска": "myth mask",
    "миф маска": "myth mask",
    "mythical mask": "myth mask",
    "chill flame": "chill flame",
    "berry box": "berry box",
}


def get_beauty(number):
    if number is None:
        return None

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


def get_field(obj, field, default=None):
    if isinstance(obj, dict):
        return obj.get(field, default)

    return getattr(obj, field, default)


def object_to_dict(obj):
    if isinstance(obj, dict):
        return obj

    if hasattr(obj, "toDict"):
        try:
            result = obj.toDict()
            if isinstance(result, dict):
                return result
        except Exception:
            pass

    if hasattr(obj, "model_dump"):
        try:
            result = obj.model_dump()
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


def extract_collections(data):
    """
    Рекурсивно извлекает пары название коллекции / ID
    из ответа официального API Portal.
    """

    found = {}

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
                found[str(name).strip()] = collection_id

            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)

                elif not isinstance(value, (str, int, float, bool, type(None))):
                    converted = object_to_dict(value)
                    if converted:
                        walk(converted)

        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    walk(item)
                else:
                    converted = object_to_dict(item)
                    if converted:
                        walk(converted)

        else:
            converted = object_to_dict(node)
            if converted:
                walk(converted)

    walk(data)
    return found


def resolve_collection_name(requested_name, collections):
    if not requested_name:
        return ""

    requested = normalize_name(requested_name)
    alias = COLLECTION_ALIASES.get(requested)

    if alias:
        requested = normalize_name(alias)

    if not isinstance(collections, dict):
        return None

    for real_name in collections.keys():
        if normalize_name(real_name) == requested:
            return real_name

    return None


# ============================================================
# TELEGRAM
# ============================================================

async def send_telegram_message(chat_id, message, url=None):
    api = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"

    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
    }

    if url:
        payload["reply_markup"] = {
            "inline_keyboard": [
                [
                    {
                        "text": "🛒 Открыть Portal",
                        "url": url,
                    }
                ]
            ]
        }

    try:
        timeout = aiohttp.ClientTimeout(total=20)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api, json=payload) as response:
                if response.status != 200:
                    print(
                        f"Telegram error {chat_id}: "
                        f"{response.status} {await response.text()}"
                    )

    except Exception as error:
        print(f"Telegram connection error: {error}")


# ============================================================
# PORTAL AUTH
# ============================================================

async def get_portal_token():
    """
    Сначала пробует обновить authData через Telegram session.
    Если не получается — использует токен из Supabase.
    """

    if TG_API_ID and TG_API_HASH and TG_SESSION_STRING:
        try:
            print("Обновляем Portal authData через update_auth()...")

            result = update_auth(
                api_id=int(TG_API_ID),
                api_hash=TG_API_HASH,
                session_string=TG_SESSION_STRING,
                session_name="portal_session",
            )

            if inspect.isawaitable(result):
                auth_data = await result
            else:
                auth_data = result

            if not auth_data:
                raise RuntimeError("update_auth вернул пустой токен")

            supabase.table("portal_tokens").insert(
                {"token": auth_data}
            ).execute()

            print(
                f"Portal authData обновлён "
                f"(длина: {len(auth_data)})"
            )

            return auth_data

        except Exception as error:
            print(
                "Не удалось обновить Portal authData: "
                f"{error}. Используем токен из БД."
            )
    else:
        print(
            "TG_API_ID / TG_API_HASH / TG_SESSION_STRING "
            "не настроены. Используем токен из Supabase."
        )

    result = (
        supabase.table("portal_tokens")
        .select("token")
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )

    if not result.data:
        raise RuntimeError(
            "Нет Portal authData в таблице portal_tokens"
        )

    auth_data = result.data[0].get("token")

    if not auth_data:
        raise RuntimeError("В portal_tokens найден пустой токен")

    print(f"Portal token loaded from DB (len={len(auth_data)})")

    return auth_data


# ============================================================
# OFFICIAL PORTAL COLLECTIONS API
# ============================================================

def get_internal_collection_dicts():
    """
    Ищет словари коллекций во внутреннем модуле библиотеки.
    Не предполагает, что collections_ids находится в root module.
    """

    dictionaries = []

    try:
        module = importlib.import_module(
            "aportalsmp.utils.collections_ids"
        )

        print("Internal collections module:", module.__file__)

        for name, value in vars(module).items():
            if isinstance(value, dict):
                dictionaries.append((name, value))

    except Exception as error:
        print(
            "Не удалось импортировать "
            "aportalsmp.utils.collections_ids:",
            repr(error),
        )

    return dictionaries


def get_internal_collections():
    """
    Возвращает наиболее подходящий внутренний словарь.
    """

    dictionaries = get_internal_collection_dicts()

    if not dictionaries:
        return None

    preferred_names = (
        "collections_ids",
        "COLLECTIONS_IDS",
        "collections",
        "COLLECTIONS",
    )

    for preferred in preferred_names:
        for name, value in dictionaries:
            if name == preferred:
                return value

    # Если название переменной неизвестно,
    # выбираем самый большой словарь.
    dictionaries.sort(
        key=lambda item: len(item[1]),
        reverse=True,
    )

    return dictionaries[0][1]


async def get_official_collections(auth_data):
    """
    Вызывает официальный метод portals.collections().
    Возвращает исходный ответ API.
    """

    collections_func = getattr(portals, "collections", None)

    if not callable(collections_func):
        raise RuntimeError(
            "В установленной библиотеке отсутствует "
            "функция portals.collections()"
        )

    print("Вызываем portals.collections(limit=100, authData=...)")

    result = collections_func(
        limit=100,
        authData=auth_data,
    )

    if inspect.isawaitable(result):
        result = await result

    return result


async def refresh_portal_collections(auth_data):
    """
    Загружает коллекции официальным методом и пытается
    обновить внутренний словарь библиотеки в памяти.
    """

    print("\n========== OFFICIAL COLLECTIONS API ==========")

    try:
        data = await get_official_collections(auth_data)

    except Exception as error:
        print("Ошибка portals.collections():", repr(error))
        data = None

    if data is None:
        print("Официальный API не вернул данные.")
        discovered = {}
    else:
        print("Response type:", type(data))

        if isinstance(data, list):
            print("Количество элементов:", len(data))

            for item in data[:30]:
                converted = object_to_dict(item)
                print(converted if converted is not None else str(item))

        elif isinstance(data, dict):
            print("Ответ API:")
            print(str(data)[:15000])

        else:
            print("Ответ API:")
            print(str(data)[:15000])

        discovered = extract_collections(data)

    print("\nКоллекций извлечено из API:", len(discovered))

    for name, collection_id in list(discovered.items())[:50]:
        print(f"  {name} -> {collection_id}")

    print("\n========== INTERNAL COLLECTIONS MODULE ==========")

    internal_dicts = get_internal_collection_dicts()

    if not internal_dicts:
        print("Внутренние словари не найдены.")
    else:
        for name, dictionary in internal_dicts:
            print(f"\nDictionary: {name}")
            print("Count:", len(dictionary))

            for key, value in list(dictionary.items())[:40]:
                print(f"  {key}: {value}")

    internal = get_internal_collections()

    print("\n========== UPDATE COLLECTIONS ==========")

    if isinstance(internal, dict):
        print("Внутренний словарь найден.")
        print("До обновления:", len(internal))

        if discovered:
            added = 0

            for name, collection_id in discovered.items():
                if name not in internal:
                    added += 1

                internal[name] = collection_id

            print("Новых/обновлённых записей:", added)
        else:
            print(
                "Нечего добавлять: официальный API "
                "не вернул распознанных пар название/ID."
            )

        print("После обновления:", len(internal))

        for requested in [
            "Myth Mask",
            "Мифическая маска",
            "Chill Flame",
            "Berry Box",
        ]:
            resolved = resolve_collection_name(
                requested,
                internal,
            )

            print(
                f"{requested}: "
                f"{resolved if resolved else 'NOT FOUND'}"
            )

    else:
        print("Внутренний словарь коллекций не найден.")

    print("========== END COLLECTION DIAGNOSTICS ==========\n")

    return internal


# ============================================================
# PORTAL SEARCH
# ============================================================

async def portal_search(alert, auth_data):
    collection = alert.get("collection_name") or ""
    background = alert.get("target_background") or ""

    min_price = float(alert.get("min_price_ton") or 0)
    max_price = float(alert.get("max_price_ton") or 999999)

    collections = get_internal_collections()

    gift_name = ""

    if collection not in ("", "__ALL__", "Любой"):
        resolved = resolve_collection_name(
            collection,
            collections,
        )

        if not resolved:
            available = (
                list(collections.keys())[:50]
                if isinstance(collections, dict)
                else []
            )

            raise RuntimeError(
                f"Коллекция {collection!r} не найдена "
                "во внутреннем словаре aportalsmp. "
                f"Доступные коллекции: {available}"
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

    print("Portal search parameters:")
    print("gift_name:", gift_name or "ALL")
    print("min_price:", min_price)
    print("max_price:", max_price)
    print("backdrop:", background or "ALL")

    result = portals.search(**kwargs)

    if inspect.isawaitable(result):
        result = await result

    return result or []


# ============================================================
# FINDINGS
# ============================================================

async def finding_exists(user_id, item_id):
    result = (
        supabase.table("findings")
        .select("id")
        .eq("user_id", str(user_id))
        .eq("item_id", str(item_id))
        .limit(1)
        .execute()
    )

    return bool(result.data)


async def save_finding(
    user_id,
    alert,
    gift,
    beauty_type,
):
    item_id = str(get_field(gift, "id", "") or "")

    if not item_id:
        return False

    if await finding_exists(user_id, item_id):
        print(f"Дубликат пропущен: {item_id}")
        return False

    price = float(get_field(gift, "price", 0) or 0)

    name = (
        get_field(gift, "name")
        or item_id
    )

    collection_name = (
        get_field(gift, "collection_name")
        or alert.get("collection_name")
        or "Any"
    )

    backdrop = (
        get_field(gift, "backdrop")
        or alert.get("target_background")
    )

    photo = (
        get_field(gift, "photo_url", "")
        or ""
    )

    item_url = (
        f"https://t.me/portals?startapp=gift_{item_id}"
    )

    payload = {
        "user_id": str(user_id),
        "collection_name": collection_name,
        "item_id": item_id,
        "price_ton": price,
        "background": backdrop,
        "is_monochrome": bool(
            alert.get("is_monochrome")
        ),
        "beauty_type": beauty_type,
        "item_address": item_url,
        "image_url": photo,
        "item_url": item_url,
    }

    result = (
        supabase.table("findings")
        .insert(payload)
        .execute()
    )

    if not result.data:
        print(f"Не удалось подтвердить сохранение {item_id}")
        return False

    caption = (
        f"🎁 <b>{html.escape(str(name))}</b>\n"
        f"Коллекция: {html.escape(str(collection_name))}\n"
        f"Цена: <b>{price:.2f} GRAM</b>\n"
        f"Фон: {html.escape(str(backdrop or '—'))}"
    )

    await send_telegram_message(
        user_id,
        caption,
        item_url,
    )

    print(f"Новая находка сохранена: {item_id}")

    return True


# ============================================================
# MAIN
# ============================================================

async def main():
    print("\n======================================")
    print("NEXO NFT PORTAL MONITOR")
    print("======================================")

    print("\n========== CHECK aportalsmp ==========")
    print("Module file:", getattr(portals, "__file__", "unknown"))

    try:
        version = importlib.metadata.version("faportalsmp")
    except Exception:
        version = "unknown"

    print("Installed package version:", version)

    print("\nSearch signature:")

    try:
        print(inspect.signature(portals.search))
    except Exception as error:
        print("Не удалось получить signature:", error)

    collections_func = getattr(portals, "collections", None)

    print("\nCollections function:", callable(collections_func))

    if callable(collections_func):
        try:
            print(
                "Collections signature:",
                inspect.signature(collections_func),
            )
        except Exception:
            pass

    print("========== END CHECK ==========\n")

    try:
        auth_data = await get_portal_token()

    except Exception as error:
        print(f"Ошибка получения Portal authData: {error}")
        return

    # Получаем актуальные коллекции через официальный метод.
    await refresh_portal_collections(auth_data)

    alerts_result = (
        supabase.table("user_alerts")
        .select("*")
        .eq("is_active", True)
        .execute()
    )

    alerts = alerts_result.data or []

    if not alerts:
        print("Нет активных запросов")
        return

    print(f"\nАктивных алертов: {len(alerts)}")

    for alert in alerts:
        owner_id = str(alert["user_id"])
        is_once = bool(alert.get("is_once"))
        is_beauty = bool(alert.get("is_beauty"))

        min_price = float(
            alert.get("min_price_ton") or 0
        )

        max_price = float(
            alert.get("max_price_ton") or 999999
        )

        print(
            f"\n--- ALERT {alert['id']} "
            f"user={owner_id} "
            f"col={alert.get('collection_name')} "
            f"once={is_once} ---"
        )

        try:
            lots = await portal_search(alert, auth_data)

            print(
                f"[{owner_id}] лотов получено: "
                f"{len(lots or [])}"
            )

            found_count = 0

            for gift in lots or []:
                item_id = str(
                    get_field(gift, "id", "") or ""
                )

                if not item_id:
                    continue

                price = float(
                    get_field(gift, "price", 0) or 0
                )

                if price < min_price or price > max_price:
                    continue

                number = get_field(gift, "number")

                beauty_type = (
                    get_beauty(number)
                    if is_beauty
                    else None
                )

                if is_beauty and not beauty_type:
                    continue

                saved = await save_finding(
                    owner_id,
                    alert,
                    gift,
                    beauty_type,
                )

                if saved:
                    found_count += 1

            print(
                f"[{owner_id}] новы
