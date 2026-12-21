import os
import json
from supabase import create_client, Client
from curl_cffi import requests

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise SystemExit("SUPABASE_URL and SUPABASE_KEY must be set")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# Читаем последний initData из таблицы mrkt_tokens
res = supabase.table("mrkt_tokens").select("id, token").order("created_at", desc=True).limit(1).execute()
if not res.data:
    raise SystemExit("No initData found in mrkt_tokens")

row = res.data[0]
init_data = row["token"]
row_id = row["id"]

print(f"Loaded initData (len={len(init_data)})")

# Обмениваем initData на JWT через curl_cffi (имитация Chrome)
url = "https://api.tgmrkt.io/api/v1/auth"
headers = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://cdn.tgmrkt.io",
    "Referer": "https://cdn.tgmrkt.io/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}
payload = {"data": init_data}

try:
    r = requests.post(url, json=payload, headers=headers, impersonate="chrome120", timeout=30)
    print(f"HTTP status: {r.status_code}")
    print(f"Response preview: {r.text[:300]}")
    r.raise_for_status()
    data = r.json()
    token = data.get("token") or data.get("accessToken") or (data.get("data") or {}).get("token")
    if not token:
        raise ValueError("No token in response")
    print(f"Got JWT token (len={len(token)})")
except Exception as e:
    raise SystemExit(f"Failed to get token: {e}")

# Сохраняем JWT в Supabase, заменяя initData
supabase.table("mrkt_tokens").update({"token": token}).eq("id", row_id).execute()
print("JWT token saved to Supabase")
