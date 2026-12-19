const { createClient } = require('@supabase/supabase-js');

const SUPABASE_URL = process.env.SUPABASE_URL || '';
const SUPABASE_KEY = process.env.SUPABASE_KEY || '';
const TG_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN || '';
const MRKT_BASE = 'https://api.tgmrkt.io/api/v1';

console.log('=== START MONITOR (ENDPOINT PROBE) ===');
console.log('SUPABASE_URL set:', Boolean(SUPABASE_URL));
console.log('SUPABASE_KEY len:', SUPABASE_KEY.length);
console.log('TG_BOT_TOKEN len:', TG_BOT_TOKEN.length);

if (!SUPABASE_URL || !SUPABASE_KEY || !TG_BOT_TOKEN) {
  console.error('❌ Нет обязательных секретов');
  process.exit(1);
}

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: { persistSession: false, autoRefreshToken: false }
});

async function probeEndpoints() {
  console.log('\n=== PROBE MRKT ENDPOINTS ===');
  const base = MRKT_BASE;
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
    'Origin': 'https://cdn.tgmrkt.io',
    'Referer': 'https://cdn.tgmrkt.io/'
  };

  const endpoints = [
    { url: `${base}/gifts/saling`, method: 'POST' },
    { url: `${base}/gifts/saling`, method: 'GET' },
    { url: `${base}/gifts/sale`, method: 'POST' },
    { url: `${base}/gifts/selling`, method: 'POST' },
    { url: `${base}/gifts/list`, method: 'POST' },
    { url: `${base}/market/gifts`, method: 'POST' },
    { url: `${base}/nft/gifts`, method: 'POST' },
    { url: `${base}/gifts`, method: 'GET' }
  ];

  for (const ep of endpoints) {
    try {
      const init = {
        method: ep.method,
        headers
      };
      if (ep.method === 'POST') {
        init.body = JSON.stringify(payload);
      }
      const res = await fetch(ep.url, init);
      const text = await res.text();
      console.log(`${ep.method} ${ep.url} -> ${res.status} | ${text.slice(0, 200).replace(/\n/g, ' ')}`);
    } catch (e) {
      console.log(`${ep.method} ${ep.url} -> EXCEPTION: ${e.message}`);
    }
  }

  console.log('\n=== PROBE VIA ALLORIGINS (GET only) ===');
  for (const path of ['/gifts/saling', '/gifts/sale', '/gifts/list']) {
    const target = `${base}${path}`;
    const proxyUrl = `https://api.allorigins.win/raw?url=${encodeURIComponent(target)}`;
    try {
      const res = await fetch(proxyUrl);
      const text = await res.text();
      console.log(`PROXY GET ${path} -> ${res.status} | ${text.slice(0, 200).replace(/\n/g, ' ')}`);
    } catch (e) {
      console.log(`PROXY GET ${path} -> EXCEPTION: ${e.message}`);
    }
  }
}

async function main() {
  await probeEndpoints();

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
