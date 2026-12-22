import os
import asyncio
import aiohttp
from supabase import create_client, Client

try:
    import aportalsmp as portals
except ImportError:
    import portalsmp as portals

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
TG_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

def get_beauty(number):
    if number is None:
        return None
    try:
        n = int(number)
    except Exception:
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

async def send_telegram_message(chat_id, text, url=None):
    api = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML"
    }
    if url:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": "🛒 Открыть Portal", "url": url}]]
        }
    async with aiohttp.ClientSession() as session:
        async with session.post(api, json=payload) as resp:
            if resp.status != 200:
                print(f"TG error {chat_id}: {await resp.text()}")

async def portal_search(alert, auth_data):
    collection = alert.get("collection_name") or ""
    bg = alert.get("target_background") or ""
    min_price = float(alert.get("min_price_ton") or 0)
    max_price = float(alert.get("max_price_ton") or 999999)

    kwargs = {
        "gift_name": "" if collection in ("__ALL__", "Любой") else collection,
        "min_price": min_price,
        "max_price": max_price,
        "limit": 20,
        "authData": auth_data
    }
    if bg:
        kwargs["backdrop"] = [bg]

    if hasattr(portals, "search"):
        return await portals.search(**kwargs)
    if hasattr(portals, "search_gifts"):
        return await portals.search_gifts(**kwargs)
    raise RuntimeError("В установленной библиотеке portals нет метода search/search_gifts")

async def main():
    res = supabase.table("portal_tokens").select("token").order("created_at", desc=True).limit(1).execute()
    if not res.data:
        print("❌ Нет токена Portal в portal_tokens")
        return
    auth_data = res.data[0]["token"]
    print(f"Portal token loaded (len={len(auth_data)})")

    alerts_res = supabase.table("user_alerts").select("*").eq("is_active", True).execute()
    if not alerts_res.data:
        print("Нет активных запросов")
        return

    print(f"Активных алертов: {len(alerts_res.data)}")

    for alert in alerts_res.data:
        owner_id = str(alert["user_id"])
        is_once = bool(alert.get("is_once"))
        is_beauty = bool(alert.get("is_beauty"))
        min_price = float(alert.get("min_price_ton") or 0)
        max_price = float(alert.get("max_price_ton") or 999999)

        print(f"\n--- ALERT {alert['id']} user={owner_id} col={alert['collection_name']} once={is_once} ---")

        try:
            lots = await portal_search(alert, auth_data)
        except Exception as e:
            print(f"[{owner_id}] Portal API error: {e}")
            continue

        print(f"[{owner_id}] лотов получено: {len(lots or [])}")
        found_count = 0

        for gift in (lots or []):
            item_id = str(getattr(gift, "id", "") or "")
            if not item_id:
                continue

            price = float(getattr(gift, "price", 0) or 0)
            if price < min_price or price > max_price:
                continue

            name = getattr(gift, "name", None) or item_id
            collection_name = getattr(gift, "collection_name", None) or alert.get("collection_name") or "Any"
            backdrop = getattr(gift, "backdrop", None) or alert.get("target_background")
            number = getattr(gift, "number", None)

            beauty_type = get_beauty(number) if is_beauty else None
            if is_beauty and not beauty_type:
                continue

            dup = supabase.table("findings").select("id").eq("user_id", owner_id).eq("item_id", item_id).execute()
            if dup.data:
                continue

            photo = getattr(gift, "photo_url", "") or getattr(gift, "image_url", "") or ""
            item_url = f"https://t.me/portals?startapp=gift_{item_id}"

            supabase.table("findings").insert({
                "user_id": owner_id,
                "collection_name": collection_name,
                "item_id": item_id,
                "price_ton": price,
                "background": backdrop,
                "is_monochrome": bool(alert.get("is_monochrome")),
                "beauty_type": beauty_type,
                "item_address": item_url,
                "image_url": photo,
                "item_url": item_url
            }).execute()

            found_count += 1
            caption = (
                f"🎁 <b>{name}</b>\n"
                f"Коллекция: {collection_name}\n"
                f"Цена: <b>{price:.2f} GRAM</b>\n"
                f"Фон: {backdrop or '—'}"
            )
            await send_telegram_message(owner_id, caption, item_url)

        if is_once and found_count == 0:
            print(f"[{owner_id}] Подарок не найден (is_once) → отключаем алерт")
            supabase.table("user_alerts").update({"is_active": False}).eq("id", alert["id"]).execute()
        elif is_once and found_count > 0:
            print(f"[{owner_id}] Найдено {found_count}, отключаем is_once")
            supabase.table("user_alerts").update({"is_active": False}).eq("id", alert["id"]).execute()

        await asyncio.sleep(0.5)

if __name__ == "__main__":
    asyncio.run(main())
