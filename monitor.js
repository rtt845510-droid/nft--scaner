const { createClient } = require('@supabase/supabase-js');

const SUPABASE_URL = process.env.SUPABASE_URL || '';
const SUPABASE_KEY = process.env.SUPABASE_KEY || '';
const TG_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN || '';
const MRKT_TOKEN_ENV = process.env.MRKT_TOKEN || '';
const MRKT_BASE = (process.env.MRKT_BASE || 'https://api.tgmrkt.io/api/v1').replace(/\/+$/, '');

console.log('=== START MONITOR ===');

const urlProjectRef = SUPABASE_URL
  ? SUPABASE_URL.replace(/^https?:\/\//, '').split('.')[0]
  : 'EMPTY';

let keyKind = 'EMPTY';
if (SUPABASE_KEY.startsWith('sb_secret_')) keyKind = 'SECRET_KEY (sb_secret_...)';
else if (SUPABASE_KEY.startsWith('sb_publishable_')) keyKind = 'PUBLISHABLE_KEY (sb_publishable_...)';
else if (SUPABASE_KEY.startsWith('eyJ')) keyKind = 'JWT_KEY (eyJ...)';
else if (SUPABASE_KEY) keyKind = 'UNKNOWN_KEY';

console.log('SUPABASE_URL project ref:', urlProjectRef);
console.log('SUPABASE_KEY type:', keyKind, '| length:', SUPABASE_KEY.length);
console.log('TELEGRAM_BOT_TOKEN set:', Boolean(TG_BOT_TOKEN), '| length:', TG_BOT_TOKEN.length);
console.log('MRKT_TOKEN (env) set:', Boolean(MRKT_TOKEN_ENV), '| length:', MRKT_TOKEN_ENV.length);
console.log('MRKT_BASE:', MRKT_BASE);

if (!SUPABASE_URL || !SUPABASE_KEY || !TG_BOT_TOKEN) {
  console.error('❌ Не заданы обязательные секреты (SUPABASE_URL / SUPABASE_KEY / TELEGRAM_BOT_TOKEN)');
  process.exit(1);
}

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: { persistSession: false, autoRefreshToken: false }
});

let cachedMrktToken = MRKT_TOKEN_ENV || null;
let cachedInitData = null;
let cachedTokenRowId = null;

function isJwtLike(str) {
  return typeof str === 'string' && str.startsWith('eyJ') && str.length > 80;
}

async function loadLatestTokenRow() {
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
    if (!data || data.length === 0) {
      console.log('mrkt_tokens: таблица пуста');
      return null;
    }
    return data[0];
  } catch (e) {
    console.log('mrkt_tokens read exception:', e.message);
    return null;
  }
}

async function exchangeInitDataForMrktToken(initData) {
  try {
    const res = await fetch(`${MRKT_BASE}/auth`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'User-Agent': 'Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36',
        'Origin': 'https://cdn.tgmrkt.io',
        'Referer': 'https://cdn.tgmrkt.io/'
      },
      body: JSON.stringify({ data: initData })
    });

    const text = await res.text();
    console.log('MRKT auth status:', res.status);
    console.log('MRKT auth response preview:', text.slice(0, 500));

    if (!res.ok) return null;

    let j;
    try {
      j = JSON.parse(text);
    } catch (e) {
      console.log('MRKT auth invalid JSON');
      return null;
    }

    const token =
      j.token ||
      j.accessToken ||
      j.access_token ||
      (j.data && (j.data.token || j.data.accessToken)) ||
      null;

    if (!token) {
      console.log('MRKT auth: токен не найден в ответе');
      return null;
    }
    return token;
  } catch (e) {
    console.log('MRKT auth exception:', e.message);
    return null;
  }
}

async function getMrktToken(forceRefresh = false) {
  if (cachedMrktToken && !forceRefresh) return cachedMrktToken;

  const row = await loadLatestTokenRow();
  if (row && row.token) {
    cachedTokenRowId = row.id;

    if (isJwtLike(row.token)) {
      cachedMrktToken = row.token;
      console.log('MRKT token loaded from Supabase (JWT, length):', cachedMrktToken.length);
      return cachedMrktToken;
    }

    cachedInitData = row.token;
    console.log('initData loaded from Supabase (length):', cachedInitData.length);
    console.log('Exchanging initData for MRKT token...');

    const token = await exchangeInitDataForMrktToken(cachedInitData);
    if (token) {
      cachedMrktToken = token;

      await supabase
        .from('mrkt_tokens')
        .update({ token })
        .eq('id', row.id);

      console.log('MRKT token obtained and saved (length):', token.length);
      return cachedMrktToken;
    }
  }

  if (MRKT_TOKEN_ENV) {
    cachedMrktToken = MRKT_TOKEN_ENV;
    console.log('Using MRKT_TOKEN from env (length):', cachedMrktToken.length);
    return cachedMrktToken;
  }

  return null;
}

function getHeaders(token) {
  return {
    'User-Agent': 'Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Origin': 'https://cdn.tgmrkt.io',
    'Referer': 'https://cdn.tgmrkt.io/',
    'Content-Type': 'application/json',
    ...(token ? { 'Authorization': token } : {})
  };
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
        reply_markup: buyUrl
          ? { inline_keyboard: [[{ text: '🛒 Купить на MRKT', url: buyUrl }]] }
          : undefined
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
        reply_markup: buyUrl
          ? { inline_keyboard: [[{ text: '🛒 Купить на MRKT', url: buyUrl }]] }
          : undefined
      })
    });
    if (!res.ok) console.log(`TG text error ${chatId}:`, await res.text());
  } catch (e) {
    console.log(`TG text exception ${chatId}:`, e.message);
  }
}

async function requestMrktSaling(alert, token) {
  const collection = alert.collection_name;
  const bg = alert.target_background;
  const minPrice = Number(alert.min_price_ton || 0);
  const maxPrice = Number(alert.max_price_ton || 999999);

  const payload = {
    count: 20,
    ordering: 'Price',
    lowToHigh: true,
    collectionNames: (collection && collection !== '__ALL__' && collection !== 'Любой') ? [collection] : [],
    backdropNames: bg ? [bg] : [],
    modelNames: [],
    symbolNames: [],
    minPrice: minPrice > 0 ? minPrice : null,
    maxPrice: maxPrice < 999999 ? maxPrice : null,
    mintable: null,
    number: null,
    cursor: '',
    query: null,
    promotedFirst: false
  };

  const url = `${MRKT_BASE}/gifts/saling`;
  console.log('MRKT URL:', url);
  console.log('MRKT payload:', JSON.stringify(payload));

  const res = await fetch(url, {
    method: 'POST',
    headers: getHeaders(token),
    body: JSON.stringify(payload)
  });

  const text = await res.text();
  console.log('MRKT status:', res.status);
  console.log('MRKT response preview:', text.slice(0, 500));

  return { res, text };
}

async function fetchMrkt(alert) {
  let token = await getMrktToken();
  if (!token) {
    throw new Error('MRKT token is missing: set MRKT_TOKEN secret or insert Telegram initData into Supabase table mrkt_tokens');
  }

  let { res, text } = await requestMrktSaling(alert, token);

  if ((res.status === 401 || res.status === 403) && cachedInitData) {
    console.log('MRKT token rejected, refreshing via initData...');
    token = await getMrktToken(true);
    if (token) {
      ({ res, text } = await requestMrktSaling(alert, token));
    }
  }

  if (!res.ok) {
    throw new Error(`MRKT ${res.status}: ${text.slice(0, 500)}`);
  }

  let data;
  try {
    data = JSON.parse(text);
  } catch (e) {
    throw new Error('MRKT invalid JSON: ' + text.slice(0, 300));
  }

  const items =
    data.gifts ||
    data.items ||
    (data.data && data.data.items) ||
    (Array.isArray(data) ? data : []);

  console.log('MRKT items count:', items.length);
  return items;
}

async function main() {
  const { data: alerts, error } = await supabase
    .from('user_alerts')
    .select('*')
    .eq('is_active', true);

  if (error) {
    console.error('Supabase error:', error.message);
    console.error('Supabase error full:', JSON.stringify(error, null, 2));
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
      const collectionName =
        gift.collectionName ||
        gift.collection ||
        (alert.collection_name !== '__ALL__' ? alert.collection_name : 'Any');
      const backdrop = gift.backdropName || gift.backdrop || gift.background || null;

      let number = gift.number;
      if (number === undefined || number === null) {
        number = String(name).includes('#')
          ? parseInt(String(name).split('#').pop(), 10)
          : 0;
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
        console.log('Insert findings error:', insError.message, JSON.stringify(insError));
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

      await supabase
        .from('findings')
        .delete()
        .eq('user_id', ownerId)
        .eq('item_id', 'NOT_FOUND');

      const { error: nfErr } = await supabase.from('findings').insert({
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

      if (nfErr) console.log(`[${ownerId}] Insert NOT_FOUND error:`, nfErr.message);

      await sendTelegramText(
        ownerId,
        `🔎 <b>Подарок не найден</b>\nПо запросу: ${
          alert.collection_name === '__ALL__' ? 'любой подарок' : alert.collection_name
        }\nБот проверил MRKT — подходящих лотов нет.`,
        null
      );
    }

    if (isOnce && foundCount > 0) {
      await supabase
        .from('findings')
        .delete()
        .eq('user_id', ownerId)
        .eq('item_id', 'NOT_FOUND');
    }

    if (isOnce) {
      const { error: updErr } = await supabase
        .from('user_alerts')
        .update({ is_active: false })
        .eq('id', alert.id);

      if (updErr) console.log(`[${ownerId}] Update is_active error:`, updErr.message);
      else console.log(`[${ownerId}] is_once запрос отключён`);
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
