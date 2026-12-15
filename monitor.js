const { createClient } = require('@supabase/supabase-js');
const WebSocket = require('ws');

// === Диагностика переменных ===
const URL = (process.env.SUPABASE_URL || '').trim();
const KEY = (process.env.SUPABASE_KEY || '').trim();
const TG  = (process.env.TG_BOT_TOKEN || '').trim();

console.log('🔎 URL:', URL ? URL.slice(0, 40) : 'ПУСТО');
console.log('🔎 KEY начало:', KEY ? KEY.slice(0, 15) + '...' : 'ПУСТО');
console.log('🔎 KEY длина:', KEY.length);
console.log('🔎 TG длина:', TG.length);

if (!URL || !KEY || !TG) {
  console.error('❌ Есть пустые переменные!');
  process.exit(1);
}

let supabase;
try {
  supabase = createClient(URL, KEY, {
    auth: { persistSession: false, autoRefreshToken: false },
    realtime: {
      params: { eventsPerSecond: 0 },
      transport: WebSocket
    }
  });
  console.log('✅ Supabase клиент создан');
} catch (e) {
  console.error('❌ createClient упал:', e.message);
  process.exit(1);
}

const tgToken = TG;

// === Красивые номера ===
function getBeauty(id) {
  if (!id) return null;
  const s = id.toString(), n = parseInt(s);
  if (isNaN(n)) return null;
  if (n <= 100) return 'Elite';
  if (/^(.)\1+$/.test(s)) return 'Repdigit';
  if (s === s.split('').reverse().join('')) return 'Palindrome';
  let up = true, dn = true;
  for (let i = 0; i < s.length - 1; i++) {
    if (parseInt(s[i+1]) !== parseInt(s[i]) + 1) up = false;
    if (parseInt(s[i+1]) !== parseInt(s[i]) - 1) dn = false;
  }
  if (up || dn) return 'Ladder';
  if (s.length === 4 && s[0] === s[2] && s[1] === s[3]) return 'ABAB';
  if (n <= 1000) return 'Special';
  if (n % 1000 === 0 || n % 100 === 0) return 'Round';
  return null;
}

// === Telegram ===
async function sendTelegram(chatId, imageUrl, caption, mrktUrl) {
  const payload = {
    chat_id: chatId,
    parse_mode: 'HTML',
    reply_markup: { inline_keyboard: [[{ text: '🛒 Купить на MRKT', url: mrktUrl }]] }
  };
  let endpoint;
  if (imageUrl && imageUrl.startsWith('http')) {
    endpoint = 'sendPhoto';
    payload.photo = imageUrl;
    payload.caption = caption;
  } else {
    endpoint = 'sendMessage';
    payload.text = caption;
  }
  try {
    const r = await fetch(`https://api.telegram.org/bot${tgToken}/${endpoint}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const res = await r.json();
    if (!res.ok) console.log('TG error:', JSON.stringify(res));
    return res.ok;
  } catch (e) {
    console.log('TG exception:', e.message);
    return false;
  }
}

// === Поиск в одной коллекции ===
async function searchCollection(colName, alert) {
  try {
    const sr = await fetch('https://api.getgems.io/graphql', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        query: `query S($q:String!){searchCollections(query:$q,limit:1){collection{id name}}}`,
        variables: { q: colName }
      })
    });
    const sd = await sr.json();
    const colId = sd.data?.searchCollections?.[0]?.collection?.id;
    if (!colId) return false;

    const ir = await fetch(`https://api.getgems.io/v2/collections/${colId}/items?sort=2&limit=50`);
    const idata = await ir.json();
    const items = idata.data || [];

    for (const item of items) {
      const price = (item.price || 0) / 1e9;
      const min = alert.min_price_ton || 0;
      const max = alert.max_price_ton || 999999;
      if (price < min * 0.93) continue;
      if (price > max * 1.07) break;

      const traits = item.meta?.attributes || [];
      let match = false, tags = [];

      if (alert.is_monochrome && alert.target_background) {
        const bg = traits.find(t => t.trait_type?.toLowerCase().includes('background'));
        if (bg && bg.value?.toLowerCase() === alert.target_background.toLowerCase()) {
          match = true; tags.push(`🎨 ${alert.target_background}`);
        }
      } else if (alert.is_monochrome) {
        const bg = traits.find(t => t.trait_type?.toLowerCase().includes('background'));
        const body = traits.find(t => t.trait_type?.toLowerCase().includes('body') || t.trait_type?.toLowerCase().includes('model'));
        if (bg && body && bg.value?.toLowerCase() === body.value?.toLowerCase()) {
          match = true; tags.push(`🎨 Monochrome: ${bg.value}`);
        }
      }

      if (alert.is_beauty) {
        const b = getBeauty(item.dnsItem?.address?.split(':')[1] || item.id);
        if (b) { match = true; tags.push(`✨ ${b}`); }
      }

      if (!alert.is_monochrome && !alert.is_beauty) {
        match = true;
        tags.push('💎 Низкая цена');
      }

      if (match) {
        const address = item.address || item.dnsItem?.address || '';
        const itemId = item.id?.toString() || '';
        const imageUrl = item.meta?.image || item.image || '';
        const mrktUrl = `https://mrkt.com/gift/${address}`;
        const caption = `🔥 <b>НАХОДКА!</b>\n\n🎁 <b>${colName} #${itemId}</b>\n${tags.join(' | ')}\n💰 <b>${price.toFixed(2)} TON</b>`;

        await supabase.from('findings').insert({
          user_id: alert.user_id,
          alert_id: alert.id,
          collection_name: colName,
          item_id: itemId,
          item_address: address,
          price_ton: price,
          background: alert.target_background || null,
          beauty_type: tags.find(t => t.startsWith('✨'))?.replace('✨ ', '') || null,
          is_monochrome: alert.is_monochrome || false
        });

        await sendTelegram(alert.user_id, imageUrl, caption, mrktUrl);
        console.log(`✅ Sent: ${colName} #${itemId} → ${alert.user_id}`);
        return true;
      }
    }
    return false;
  } catch (e) {
    console.log(`Error in ${colName}:`, e.message);
    return false;
  }
}

// === Главный цикл ===
(async () => {
  const { data: allCols } = await supabase.from('collections').select('name').order('name');
  const ALL_COLLECTIONS = (allCols || []).map(c => c.name);
  console.log(`📚 Загружено ${ALL_COLLECTIONS.length} коллекций из базы данных`);

  const { data: alerts, error } = await supabase.from('user_alerts').select('*').eq('is_active', true);
  if (error || !alerts?.length) { console.log('No alerts'); return; }
  console.log(`Alerts: ${alerts.length}`);

  for (const a of alerts) {
    const last = a.last_notified_at ? new Date(a.last_notified_at) : null;
    if (last && (Date.now() - last) < 3600000) {
      console.log(`Skip ${a.collection_name} (cooldown)`);
      continue;
    }

    let collectionsToSearch = [];
    if (a.collection_name === '__ALL__') {
      const shuffled = [...ALL_COLLECTIONS].sort(() => Math.random() - 0.5);
      collectionsToSearch = shuffled.slice(0, 40);
      console.log(`🌍 Поиск 40 случайных из ${ALL_COLLECTIONS.length} коллекций`);
    } else {
      collectionsToSearch = [a.collection_name];
      console.log(`🎯 Поиск конкретной: ${a.collection_name}`);
    }

    let found = false;
    for (const colName of collectionsToSearch) {
      if (found) break;
      found = await searchCollection(colName, a);
    }

    if (found) {
      await supabase.from('user_alerts').update({ last_notified_at: new Date().toISOString() }).eq('id', a.id);
    } else {
      console.log(`По предупреждению ${a.id} ничего не найдено`);
    }
  }
})();
