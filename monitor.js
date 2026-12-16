const { createClient } = require('@supabase/supabase-js');

const SUPABASE_URL = process.env.SUPABASE_URL;
const SUPABASE_KEY = process.env.SUPABASE_KEY;
const TG_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN;
const MRKT_BASE = process.env.MRKT_BASE || 'https://api.tgmrkt.io/api/v1';

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY);

const HEADERS = {
  'User-Agent': 'Mozilla/5.0',
  'Accept': 'application/json',
  'Origin': 'https://tgmrkt.io',
  'Referer': 'https://tgmrkt.io/'
};

function getBeauty(number) {
  if (number === null || number === undefined || isNaN(number)) return null;
  const n = Number(number);
  const s = String(n);
  if (n <= 100) return 'Elite';
  if (/^(.)\1+$/.test(s)) return 'Repdigit';
  if (s === s.split('').reverse().join('')) return 'Palindrome';
  if (n <= 1000) return 'Special';
  if (n % 1000 === 0 || n % 100 === 0) return 'Round';
  return null;
}

async function sendTelegramPhoto(chatId, photoUrl, caption, buyUrl) {
  const res = await fetch(`https://api.telegram.org/bot${TG_BOT_TOKEN}/sendPhoto`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      chat_id: chatId,
      photo: photoUrl,
      caption,
      parse_mode: 'HTML',
      reply_markup: { inline_keyboard: [[{ text: '🛒 Купить на MRKT', url: buyUrl }]] }
    })
  });
  if (!res.ok) console.log(`TG photo error ${chatId}:`, await res.text());
}

async function sendTelegramText(chatId, text, buyUrl) {
  const res = await fetch(`https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      chat_id: chatId,
      text,
      parse_mode: 'HTML',
      reply_markup: buyUrl ? { inline_keyboard: [[{ text: '🛒 Купить на MRKT', url: buyUrl }]] } : undefined
    })
  });
  if (!res.ok) console.log(`TG text error ${chatId}:`, await res.text());
}

async function fetchMrkt(alert) {
  const collection = alert.collection_name;
  const bg = alert.target_background;
  const minPrice = Number(alert.min_price_ton || 0);
  const maxPrice = Number(alert.max_price_ton || 999999);

  const params = new URLSearchParams({ count: '50', ordering: 'Price', lowToHigh: 'true' });
  if (collection && collection !== '__ALL__' && collection !== 'Любой') params.set('collectionNames', collection);
  if (bg) params.set('backdropNames', bg);
  if (minPrice > 0) params.set('minPrice', String(minPrice));
  if (maxPrice < 999999) params.set('maxPrice', String(maxPrice));

  const url = `${MRKT_BASE}/gifts/saling?${params.toString()}`;
  const res = await fetch(url, { headers: HEADERS });
  if (!res.ok) throw new Error(`MRKT ${res.status}: ${await res.text()}`);
  const data = await res.json();
  return data.items || (data.data && data.data.items) || [];
}

async function main() {
  const { data: alerts, error } = await supabase.from('user_alerts').select('*').eq('is_active', true);
  if (error) { console.error('Supabase error:', error.message); return; }
  if (!alerts || alerts.length === 0) { console.log('Нет активных запросов'); return; }

  console.log('Активных алертов:', alerts.length);

  for (const alert of alerts) {
    const ownerId = alert.user_id;
    const isBeauty = Boolean(alert.is_beauty);
    const isMono = Boolean(alert.is_monochrome);
    const minPrice = Number(alert.min_price_ton || 0);
    const maxPrice = Number(alert.max_price_ton || 999999);
    const isOnce = Boolean(alert.is_once);

    let items = [];
    let apiError = null;
    try { items = await fetchMrkt(alert); }
    catch (e) { apiError = e.message; console.log(`[${ownerId}] MRKT error:`, e.message); }

    let foundCount = 0;

    if (!apiError && items.length > 0) {
      console.log(`[${ownerId}] лотов получено: ${items.length}`);

      for (const gift of items) {
        const itemId = String(gift.id || gift.nftId || gift.address || '');
        if (!itemId) continue;

        const price = Number(gift.salePrice || gift.price || gift.sale_price_ton || 0);
        if (!price || price < minPrice || price > maxPrice) continue;

        const name = gift.name || gift.title || itemId;
        const collectionName = gift.collectionName || gift.collection || (alert.collection_name !== '__ALL__' ? alert.collection_name : 'Any');
        const backdrop = gift.backdropName || gift.backdrop || gift.background || null;

        let number = gift.number;
        if (number === undefined || number === null) {
          number = String(name).includes('#') ? parseInt(String(name).split('#').pop(), 10) : 0;
        }

        const beautyType = isBeauty ? getBeauty(number) : null;
        if (isBeauty && !beautyType) continue;

        if (isMono && alert.target_background) {
          if (!backdrop || backdrop.toLowerCase() !== alert.target_background.toLowerCase()) continue;
        }

        const { data: exists } = await supabase
          .from('findings')
          .select('id')
          .eq('user_id', ownerId)
          .eq('item_id', itemId);

        if (exists && exists.length > 0) continue;

        const imageUrl = gift.imageUrl || gift.iconUrl || gift.image || '';
        const itemUrl = gift.url || `https://t.me/mrkt/app?startapp=gift_${itemId}`;

        const row = {
          user_id: ownerId,
          collection_name: collectionName,
          item_id: itemId,
          price_ton: price,
          background: backdrop,
          is_monochrome: isMono,
          beauty_type: beautyType,
          item_address: itemUrl,
          image_url: imageUrl,
          item_url: itemUrl
        };

        const { error: insError } = await supabase.from('findings').insert(row);
        if (insError) { console.log('Insert findings error:', insError.message); continue; }

        foundCount++;

        const caption =
          `🎁 <b>${name}</b>\n` +
          `Коллекция: ${collectionName}\n` +
          `Цена: <b>${price.toFixed(2)} TON</b>\n` +
          `Фон: ${backdrop || '—'}` +
          (beautyType ? `\nТег: ${beautyType}` : '');

        if (imageUrl) await sendTelegramPhoto(ownerId, imageUrl, caption, itemUrl);
        else await sendTelegramText(ownerId, caption, itemUrl);
      }
    }

    // Если одноразовый запрос ничего не нашёл — пишем NOT_FOUND в findings
    if (isOnce && foundCount === 0) {
      console.log(`[${ownerId}] Подарок не найден (is_once)`);
      await supabase.from('findings').delete().eq('user_id', ownerId).eq('item_id', 'NOT_FOUND');
      await supabase.from('findings').insert({
        user_id: ownerId,
        collection_name: alert.collection_name || '__ALL__',
        item_id: 'NOT_FOUND',
        price_ton: 0,
        background: alert.target_background || null,
        is_monochrome: isMono,
        beauty_type: 'NOT_FOUND',
        item_address: null,
        image_url: '',
        item_url: null
      });
      await sendTelegramText(
        ownerId,
        `🔎 <b>Подарок не найден</b>\nПо запросу: ${alert.collection_name === '__ALL__' ? 'любой подарок' : alert.collection_name}\nБот проверил MRKT — подходящих лотов нет.`,
        null
      );
    }

    // Если нашёл и это одноразовый — убираем старую запись NOT_FOUND
    if (isOnce && foundCount > 0) {
      await supabase.from('findings').delete().eq('user_id', ownerId).eq('item_id', 'NOT_FOUND');
    }

    // Одноразовый запрос отключаем после обработки
    if (isOnce) {
      await supabase.from('user_alerts').update({ is_active: false }).eq('id', alert.id);
    }

    await new Promise(r => setTimeout(r, 1000));
  }
}

main().catch(e => { console.error('Fatal:', e); process.exit(1); });
