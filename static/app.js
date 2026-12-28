const api = async (path, options) => {
  const res = await fetch(path, options ? { ...options, headers: { 'Content-Type': 'application/json' } } : undefined);
  if (!res.ok) {
    let detail = res.statusText;
    try { const j = await res.json(); if (j && j.detail) detail = j.detail; } catch (e) {}
    throw new Error(detail);
  }
  return res.json();
};

let snapshot = null;
let quotes = [];
let orders = [];
let currentSymbolHistory = null;

const $ = (id) => document.getElementById(id);

async function refresh() {
  try {
    const [portfolio, q, o, auto, cfg, signals] = await Promise.all([
      api('/api/portfolio'),
      api('/api/market/quotes'),
      api('/api/orders'),
      api('/api/automation'),
      api('/api/config'),
      api('/api/signals'),
    ]);
    snapshot = { cash: portfolio.cash, total: portfolio.total_value, positions: portfolio.positions, config: cfg };
    quotes = q.quotes;
    orders = o.orders;
    renderDashboard(portfolio);
    renderMarkets(quotes);
    renderSignals(signals);
    renderOrders(orders);
    $('auto-enabled').textContent = auto.enabled ? 'ON' : 'OFF';
    $('auto-paused').textContent = auto.paused ? 'YES' : 'NO';
    populateSymbolSelect();
    populateConfigForm();
  } catch (e) {
    console.error(e);
  }
}

function renderDashboard(portfolio) {
  $('cash').textContent = portfolio.cash;
  $('total').textContent = portfolio.total_value;
  const posList = $('positions');
  posList.innerHTML = '';
  if (!portfolio.positions || !portfolio.positions.length) {
    posList.textContent = 'No positions yet';
    return;
  }
  for (const p of portfolio.positions) {
    const li = document.createElement('li');
    const sym = document.createElement('span');
    sym.className = 'sym';
    sym.textContent = `${p.symbol} (${p.qty})`;
    const val = document.createElement('span');
    val.className = 'val';
    val.textContent = `value ${p.market_value}, pnl ${p.pnl}`;
    li.append(sym, val);
    posList.appendChild(li);
  }
}

function renderMarkets(marketQuotes) {
  quotes = marketQuotes;
  const list = $('quotes');
  list.innerHTML = '';
  if (!quotes.length) { list.textContent = 'No quotes'; return; }
  for (const q of quotes) {
    const li = document.createElement('li');
    li.dataset.symbol = q.symbol;
    const sym = document.createElement('span');
    sym.className = 'sym';
    sym.textContent = q.symbol;
    const val = document.createElement('span');
    val.className = 'val';
    val.textContent = q.price;
    li.append(sym, val);
    list.appendChild(li);
  }
}

function renderOrders(orderList) {
  orders = orderList;
  const list = $('orders');
  list.innerHTML = '';
  if (!orders.length) { list.textContent = 'No orders'; return; }
  for (const o of orders) {
    const li = document.createElement('li');
    const sym = document.createElement('span');
    sym.className = 'sym';
    sym.textContent = `${o.symbol} ${o.side} ${o.order_type} x${o.quantity}`;
    const val = document.createElement('span');
    val.className = 'val';
    val.textContent = `${o.status}${o.fill_price !== null && o.fill_price !== undefined ? ' @ ' + o.fill_price : ''}`;
    li.append(sym, val);
    list.appendChild(li);
  }
}

function renderSignals(signalList) {
  const container = $('market-signals');
  if (!container) return;
  container.innerHTML = '';
  if (!signalList.length) {
    container.textContent = 'No signals';
    return;
  }
  const colors = { buy: 'var(--accent)', sell: 'var(--danger)' };
  const labels = { buy: 'ซื้อ', sell: 'ขาย' };
  for (const s of signalList) {
    const div = document.createElement('div');
    div.className = 'card';
    div.style.borderLeft = '4px solid colors.' + colors[s.signal];
    div.innerHTML = `
      <div class="card-header">
        <span class="sym">${s.symbol}</span>
        <span class="val">${s.price}</span>
      </div>
      <div class="card-body">
        <span>สัญญาณ: ${labels[s.signal]}</span>
        <span>กลยุทธ์: ${s.strategy}</span>
      </div>
    `;
    container.appendChild(div);
  }
}

function populateSymbolSelect() {
  const sel = $('ord-symbol');
  sel.innerHTML = '';
  for (const q of quotes) {
    const opt = document.createElement('option');
    opt.value = q.symbol;
    opt.textContent = q.symbol;
    sel.appendChild(opt);
  }
}

function populateConfigForm() {
  if (!snapshot || !snapshot.config) return;
  $('cfg-fast').value = snapshot.config.fast_period;
  $('cfg-slow').value = snapshot.config.slow_period;
  $('cfg-qty').value = snapshot.config.order_quantity;
  $('cfg-strategy').value = snapshot.config.strategy_type || 'sma';
}

async function placeOrder() {
  const msg = $('order-form-msg');
  msg.textContent = '';
  const payload = {
    symbol: $('ord-symbol').value,
    side: $('ord-side').value,
    order_type: $('ord-type').value,
    quantity: parseInt($('ord-qty').value, 10),
  };
  if (payload.order_type === 'LIMIT') {
    if (!$('ord-limit').value) {
      msg.textContent = 'limit price is required for LIMIT orders';
      return;
    }
    payload.limit_price = parseFloat($('ord-limit').value);
  }
  try {
    await api('/api/orders', { method: 'POST', body: JSON.stringify(payload) });
    msg.textContent = 'Order placed';
    await refresh();
  } catch (e) {
    msg.textContent = e.message;
  }
}

async function saveConfig() {
  const payload = {};
  if ($('cfg-fast').value) payload.fast_period = parseInt($('cfg-fast').value, 10);
  if ($('cfg-slow').value) payload.slow_period = parseInt($('cfg-slow').value, 10);
  if ($('cfg-qty').value) payload.order_quantity = parseInt($('cfg-qty').value, 10);
  payload.strategy_type = $('cfg-strategy').value;
  await api('/api/config', { method: 'POST', body: JSON.stringify(payload) });
  await refresh();
}

function setAutomationAction(action) {
  api('/api/automation', { method: 'POST', body: JSON.stringify({ action }) })
    .then(() => refresh())
    .catch((e) => console.error(e));
}

$('ord-type').addEventListener('change', () => {
  $('ord-limit').disabled = $('ord-type').value !== 'LIMIT';
});
$('btn-place').addEventListener('click', placeOrder);
$('btn-save-config').addEventListener('click', saveConfig);
$('btn-start').addEventListener('click', () => setAutomationAction('start'));
$('btn-stop').addEventListener('click', () => setAutomationAction('stop'));
$('btn-pause').addEventListener('click', () => setAutomationAction('pause'));
$('btn-resume').addEventListener('click', () => setAutomationAction('resume'));

document.querySelectorAll('.tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    const tab = btn.dataset.tab;
    document.querySelectorAll('section[data-tab]').forEach((s) => {
      s.hidden = s.dataset.tab !== tab;
    });
  });
});

$('quotes').addEventListener('click', (ev) => {
  const li = ev.target.closest('li[data-symbol]');
  if (!li) return;
  const symbol = li.dataset.symbol;
  loadQuoteDetail(symbol);
});

async function loadQuoteDetail(symbol) {
  const title = $('quote-detail-title');
  const priceEl = $('quote-detail-price');
  title.textContent = symbol;
  try {
    const data = await api(`/api/market/history/${symbol}?points=40`);
    currentSymbolHistory = data.points;
    const last = data.points[data.points.length - 1];
    const first = data.points[0];
    priceEl.textContent = `Last price: ${last ? last[1] : '–'}  change: ${first && last ? ((last[1] - first[1]) / first[1] * 100).toFixed(2) : '–'}%`;
    drawSparkline($('sparkline'), data.points);
  } catch (e) {
    console.error(e);
  }
}

function drawSparkline(svgEl, points) {
  if (!points || points.length < 2) return;
  const prices = points.map((p) => p[1]);
  let min = Math.min(...prices);
  let max = Math.max(...prices);
  if (max === min) max = min + 1;
  const W = 100;
  const H = 30;
  const coords = points.map((p, i) => {
    const x = ((i / (points.length - 1)) * (W - 2)) + 1;
    const y = H - 2 - ((p[1] - min) / (max - min)) * (H - 4);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  svgEl.innerHTML = `<polyline points="${coords.join(' ')}" fill="none" stroke="var(--accent)" stroke-width="1.5"/>`;
}

// websocket
function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => { $('conn').textContent = 'live'; };
  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (msg.type === 'snapshot') {
      refresh();
    } else if (msg.type === 'tick') {
      for (const q of quotes) {
        if (msg.prices && msg.prices[q.symbol] !== undefined) {
          q.price = msg.prices[q.symbol];
        }
      }
      renderMarkets(quotes);
    } else if (msg.type === 'order' || msg.type === 'positions') {
      refresh();
    }
  };
  ws.onerror = () => { $('conn').textContent = 'offline'; };
}
connectWS();
refresh();
