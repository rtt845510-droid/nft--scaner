const { createClient } = require('@supabase/supabase-js');

const SUPABASE_URL = process.env.SUPABASE_URL || '';
const SUPABASE_KEY = process.env.SUPABASE_KEY || '';
const TG_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN || '';
const PORTAL_BASE = (process.env.PORTAL_BASE || 'https://t.me/portals').replace(/\/+$/, '');

console.log('=== START PORTAL MONITOR ===');
console.log('SUPABASE_URL set:', Boolean(SUPABASE_URL));
console.log('SUPABASE_KEY len:', SUPABASE_KEY.length);
console.log('TELEGRAM_BOT_TOKEN len:', TG_BOT_TOKEN.length);
console.log('PORTAL_BASE:', PORTAL_BASE);

if (!SUPABASE_URL || !SUPABASE_KEY || !TG_BOT_TOKEN) {
  console.error('❌ Не заданы SUPABASE_URL / SUPABASE_KEY / TELEGRAM_BOT_TOKEN');
  process.exit(1);
}

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: { persistSession: false, autoRefreshToken: false }
});

function getPortalBuyUrl(itemId) {
  if (!itemId) return PORTAL_BASE;
  if (PORTAL_BASE.includes('startapp')) return PORTAL_BASE;
  return `${PORTAL_BASE}?startapp=gift_${itemId}`;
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
          ? { inline_keyboard: [[{ text: '🛒 Открыть Portal', url: buyUrl }]] }
          : undefined
      })
    });
    if (!res.ok) console.log(`TG text error ${chatId}:`, await res.text());
  } catch (e) {
    console.log(`TG text exception ${chatId}:`, e.message);
  }
}

/*
  Заглушка под Portal API.
  Когда подключим Portal — здесь будет запрос к их API.
  Пока возвращает пустой массив, чтобы бот не падал.
*/
async function fetchPortalLots(alert) {
  console.log(`[PORTAL] Сканирование отложено до этапа подключения Portal API. Alert=${alert.id}, col=${alert.collection_name}`);
  return [];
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

    const lots = await fetchPortalLots(alert);
    let foundCount = 0;

    for (const gift of lots) {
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
      const itemUrl = gift.item_url || gift.item_address || gift.url || getPortalBuyUrl(itemId);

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
        (beautyType ? `\nТег: ${beautyType}` : '') +
        `\nПлощадка: Portal`;

      await sendTelegramText(ownerId, caption, itemUrl);
    }

    if (isOnce && foundCount === 0) {
      console.log(`[${ownerId}] Пока нет результатов (Portal API подключается на этапе монетизации)`);
    }

    await new Promise(r => setTimeout(r, 500));
  }
}

main()
  .then(() => console.log('=== DONE ==='))
  .catch(e => {
    console.error('Fatal:', e);
    process.exit(1);
  });
