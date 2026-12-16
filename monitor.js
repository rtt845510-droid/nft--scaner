import os
import json
import time
import requests
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
TG_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

MRKT_BASE = os.environ.get("MRKT_BASE", "https://api.tgmrkt.io/api/v1")
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
    "Origin": "https://tgmrkt.io",
    "Referer": "https://tgmrkt.io/",
}

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


def get_beauty(number: int):
    if number is None:
        return None
    s = str(number)
    if number <= 100:
        return "Elite"
    if len(set(s)) == 1:
        return "Repdigit"
    if s == s[::-1]:
        return "Palindrome"
    if number <= 1000:
        return "Special"
    if number % 1000 == 0 or number % 100 == 0:
        return "Round"
    return None


def send_telegram_photo(chat_id, photo_url, caption, buy_url):
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto"
    payload = {
        "chat_id": chat_id,
        "photo": photo_url,
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{"text": "🛒 Купить на MRKT", "url": buy_url}]]
        }),
    }
    r = requests.post(url, data=payload, timeout=30)
    if r.status_code != 200:
        print(f"TG sendPhoto error for {chat_id}: {r.text}")


def send_telegram_text(chat_id, text, buy_url):
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{"text": "🛒 Купить на MRKT", "url": buy_url}]]
        }),
    }
    r = requests.post(url, data=payload, timeout=30)
    if r.status_code != 200:
        print(f"TG sendMessage error for {chat_id}: {r.text}")


def fetch_mrkt(alert):
    collection = alert.get("collection_name")
    bg = alert.get("target_background")
    min_price = float(alert.get("min_price_ton") or 0)
    max_price = float(alert.get("max_price_ton") or 999999)

    params = {
        "count": 50,
        "ordering": "Price",
        "lowToHigh": "true",
    }
    if collection and collection != "__ALL__":
        params["collectionNames"] = collection
    if bg:
        params["backdropNames"] = bg
    if min_price > 0:
        params["minPrice"] = min_price
    if max_price < 999999:
        params["maxPrice"] = max_price

    url = f"{MRKT_BASE}/gifts/saling"
    r = requests.get(url, params=params, headers=HEADERS, timeout=30)
    r.raise_for_status()
    data = r.json()
    return data.get("items") or (data.get("data") or {}).get("items") or []


def main():
    alerts = supabase.table("user_alerts").select("*").eq("is_active", True).execute().data
    if not alerts:
        print("Нет активных запросов")
        return

    print(f"Активных алертов: {len(alerts)}")

    for alert in alerts:
        # ВАЖНО: user_id берём ИЗ САМОГО АЛЕРТА — каждый получит только своё
        owner_id = alert["user_id"]
        is_beauty = bool(alert.get("is_beauty"))
        is_mono = bool(alert.get("is_monochrome"))
        min_price = float(alert.get("min_price_ton") or 0)
        max_price = float(alert.get("max_price_ton") or 999999)

        try:
            items = fetch_mrkt(alert)
        except Exception as e:
            print(f"[{owner_id}] MRKT error: {e}")
            continue

        print(f"[{owner_id}] лотов получено: {len(items)}")

        for gift in items:
            item_id = str(gift.get("id") or gift.get("nftId") or gift.get("address") or "")
            if not item_id:
                continue

            price = float(
                gift.get("salePrice")
                or gift.get("price")
                or gift.get("sale_price_ton")
                or 0
            )
            if price <= 0 or price < min_price or price > max_price:
                continue

            name = gift.get("name") or gift.get("title") or item_id
            collection_name = (
                gift.get("collectionName")
                or gift.get("collection")
                or (alert["collection_name"] if alert["collection_name"] != "__ALL__" else "Any")
            )
            backdrop = gift.get("backdropName") or gift.get("backdrop") or gift.get("background")

            number = gift.get("number")
            if number is None and "#" in str(name):
                try:
                    number = int(str(name).split("#")[-1])
                except Exception:
                    number = 0

            beauty_type = get_beauty(int(number or 0)) if is_beauty else None
            if is_beauty and not beauty_type:
                continue

            # защита от дублей: если уже отправляли этот лот этому юзеру — пропускаем
            exists = (
                supabase.table("findings")
                .select("id")
                .eq("user_id", owner_id)
                .eq("item_id", item_id)
                .execute()
                .data
            )
            if exists:
                continue

            image_url = gift.get("imageUrl") or gift.get("iconUrl") or gift.get("image") or ""
            item_url = gift.get("url") or f"https://t.me/mrkt/app?startapp=gift_{item_id}"

            row = {
                "user_id": owner_id,
                "collection_name": collection_name,
                "item_id": item_id,
                "price_ton": price,
                "background": backdrop,
                "is_monochrome": is_mono,
                "beauty_type": beauty_type,
                "item_address": item_url,
                "image_url": image_url,
                "item_url": item_url,
            }
            supabase.table("findings").insert(row).execute()

            caption = (
                f"🎁 <b>{name}</b>\n"
                f"Коллекция: {collection_name}\n"
                f"Цена: <b>{price:.2f} TON</b>\n"
                f"Фон: {backdrop or '—'}"
                + (f"\nТег: {beauty_type}" if beauty_type else "")
            )

            if image_url:
                send_telegram_photo(owner_id, image_url, caption, item_url)
            else:
                send_telegram_text(owner_id, caption, item_url)

        time.sleep(1)


if __name__ == "__main__":
    main()
