import os
import re
import asyncio
import inspect
import html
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

PORTAL_BASE_URL = "https://backend.portal-market.com"

PORTAL_ENDPOINTS = [
    "/api/collections?limit=100",
    "/api/market/collections?limit=100",
    "/api/gifts/collections?limit=100",
    "/api/nft/collections?limit=100",
    "/api/gifts?limit=5",
    "/api/market/gifts?limit=5",
    "/api/items?limit=5",
]

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


# ============================================================
# HELPERS
# ============================================================

def normalize_name(value):
    """Нормализация названий для сопоставления коллекций."""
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
    """Поддерживает как объекты библиотеки, так и словари."""
    if isinstance(obj, dict):
        return obj.get(field, default)

    return getattr(obj, field, default)


def extract_collections(data):
    """
    Ищет пары name/id в JSON-ответах Portal.
    Возвращает словарь: название коллекции -> ID.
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

        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return found


def resolve_collection_name(requested_name, collections):
    """
    Находит реальное название коллекции в collections_ids.
    Возвращает ключ словаря, а не предполагаемый ID.
    """
    if not requested_name:
        return ""

    requested = str(requested_name).strip()
    normalized = normalize_name(requested)

    alias = COLLECTION_ALIASES.get(normalized)
    if alias:
        normalized = normalize_name(alias)

    if not isinstance(collections, dict):
        return None

    for real_name in collections.keys():
        if normalize_name(real_name) == normalized:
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
    Сначала пробует обновить authData.
    Если credentials ещё не настроены или обновление не удалось,
    использует последний токен из Supabase.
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
                "⚠️ Не удалось обновить Portal authData: "
                f"{error}. Пробуем токен из БД."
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
# PORTAL COLLECTION DIAGNOSTICS
# ============================================================

async def probe_portal_api(auth_data):
    """
    Проверяет известные варианты API-эндпоинтов.
    Пытается извлечь пары название коллекции / ID.
    """

    print("\n========== PROBE PORTAL API ==========")

    headers = {
        "authorization": auth_data,
        "accept": "application/json",
        "user-agent": "Mozilla/5.0",
    }

    discovered = {}

    timeout = aiohttp.ClientTimeout(total=20)

    try:
        async with aiohttp.ClientSession(
            headers=headers,
            timeout=timeout,
        ) as session:

            for endpoint in PORTAL_ENDPOINTS:
                url = PORTAL_BASE_URL + endpoint

                try:
                    async with session.get(url) as response:
                        status = response.status
                        body = await response.text()

                        print(f"\nGET {endpoint}")
                        print(f"HTTP status: {status}")

                        if status != 200:
                            print(f"Ответ: {body[:300]}")
                            continue

                        try:
                            data = await response.json(
                                content_type=None
                            )
                        except Exception:
                            print(
                                "Ответ не является JSON: "
                                f"{body[:300]}"
                            )
                            continue

                        extracted = extract_collections(data)

                        print(
                            "Найдено пар коллекция/ID: "
                            f"{len(extracted)}"
                        )

                        for name, collection_id in extracted.items():
                            discovered[name] = collection_id
                            print(
                                f"  {name} -> {collection_id}"
                            )

                except Exception as error:
                    print(f"Ошибка запроса: {error}")

    except Exception as error:
        print(f"Ошибка подключения к Portal: {error}")

    # Обновляем словарь библиотеки в памяти текущего запуска.
    current = getattr(portals, "collections_ids", None)

    print("\n========== LIBRARY COLLECTIONS ==========")
    print("collections_ids type:", type(current))

    if isinstance(current, dict):
        print("Коллекций до обновления:", len(current))

        for name, collection_id in discovered.items():
            current[name] = collection_id

        print("Коллекций после обновления:", len(current))

        for requested in [
            "Myth Mask",
            "Мифическая маска",
            "Chill Flame",
            "Berry Box",
        ]:
            resolved = resolve_collection_name(
                requested,
                current,
            )

            print(
                f"{requested}: "
                f"{resolved if resolved else 'NOT FOUND'}"
            )

        print("\nПервые 40 ключей collections_ids:")

        for name in list(current.keys())[:40]:
            print(" -", name)

    else:
        print(
            "В модуле нет collections_ids в виде словаря. "
            "Нужно изучить API установленной версии."
        )

    print("========== END PROBE ==========\n")

    return discovered


# ============================================================
# PORTAL SEARCH
# ============================================================

async def portal_search(alert, auth_data):
    collection = alert.get("collection_name") or ""
    background = alert.get("target_background") or ""

    min_price = float(alert.get("min_price_ton") or 0)
    max_price = float(alert.get("max_price_ton") or 999999)

    collections = getattr(portals, "collections_ids", None)

    gift_name = ""

    if collection not in ("", "__ALL__", "Любой"):
        resolved = resolve_collection_name(
            collection,
            collections,
        )

        if not resolved:
            available = (
                list(collections.keys())[:30]
                if isinstance(collections, dict)
                else []
            )

            raise RuntimeError(
                f"Коллекция {collection!r} не найдена "
                "в collections_ids. "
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
    """
    Проверяет, сохранялся ли этот NFT ранее для пользователя.
    """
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
    print("Version:", getattr(portals, "__version__", "unknown"))

    print("\nSearch signature:")

    try:
        print(inspect.signature(portals.search))
    except Exception as error:
        print("Не удалось получить signature:", error)

    collections = getattr(portals, "collections_ids", None)

    print("\ncollections_ids type:", type(collections))

    if isinstance(collections, dict):
        print("collections_ids count:", len(collections))

        for name in [
            "Myth Mask",
            "Мифическая маска",
            "Chill Flame",
            "Berry Box",
        ]:
            print(
                f"{name}: "
                f"{resolve_collection_name(name, collections) or 'NOT FOUND'}"
            )
    else:
        print("collections_ids не является словарём")

    print("========== END CHECK ==========\n")

    try:
        auth_data = await get_portal_token()
    except Exception as error:
        print(f"❌ Ошибка получения Portal authData: {error}")
        return

    # Пробуем получить актуальные коллекции.
    await probe_portal_api(auth_data)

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

                # Фильтр монохромности требует отдельного
                # подтверждения структуры объектов Portal.
                saved = await save_finding(
                    owner_id,
                    alert,
                    gift,
                    beauty_type,
                )

                if saved:
                    found_count += 1

            print(
                f"[{owner_id}] новых находок: {found_count}"
            )

            # Одноразовый запрос выключаем только после
            # успешного завершения вызова поиска.
            if is_once:
                (
                    supabase.table("user_alerts")
                    .update({"is_active": False})
                    .eq("id", alert["id"])
                    .execute()
                )

                print(
                    f"[{owner_id}] Одноразовый запрос завершён"
                )

        except Exception as error:
            print(
                f"[{owner_id}] Portal API error: {error}"
            )

        await asyncio.sleep(0.5)

    print("\n========== MONITOR FINISHED ==========")


if __name__ == "__main__":
    asyncio.run(main())
