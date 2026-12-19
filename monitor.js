const { createClient } = require('@supabase/supabase-js');

const SUPABASE_URL = process.env.SUPABASE_URL || '';
const SUPABASE_KEY = process.env.SUPABASE_KEY || '';
const TG_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN || '';
const MRKT_TOKEN_ENV = process.env.MRKT_TOKEN || '';
const MRKT_BASE = (process.env.MRKT_BASE || 'https://api.tgmrkt.io/api/v1').replace(/\/+$/, '');

console.log('=== START MONITOR (NO INITDATA MODE) ===');
console.log('SUPABASE_URL set:', Boolean(SUPABASE_URL));
console.log('SUPABASE_KEY set:', Boolean(SUPABASE_KEY), '| len:', SUPABASE_KEY.length);
console.log('TELEGRAM_BOT_TOKEN set:', Boolean(TG_BOT_TOKEN), '| len:', TG_BOT_TOKEN.length);
console.log('MRKT_TOKEN env set:', Boolean(MRKT_TOKEN_ENV), '| len:', MRKT_TOKEN_ENV.length);
console.log('MRKT_BASE:', MRKT_BASE);

if (!SUPABASE_URL || !SUPABASE_KEY || !TG_BOT_TOKEN) {
  console.error('❌ Не заданы SUPABASE_URL / SUPABASE_KEY / TELEGRAM_BOT_TOKEN');
  process.exit(1);
}

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: { persistSession: false, autoRefreshToken: false }
});

let cachedToken = MRKT_TOKEN_ENV || null;

async function getMrktToken() {
  if (cachedToken) return cachedToken;
  try {
    const { data, error } = await supabase
      .from('mrkt_tokens')
      .select('id, token, created_at')
      .order('created_at', { ascending: false })
      .limit(1);

    if (error) {
      console.log('mrkt_tokens read error:', error.message);
      return null;
    }
    if (data && data.length > 0 && data[0].token) {
      cachedToken = String(data[0].token).trim();
      console.log('MRKT token loaded from Supabase | len:', cachedToken.length);
      return cachedToken;
    }
    console.log('mrkt_tokens: пусто');
  } catch (e) {
    console.log('mrkt_tokens exception:', e.message);
  }
  return null;
}

function buildAuthVariants(token) {
  const arr = [];
  if (token) {
    arr.push(token);
    if (!token.startsWith('Bearer ')) arr.push(`Bearer ${token}`);
  }
  arr.push(null); // публичная попытка без токена
  return arr;
}

function getHeaders(token) {
  const h = {
    'User-Agent': 'Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Origin': 'https://cdn.tgmrkt.io',
    'Referer': 'https://cdn.tgmrkt.io/',
    'Content-Type': 'application/json'
  };
  if (token) h['Authorization'] = token;
  return h;
}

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

function getBuyUrl(gift, itemId) {
  const raw = gift.item_url || gift.item_address || gift.url || '';
  if (raw && !raw.toLowerCase().includes('getgems')) return raw;
  return `https://t.me/mrkt/app?startapp=gift_${itemId}`;
}

async function sendTelegramPhoto(chatId, photoUrl, caption, buyUrl) {
  try {
    const res = await fetch(`https://api.telegram.org/bot${TG_BOT_TOKEN}/sendPhoto`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chat_id: chatId,
        photo: photoUrl,
        caption,
        parse_mode: 'HTML',
        reply_markup: buyUrl ? { inline_keyboard: [[{ text: '🛒 Купить на MRKT', url: buyUrl }]] } : undefined
      })
    });
    if (!res.ok) console.log(`TG photo error ${chatId}:`, await res.text());
  } catch (e) {
    console.log(`TG photo exception ${chatId}:`, e.message);
  }
}

async function sendTelegramText(chatId, text, buyUrl) {
  try {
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
  } catch (e) {
    console.log(`TG text exception ${chatId}:`, e.message);
  }
}

function buildPayload(alert) {
  const collection = alert.collection_name;
  const bg = alert.target_background;
  const minPrice = Number(alert.min_price_ton || 0);
  const maxPrice = Number(alert.max_price_ton || 999999);

  return {
    count: 20,
    ordering: 'Price',
    lowToHigh: true,
    collectionNames: (collection && collection !== '__ALL__' && collection !== 'Любой') ? [collection] : [],
    backdropNames: bg ? [bg] : [],
    modelNames: [],
    symbolNames: [],
    minPrice: minPrice > 0 ? minPrice : null,
    maxPrice: maxPrice < 999999 ? maxPrice : null,
    cursor: '',
    query: null,
    promotedFirst: false
  };
}

async function fetchMrkt(alert) {
  const token = await getMrktToken();
  const payload = buildPayload(alert);

  const endpoints = [
    { url: `${MRKT_BASE}/gifts/saling`, method: 'POST', body: payload },
    { url: `${MRKT_BASE}/gifts/saling/`, method: 'POST', body: payload },
    { url: `${MRKT_BASE}/gifts/sale`, method: 'POST', body: payload },
    { url: `${MRKT_BASE}/gifts/search`, method: 'POST', body: payload },
    { url: `${MRKT_BASE}/nft/saling`, method: 'POST', body: payload },
    { url: `${MRKT_BASE}/market/saling`, method: 'POST', body: payload }
  ];

  const authVariants = buildAuthVariants(token);
  let lastErr = 'unknown';

  for (const ep of endpoints) {
    for (const auth of authVariants) {
      try {
        const headers = getHeaders(auth);
        const res = await fetch(ep.url, {
          method: ep.method,
          headers,
          body: ep.method === 'POST' ? JSON.stringify(ep.body) : undefined
        });
        const text = await res.text();
        console.log(`MRKT try ${ep.method} ${ep.url} auth=${auth ? 'YES' : 'NO'} -> ${res.status} | ${text.slice(0, 160).replace(/\n/g, ' ')}`);

        if (res.ok) {
          let data;
          try { data = JSON.parse(text); } catch (e) { throw new Error('Invalid JSON'); }
          const items =
            data.gifts ||
            data.items ||
            (data.data && (data.data.items || data.data.gifts)) ||
            (data.result && (data.result.items || data.result.gifts)) ||
            (Array.isArray(data) ? data : []);
          if (Array.isArray(items)) {
            console.log('MRKT SUCCESS endpoint:', ep.url, '| auth:', auth ? 'YES' : 'NO', '| items:', items.length);
            return items;
          }
        } else {
          lastErr = `${ep.url} -> ${res.status}: ${text.slice(0, 200)}`;
        }
      } catch (e) {
        console.log(`MRKT try ${ep.url} exception:`, e.message);
        lastErr = e.message;
      }
    }
  }
  throw new Error(`MRKT all attempts failed. Last: ${lastErr}`);
}

async function main() {
  const { data: alerts, error } = await supabase
    .from('user_alerts')
    .select('*')
    .eq('is_active', true);

  if (error) {
    console.error('Supabase error:', error.message);
    process.exit(1);
  }
  if (!alerts || alerts.length === 0) {
    console.log('Нет активных запросов');
    return;
  }
  console.log('Активных алертов:', alerts.length);

  for (const alert of alerts) {
    const ownerId = alert.user_id;
    const isBeauty = Boolean(alert.is_beauty);
    const isMono = Boolean(alert.is_monochrome);
    const minPrice = Number(alert.min_price_ton || 0);
    const maxPrice = Number(alert.max_price_ton || 999999);
    const isOnce = Boolean(alert.is_once);

    console.log(`\n--- ALERT ${alert.id} user=${ownerId} col=${alert.collection_name} once=${isOnce} ---`);

    let items = [];
    let apiError = null;
    try {
      items = await fetchMrkt(alert);
    } catch (e) {
      apiError = e.message;
      console.log(`[${ownerId}] MRKT error:`, e.message);
    }

    if (apiError) {
      console.log(`[${ownerId}] Запрос к MRKT не удался — алерт оставляем активным`);
      continue;
    }

    let foundCount = 0;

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

      const { data: exists, error: dedupErr } = await supabase
        .from('findings')
        .select('id')
        .eq('user_id', ownerId)
        .eq('item_id', itemId);

      if (dedupErr) {
        console.log(`[${ownerId}] dedup error:`, dedupErr.message);
        continue;
      }
      if (exists && exists.length > 0) continue;

      const imageUrl = gift.imageUrl || gift.iconUrl || gift.image || '';
      const itemUrl = getBuyUrl(gift, itemId);

      const { error: insError } = await supabase.from('findings').insert({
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
      });

      if (insError) {
        console.log('Insert findings error:', insError.message);
        continue;
      }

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

    if (isOnce && foundCount > 0) {
      await supabase.from('findings').delete().eq('user_id', ownerId).eq('item_id', 'NOT_FOUND');
    }

    if (isOnce) {
      await supabase.from('user_alerts').update({ is_active: false }).eq('id', alert.id);
      console.log(`[${ownerId}] is_once запрос отключён`);
    }

    await new Promise(r => setTimeout(r, 1000));
  }
}

main()
  .then(() => console.log('=== DONE ==='))
  .catch(e => {
    console.error('Fatal:', e);
    process.exit(1);
  });
