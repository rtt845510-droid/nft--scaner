const { createClient } = require('@supabase/supabase-js');

const SUPABASE_URL = process.env.SUPABASE_URL || '';
const SUPABASE_KEY = process.env.SUPABASE_KEY || '';
const TG_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN || '';
const MRKT_TOKEN = process.env.MRKT_TOKEN || '';

// Принудительно правим базу, даже если секрет MRKT_BASE битый
let MRKT_BASE = (process.env.MRKT_BASE || 'https://api.tgmrkt.io/api/v1').trim().replace(/\/+$/, '');
if (!MRKT_BASE.includes('tgmrkt.io')) MRKT_BASE = 'https://api.tgmrkt.io/api/v1';
if (!MRKT_BASE.endsWith('/api/v1')) MRKT_BASE = 'https://api.tgmrkt.io/api/v1';

console.log('=== START MONITOR (DIAG) ===');
console.log('SUPABASE_URL set:', Boolean(SUPABASE_URL));
console.log('SUPABASE_KEY len:', SUPABASE_KEY.length);
console.log('TG_BOT_TOKEN len:', TG_BOT_TOKEN.length);
console.log('MRKT_BASE unmasked:', MRKT_BASE.split('').join('|'));
console.log('MRKT_TOKEN set:', Boolean(MRKT_TOKEN));

if (!SUPABASE_URL || !SUPABASE_KEY || !TG_BOT_TOKEN) {
  console.error('❌ Нет обязательных секретов');
  process.exit(1);
}

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: { persistSession: false, autoRefreshToken: false }
});

async function diagnoseMrkt() {
  console.log('\n=== MRKT DIAGNOSTIC ===');
  const url = `${MRKT_BASE}/gifts/saling`;
  console.log('Target URL:', url);

  const payload = {
    count: 5,
    ordering: 'Price',
    lowToHigh: true,
    collectionNames: [],
    backdropNames: [],
    modelNames: [],
    symbolNames: [],
    cursor: '',
    query: null,
    promotedFirst: false
  };

  const headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Content-Type': 'application/json',
    'Origin': 'https://tgmrkt.io',
    'Referer': 'https://tgmrkt.io/'
  };
  if (MRKT_TOKEN) headers['Authorization'] = MRKT_TOKEN;

  try {
    const res = await fetch(url, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload)
    });

    const text = await res.text();
    console.log('HTTP status:', res.status, res.statusText);
    console.log('Response headers:');
    for (const [k, v] of res.headers.entries()) {
      console.log(`  ${k}: ${v}`);
    }
    console.log('Body preview:', text.slice(0, 800));

    if (res.ok) {
      try {
        const j = JSON.parse(text);
        console.log('JSON top-level keys:', Object.keys(j));
      } catch (e) {
        console.log('JSON parse error:', e.message);
      }
    }
  } catch (e) {
    console.log('Fetch exception:', e.message);
  }
}

async function sendTelegramText(chatId, text) {
  const res = await fetch(`https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ chat_id: chatId, text, parse_mode: 'HTML' })
  });
  if (!res.ok) console.log('TG error:', await res.text());
}

async function main() {
  await diagnoseMrkt();

  const { data: alerts, error } = await supabase
    .from('user_alerts')
    .select('*')
    .eq('is_active', true);

  if (error) {
    console.error('Supabase error:', error.message);
    process.exit(1);
  }

  console.log('\nАктивных алертов:', alerts?.length || 0);
  for (const a of alerts || []) {
    console.log(`ALERT ${a.id} user=${a.user_id} col=${a.collection_name} min=${a.min_price_ton} max=${a.max_price_ton}`);
  }
}

main()
  .then(() => console.log('=== DONE ==='))
  .catch(e => {
    console.error('Fatal:', e);
    process.exit(1);
  });
