'use strict';

/* =========================================================================
 * SamjhoMarket frontend
 * - Market data comes from our FastAPI backend (/api/*).
 * - AI explanations also come from our backend (/api/ai/*), which calls the
 *   model through OpenRouter. The API key never reaches the browser.
 * ========================================================================= */

const COLORS = { ink: '#ECEBF7', slate: '#A3A6C4', rule: '#2C3050', label: '#2C3050', gain: '#3FD08F', loss: '#FF7B70' };

const VIEWS = ['today', 'stock', 'compare', 'news'];
const LEGACY_HASHES = { overview: 'today', commodities: 'today', crisis: 'news' };

const state = {
    period: '1mo',
    chat: [], // { question, answer, sources, used, model, error } for the current stock
    marketChat: [], // same shape, for the floating market panel
    marketAsking: false,
    marketChatId: 0, // bumps when the chat is cleared, so late answers are ignored
    chatTicker: null,
    asking: false,
    stock: null, // last successful /api/stock response
    stockRequest: 0, // increments on every stock load, so stale responses are ignored
    abort: null,
    loaded: { today: false, news: false, stock: false, compare: false },
    cmp: null,
    cmpPeriod: '1y',
    cmpRequest: 0,
    cmpChart: null,
    cmpResize: null,
    chart: null,
    series: null,
};

const $ = (id) => document.getElementById(id);

/* ---------------------------------------------------------------- helpers */

function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>'"]/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
    }[ch]));
}

function isRupee(currencyOrPrefix) {
    return currencyOrPrefix === 'INR' || currencyOrPrefix === '₹';
}

function formatNumber(value, { currency = null, digits = 2 } = {}) {
    if (value === null || value === undefined || Number.isNaN(value)) return '—';
    return Number(value).toLocaleString(isRupee(currency) ? 'en-IN' : 'en-US', {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
    });
}

/** "+1.85%" / "−0.05%" with a real minus sign. */
function signedPct(pct, digits = 2) {
    if (pct === null || pct === undefined) return '—';
    const abs = Math.abs(pct).toFixed(digits);
    return `${pct >= 0 ? '+' : '−'}${abs}%`;
}

function directionClass(pct) {
    if (pct === null || pct === undefined) return 'muted';
    return pct >= 0 ? 'gain' : 'loss';
}

function changeWords(pct) {
    if (pct === null || pct === undefined) return null;
    if (Math.abs(pct) < 0.005) return 'flat';
    return `${pct > 0 ? 'up' : 'down'} ${Math.abs(pct).toFixed(2)}%`;
}

function parseDay(isoDay) {
    // "2026-12-11" -> local date (avoid the UTC shift of new Date("2026-12-11"))
    const [y, m, d] = String(isoDay).split('-').map(Number);
    return new Date(y, m - 1, d);
}

function formatDay(isoDay, withWeekday = false) {
    if (!isoDay) return '';
    const opts = { day: 'numeric', month: 'short', year: 'numeric' };
    if (withWeekday) Object.assign(opts, { weekday: 'long', month: 'long' });
    return parseDay(isoDay).toLocaleDateString('en-IN', opts);
}

/** "5 hours ago", "yesterday, 3:30 pm" style age for a headline. */
function formatAge(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const minutes = Math.round((Date.now() - d.getTime()) / 60000);
    if (minutes < 1) return 'just now';
    if (minutes < 60) return `${minutes} min ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours} hour${hours === 1 ? '' : 's'} ago`;
    return d.toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
}

function formatDateTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' });
}

/** Render model output as sanitized HTML. AI text is untrusted input. */
function renderMarkdown(el, text) {
    if (window.marked && window.DOMPurify) {
        el.innerHTML = DOMPurify.sanitize(marked.parse(text));
        el.querySelectorAll('a').forEach((a) => {
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
            if (a.title === 'cite') { // [n] citations from linkCitations()
                a.classList.add('cite');
                a.removeAttribute('title');
                a.setAttribute('aria-label', `Source ${a.textContent}`);
            }
        });
    } else {
        el.textContent = text; // libraries failed to load: plain text is still safe
    }
}

function showSkeleton(el, widths = [90, 75, 90, 40]) {
    el.innerHTML = widths.map((w) => `<span class="skel w-${w}"></span>`).join('');
}

function showError(el, message) {
    el.innerHTML = `<p class="error">${escapeHTML(message)}</p>`;
}

async function getJSON(url, options = {}) {
    const res = await fetch(url, options);
    let body = null;
    try { body = await res.json(); } catch { /* non-JSON error page */ }
    if (!res.ok) {
        const detail = body && typeof body.detail === 'string' ? body.detail : `Request failed (${res.status})`;
        throw new Error(detail);
    }
    return body;
}

function setLink(id, source) {
    const el = $(id);
    if (!el || !source) return;
    el.href = source.url;
}

/* ------------------------------------------------------------------- AI */

/** Call one of the /api/ai endpoints. Resolves to { text, model, ... }; errors carry the server's message. */
const explain = (url, options) => getJSON(url, options);

function aiErrorMessage(err) {
    return `Couldn't write an explanation. ${String(err?.message || err || 'Unknown error.')}`;
}

function tagModel(target, model) {
    document.querySelectorAll(`[data-ai-model-for="${target}"]`).forEach((el) => {
        el.textContent = model ? `Written by ${model} from the data shown. It can be wrong.` : '';
    });
}

/* ----------------------------------------------------------------- views */

function showView(view) {
    view = LEGACY_HASHES[view] || view;
    if (!VIEWS.includes(view)) view = 'today';
    document.querySelectorAll('.tab').forEach((tab) => {
        tab.setAttribute('aria-current', tab.dataset.view === view ? 'page' : 'false');
    });
    VIEWS.forEach((v) => { $(`view-${v}`).hidden = v !== view; });
    if (location.hash !== `#${view}`) history.replaceState(null, '', `#${view}`);

    if (view === 'today' && !state.loaded.today) loadToday();
    if (view === 'news' && !state.loaded.news) loadNews();
    if (view === 'stock' && !state.loaded.stock) { state.loaded.stock = true; loadStock(); }
    if (view === 'stock') requestAnimationFrame(resizeChart);
    if (view === 'compare' && !state.loaded.compare) loadCompare();
}

/* ----------------------------------------------------------------- today */

function n(text) {
    return `<span class="n">${escapeHTML(text)}</span>`;
}

function changeSpan(pct) {
    const words = changeWords(pct);
    return words ? `<span class="${directionClass(pct)}">${words}</span>` : '';
}

/** Build the headline sentence from the data. Deterministic: no AI involved. */
function marketSentence(byKey) {
    const parts = [];
    const nifty = byKey.nifty;
    if (nifty?.price != null) {
        const chg = changeSpan(nifty.change_pct);
        parts.push(`The Nifty 50 closed at ${n(formatNumber(nifty.price, { currency: 'INR', digits: 0 }))} points${chg ? `, ${chg} on the day` : ''}.`);
    }
    const fx = byKey.usdinr;
    if (fx?.price != null) {
        let rupee = '';
        if (fx.change_pct != null && Math.abs(fx.change_pct) >= 0.05) {
            rupee = fx.change_pct > 0 ? ', so the rupee was a little weaker' : ', so the rupee was a little stronger';
        }
        parts.push(`One dollar bought ${n(`₹${formatNumber(fx.price, { currency: 'INR' })}`)}${rupee}.`);
    }
    const gold = byKey.gold;
    const brent = byKey.brent;
    const tail = [];
    if (gold?.price != null) {
        const chg = changeSpan(gold.change_pct);
        tail.push(`gold was ${n(`₹${formatNumber(gold.price, { currency: 'INR', digits: 0 })}`)} for 10 grams${chg ? ` (${chg})` : ''}`);
    }
    if (brent?.price != null) {
        const chg = changeSpan(brent.change_pct);
        tail.push(`Brent crude ended at ${n(`$${formatNumber(brent.price)}`)} a barrel${chg ? ` (${chg})` : ''}`);
    }
    if (tail.length) {
        const s = tail.join(', and ');
        parts.push(`${s.charAt(0).toUpperCase()}${s.slice(1)}.`);
    }
    return parts.join(' ') || 'Market prices are unavailable right now.';
}

function sparkline(values) {
    const v = (values || []).filter((x) => x !== null && x !== undefined);
    if (v.length < 2) return '<svg class="spark" aria-hidden="true"></svg>';
    const W = 96, H = 28, pad = 3;
    const min = Math.min(...v), max = Math.max(...v);
    const span = max - min || 1;
    const pts = v.map((y, i) => [
        (i / (v.length - 1)) * W,
        pad + (1 - (y - min) / span) * (H - pad * 2),
    ]);
    const color = v[v.length - 1] >= v[0] ? COLORS.gain : COLORS.loss;
    const [lx, ly] = pts[pts.length - 1];
    return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
        <polyline points="${pts.map((p) => p.map((x) => x.toFixed(1)).join(',')).join(' ')}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
        <circle cx="${lx.toFixed(1)}" cy="${ly.toFixed(1)}" r="2.2" fill="${color}"/>
    </svg>`;
}

const UNIT_LABELS = {
    nifty: 'Index points',
    usdinr: 'Rupees per dollar',
    gold: 'Per 10 g, international price*',
    silver: 'Per 1 kg, international price*',
    brent: 'Per barrel',
    sp500: 'US close',
    nasdaq100: 'US close',
};

const PRICE_NOTE = '<li class="market-note">*Converted from international futures prices. Indian prices are higher because they include import duty and GST. The change shown is for the dollar price.</li>';

function marketRow(a) {
    const unit = UNIT_LABELS[a.key] || a.unit;
    const when = a.group === 'world' && a.as_of
        ? `, ${parseDay(a.as_of).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}`
        : '';
    return `
            <li class="market">
                <div>
                    <div class="market-name">${escapeHTML(a.label)}</div>
                    <div class="market-unit">${escapeHTML(unit + when)}</div>
                </div>
                ${sparkline(a.spark)}
                <div class="market-price num">${a.price === null ? '<span class="muted">Unavailable</span>' : `${escapeHTML(a.prefix)}${formatNumber(a.price, { currency: a.prefix })}`}</div>
                <div class="market-change num ${directionClass(a.change_pct)}">${signedPct(a.change_pct)}</div>
            </li>`;
}

async function loadToday() {
    state.loaded.today = true;
    const list = $('markets');
    try {
        const data = await getJSON('/api/commodities');
        const byKey = Object.fromEntries(data.assets.map((a) => [a.key, a]));

        const asOf = byKey.nifty?.as_of || data.assets.find((a) => a.as_of)?.as_of;
        $('today-dateline').textContent = asOf ? `Close of ${formatDay(asOf, true)}` : 'Latest close';
        $('today-heading').innerHTML = marketSentence(byKey);

        const home = data.assets.filter((a) => a.group !== 'world');
        const world = data.assets.filter((a) => a.group === 'world');
        list.innerHTML = home.map(marketRow).join('') + PRICE_NOTE
            + (world.length ? '<li class="market-group">World markets<span>S&amp;P 500: the 500 largest US companies. Nasdaq-100: big US tech.</span></li>' + world.map(marketRow).join('') : '');

        setLink('today-source', data.source);

        const aiEl = $('today-ai');
        try {
            const { text, model } = await explain('/api/ai/today');
            renderMarkdown(aiEl, text);
            tagModel('today', model);
        } catch (err) {
            console.error('AI error (today):', err);
            showError(aiEl, aiErrorMessage(err));
        }
    } catch (err) {
        console.error(err);
        state.loaded.today = false; // allow a retry on the next visit
        $('today-heading').textContent = 'Market prices are unavailable right now.';
        list.innerHTML = `<li class="empty">${escapeHTML(err.message)} Reload the page to try again.</li>`;
        $('today-ai').innerHTML = '<p class="muted">There is nothing to explain until prices load.</p>';
    }
}

/* ------------------------------------------------------------------ news */

async function loadNews() {
    state.loaded.news = true;
    const list = $('headlines');
    const aiEl = $('news-ai');
    try {
        const data = await getJSON('/api/crisis');
        setLink('news-source', data.source);

        if (!data.news.length) {
            list.innerHTML = '<li class="empty">No headlines from the past few days. Check back later.</li>';
            aiEl.innerHTML = '<p class="muted">There is nothing to explain yet.</p>';
            return;
        }

        list.innerHTML = data.news.map((item) => `
            <li class="headline">
                <div>
                    <a href="${escapeHTML(item.link)}" target="_blank" rel="noopener noreferrer">${escapeHTML(item.title)}</a>
                    <small>${escapeHTML(item.source)}${item.published ? `, <time datetime="${escapeHTML(item.published)}" title="${escapeHTML(formatDateTime(item.published))}">${escapeHTML(formatAge(item.published))}</time>` : ''}</small>
                </div>
            </li>`).join('');

        try {
            const { text, model, crisis } = await explain('/api/ai/news');
            if (crisis) {
                $('crisis-title').textContent = `Possible crisis: ${crisis}`;
                $('crisis-notice').hidden = false;
            }
            renderMarkdown(aiEl, text || 'Nothing notable in the latest headlines.');
            tagModel('news', model);
        } catch (err) {
            console.error('AI error (news):', err);
            showError(aiEl, aiErrorMessage(err));
        }
    } catch (err) {
        console.error(err);
        state.loaded.news = false;
        list.innerHTML = `<li class="empty">${escapeHTML(err.message)} Reload the page to try again.</li>`;
        aiEl.innerHTML = '<p class="muted">There is nothing to explain until headlines load.</p>';
    }
}

/* ----------------------------------------------------------------- stock */

function setPressed(selector, attr, value) {
    document.querySelectorAll(selector).forEach((b) => b.setAttribute('aria-pressed', String(b.dataset[attr] === value)));
}

function money(value, data, digits = 2) {
    return value === null || value === undefined ? '—' : `${data.currency_symbol}${formatNumber(value, { currency: data.currency, digits })}`;
}

function resizeChart() {
    const el = $('chart');
    if (state.chart && el.clientWidth > 0) state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
}

function timeToISO(t) {
    if (typeof t === 'string') return t;
    if (t && typeof t === 'object') return `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
    if (typeof t === 'number') return new Date(t * 1000).toISOString().slice(0, 10);
    return '';
}

const HOVER_HINT = window.matchMedia('(hover: none)').matches
    ? "Touch the chart to see a day's price"
    : "Hover over the chart to see a day's price";

function drawChart(data, up) {
    const el = $('chart');
    if (state.chart) { state.chart.remove(); state.chart = null; }
    const legend = $('chart-hover');
    legend.textContent = HOVER_HINT;
    if (!window.LightweightCharts) {
        el.innerHTML = '<p class="empty">The chart library did not load. Reload the page to try again.</p>';
        return;
    }
    el.innerHTML = '';
    const points = data.chart.filter((p) => p.value !== null);
    const line = up === false ? COLORS.loss : COLORS.gain;
    const tint = up === false ? '255, 123, 112' : '63, 208, 143';

    state.chart = LightweightCharts.createChart(el, {
        width: el.clientWidth,
        height: el.clientHeight || 340,
        layout: { background: { type: 'solid', color: 'transparent' }, textColor: COLORS.slate, fontFamily: 'Anek, system-ui, sans-serif', fontSize: 12 },
        grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(255, 255, 255, 0.06)' } },
        rightPriceScale: { borderVisible: false },
        timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
        crosshair: {
            vertLine: { color: COLORS.slate, labelBackgroundColor: COLORS.label, style: 3 },
            horzLine: { color: COLORS.slate, labelBackgroundColor: COLORS.label, style: 3 },
        },
        localization: { priceFormatter: (p) => money(p, data) },
        handleScroll: false,
        handleScale: false,
    });
    state.series = state.chart.addAreaSeries({
        lineColor: line,
        lineWidth: 2,
        topColor: `rgba(${tint}, 0.22)`,
        bottomColor: `rgba(${tint}, 0.01)`,
        priceLineVisible: false,
        lastValueVisible: true,
    });
    state.series.setData(points);
    state.chart.timeScale().fitContent();

    const start = points[0]?.value;
    state.chart.subscribeCrosshairMove((param) => {
        const point = param.time ? param.seriesData.get(state.series) : null;
        if (!point || !param.point) { legend.textContent = HOVER_HINT; return; }
        const pct = start ? ((point.value - start) / start) * 100 : null;
        legend.innerHTML = `<strong class="num">${escapeHTML(money(point.value, data))}</strong> on ${escapeHTML(formatDay(timeToISO(param.time)))}`
            + (pct === null ? '' : `, <span class="${directionClass(pct)}">${signedPct(pct, 1)}</span> since the start of the chart`);
    });
}

function renderRange(data) {
    const el = $('range');
    const { low_52w: low, high_52w: high, current_price: price } = data;
    if (low === null || high === null || price === null || high <= low) {
        el.innerHTML = '<p class="empty">Not enough price history for a 52-week range.</p>';
        return;
    }
    const pct = Math.min(100, Math.max(0, ((price - low) / (high - low)) * 100));
    let sentence;
    if (pct >= 95) sentence = `At ${money(price, data)}, it is close to its highest price of the past year.`;
    else if (pct <= 5) sentence = `At ${money(price, data)}, it is close to its lowest price of the past year.`;
    else sentence = `At ${money(price, data)}, it is ${Math.round(pct)}% of the way from the year's low to its high.`;

    el.innerHTML = `
        <div class="range-track" role="img" aria-label="${escapeHTML(sentence)}">
            <div class="range-fill" style="width: ${pct.toFixed(1)}%"></div>
            <div class="range-dot" style="left: ${pct.toFixed(1)}%"></div>
        </div>
        <div class="range-ends num">
            <div><strong>${escapeHTML(money(low, data))}</strong>52-week low</div>
            <div><strong>${escapeHTML(money(high, data))}</strong>52-week high</div>
        </div>
        <p class="range-sentence">${escapeHTML(sentence)}</p>`;
}

/** Plain statistics over the chart period, computed from the closes we already have. */
function periodStats(points) {
    const v = points.filter((p) => p.value !== null);
    if (v.length < 2) return null;
    let hi = v[0], lo = v[0], bestUp = null, bestDown = null, absSum = 0;
    for (let i = 1; i < v.length; i++) {
        if (v[i].value > hi.value) hi = v[i];
        if (v[i].value < lo.value) lo = v[i];
        const pct = ((v[i].value - v[i - 1].value) / v[i - 1].value) * 100;
        absSum += Math.abs(pct);
        if (!bestUp || pct > bestUp.pct) bestUp = { pct, time: v[i].time };
        if (!bestDown || pct < bestDown.pct) bestDown = { pct, time: v[i].time };
    }
    return { hi, lo, bestUp, bestDown, typical: absSum / (v.length - 1) };
}

function renderStats(data) {
    const s = periodStats(data.chart);
    const el = $('stats');
    if (!s) { el.innerHTML = ''; return; }
    const label = data.period_label;
    const item = (dt, dd, sub, cls = '') => `<div class="stat"><dt>${escapeHTML(dt)}</dt><dd class="num ${cls}">${escapeHTML(dd)}<small>${escapeHTML(sub)}</small></dd></div>`;
    el.innerHTML = [
        item(`Highest close, ${label}`, money(s.hi.value, data), formatDay(s.hi.time)),
        item(`Lowest close, ${label}`, money(s.lo.value, data), formatDay(s.lo.time)),
        item('Biggest one-day rise', signedPct(s.bestUp.pct), formatDay(s.bestUp.time), s.bestUp.pct >= 0 ? 'gain' : ''),
        item('Biggest one-day fall', signedPct(s.bestDown.pct), formatDay(s.bestDown.time), s.bestDown.pct < 0 ? 'loss' : ''),
        item('Typical daily move', `${s.typical.toFixed(2)}%`, 'Average size of a day\'s change, up or down'),
    ].join('');
}

async function generateStockSummary() {
    const data = state.stock;
    if (!data) return;
    const el = $('stock-ai');
    const sourcesEl = $('stock-ai-sources');
    const requestId = state.stockRequest;
    showSkeleton(el);
    sourcesEl.hidden = true;
    tagModel('stock', null);
    try {
        const { text, model, sources } = await explain(
            `/api/ai/stock/${encodeURIComponent(data.ticker)}?period=${data.period}`,
        );
        if (requestId !== state.stockRequest) return; // a newer stock was loaded meanwhile
        renderMarkdown(el, linkCitations(text, sources));
        renderSources(sourcesEl, sources);
        tagModel('stock', model);
    } catch (err) {
        if (requestId !== state.stockRequest) return;
        console.error('AI error (stock):', err);
        showError(el, aiErrorMessage(err));
    }
}

async function loadStock() {
    const ticker = $('ticker-input').value.trim().toUpperCase();
    if (!ticker) return;

    state.abort?.abort();
    state.abort = new AbortController();
    const requestId = ++state.stockRequest;

    $('stock-error').hidden = true;
    $('stock-body').hidden = true;
    $('stock-loading').hidden = false;

    try {
        const data = await getJSON(`/api/stock/${encodeURIComponent(ticker)}?period=${state.period}`, { signal: state.abort.signal });
        if (requestId !== state.stockRequest) return;
        state.stock = data;

        $('stock-loading').hidden = true;
        $('stock-body').hidden = false;

        $('stock-ticker').textContent = data.ticker;
        $('stock-price').textContent = money(data.current_price, data);
        $('stock-asof').textContent = `Close of ${formatDay(data.as_of)}${data.currency ? `, in ${data.currency}` : ''}`;

        const periodEl = $('stock-change-period');
        periodEl.textContent = `${signedPct(data.period_change_pct)} over ${data.period_label}`;
        periodEl.className = `num ${directionClass(data.period_change_pct)}`;
        const dayEl = $('stock-change-day');
        dayEl.textContent = `${signedPct(data.day_change_pct)} on the last trading day`;
        dayEl.className = `day num ${directionClass(data.day_change_pct)}`;

        $('stock-name').textContent = data.name || '';
        if (state.chatTicker !== data.ticker) resetChat(data);
        setLink('stock-source', data.source);
        $('stock-source').textContent = `Prices from ${data.source.name}`;

        drawChart(data, data.period_change_pct === null ? null : data.period_change_pct >= 0);
        renderRange(data);
        renderStats(data);
        generateStockSummary();
    } catch (err) {
        if (err.name === 'AbortError' || requestId !== state.stockRequest) return;
        $('stock-loading').hidden = true;
        const errEl = $('stock-error');
        errEl.hidden = false;
        errEl.textContent = `${err.message} Check the symbol, or add .NS for NSE or .BO for BSE.`;
    }
}

/* ------------------------------------------------------------------ ask */

const SUGGESTIONS = [
    'How risky is this stock?',
    'Why has the price moved recently?',
    'How has it done against the index?',
    'Is it expensive right now?',
    'What should I keep an eye on?',
];

/** Turn [n] citations into small links to the cited article. */
function linkCitations(text, sources = []) {
    const byN = Object.fromEntries((sources || []).map((s) => [s.n, s.link]));
    return text.replace(/\[(\d{1,2})\]/g, (match, n) => (byN[n] ? `[${n}](${byN[n]} "cite")` : match));
}

function renderSources(el, sources) {
    if (!sources || !sources.length) { el.hidden = true; el.replaceChildren(); return; }
    el.innerHTML = sources.map((s) => `
        <li><span class="n">${s.n}</span><div>
            <a href="${escapeHTML(s.link)}" target="_blank" rel="noopener noreferrer">${escapeHTML(s.title)}</a>
            <small>${escapeHTML(s.source)}${s.published ? `, ${escapeHTML(formatAge(s.published))}` : ''}</small>
        </div></li>`).join('');
    el.hidden = false;
}

function usedSummary(used) {
    if (!used) return '';
    const parts = ['prices and trend'];
    if (used.benchmark) parts.push(`the ${used.benchmark}`);
    if (used.fundamentals) parts.push('fundamentals');
    parts.push(used.news ? `${used.news} recent news ${used.news === 1 ? 'item' : 'items'}` : 'no recent news');
    return `Based on ${parts.slice(0, -1).join(', ')} and ${parts.at(-1)}.`;
}

function checkLinks(ticker) {
    const q = encodeURIComponent(ticker);
    let tv = ticker;
    if (tv.endsWith('.NS')) tv = `NSE-${tv.slice(0, -3)}`;
    else if (tv.endsWith('.BO')) tv = `BSE-${tv.slice(0, -3)}`;
    const links = [
        ['Yahoo Finance', `https://finance.yahoo.com/quote/${q}`],
        ['TradingView', `https://www.tradingview.com/symbols/${encodeURIComponent(tv)}/`],
    ];
    if (/\.(NS|BO)$/.test(ticker)) {
        links.push(['Screener.in', `https://www.screener.in/company/${encodeURIComponent(ticker.replace(/\.(NS|BO)$/, ''))}/`]);
    }
    return links.map(([name, url]) => `<a href="${escapeHTML(url)}" target="_blank" rel="noopener noreferrer">${name}</a>`);
}

function resetChat(data) {
    state.chat = [];
    state.chatTicker = data ? data.ticker : null;
    $('ask-title').textContent = data ? `Ask about ${data.name || data.ticker}` : 'Ask about this stock';
    if (data) {
        const links = checkLinks(data.ticker);
        $('ask-foot').innerHTML = `The AI can be wrong, and none of this is investment advice. Check for yourself on ${links.slice(0, -1).join(', ')} or ${links.at(-1)}.`;
    }
    renderChat();
}

function renderChat() {
    const thread = $('thread');
    thread.innerHTML = state.chat.map((turn, i) => {
        let answer;
        if (turn.pending) {
            answer = '<p class="turn-status">Reading the prices, trend and recent news…</p>';
        } else if (turn.error) {
            answer = `<p class="error-line">${escapeHTML(turn.error)}</p>`;
        } else {
            answer = `<div class="reading" data-turn="${i}"></div>
                <ol class="sources" data-sources="${i}" hidden></ol>
                <p class="turn-meta">${escapeHTML(usedSummary(turn.used))} Written by ${escapeHTML(turn.model)}; it can be wrong.</p>`;
        }
        return `<li class="turn"><p class="turn-q">${escapeHTML(turn.question)}</p><div class="turn-a">${answer}</div></li>`;
    }).join('');
    // Markdown goes in after the skeleton HTML so it can be sanitized element by element.
    state.chat.forEach((turn, i) => {
        if (turn.pending || turn.error) return;
        renderMarkdown(thread.querySelector(`[data-turn="${i}"]`), linkCitations(turn.answer, turn.sources));
        renderSources(thread.querySelector(`[data-sources="${i}"]`), turn.sources);
    });

    const asked = new Set(state.chat.map((t) => t.question));
    const chips = SUGGESTIONS.filter((q) => !asked.has(q)).slice(0, state.chat.length ? 3 : 5);
    $('ask-chips').innerHTML = chips.map((q) => `<button type="button" class="chip">${escapeHTML(q)}</button>`).join('');
    $('ask-chips').querySelectorAll('.chip').forEach((chip) => chip.addEventListener('click', () => askStockQuestion(chip.textContent)));
    $('ask-reset').hidden = state.chat.length === 0;
    $('ask-submit').disabled = state.asking;
}

async function askStockQuestion(preset) {
    const input = $('question-input');
    const question = (preset || input.value).trim();
    const data = state.stock;
    if (!question || !data || state.asking) return;

    const history = state.chat
        .filter((t) => !t.pending && !t.error)
        .slice(-3)
        .map((t) => ({ question: t.question, answer: t.answer }));
    const turn = { question, pending: true };
    state.chat.push(turn);
    state.asking = true;
    input.value = '';
    renderChat();
    const requestId = state.stockRequest;

    try {
        const result = await explain(`/api/ai/ask/${encodeURIComponent(data.ticker)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question, period: data.period, history }),
        });
        if (requestId !== state.stockRequest) return;
        Object.assign(turn, { pending: false, answer: result.text, sources: result.sources, used: result.used, model: result.model });
    } catch (err) {
        if (requestId !== state.stockRequest) return;
        console.error('AI error (question):', err);
        Object.assign(turn, { pending: false, error: aiErrorMessage(err) });
    } finally {
        state.asking = false;
        if (requestId === state.stockRequest) {
            renderChat();
            $('thread').lastElementChild?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
    }
}

/* ---------------------------------------------------------------- compare */

const CMP_COLORS = ['#9C8CFF', '#F2B84B'];
const CMP_CLASSES = ['cmp-a', 'cmp-b'];

function shortName(s) {
    return (s.name || s.ticker).replace(/\s+(Limited|Ltd\.?|Inc\.?|Corporation|Corp\.?|PLC)$/i, '');
}

/** "TCS" from "TCS.NS": short enough for chart labels and table headers. */
function shortTicker(s) {
    return s.ticker.replace(/\.(NS|BO)$/i, '');
}

async function loadCompare() {
    state.loaded.compare = true;
    const a = $('cmp-a').value.trim();
    const b = $('cmp-b').value.trim();
    const err = $('cmp-error');
    err.hidden = true;
    if (!a || !b) { err.textContent = 'Enter two stocks to compare.'; err.hidden = false; return; }
    if (a.toUpperCase() === b.toUpperCase()) { err.textContent = 'Pick two different stocks to compare.'; err.hidden = false; return; }

    const req = ++state.cmpRequest;
    const qs = `a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}&period=${state.cmpPeriod}`;
    $('cmp-body').setAttribute('aria-busy', 'true');
    try {
        const data = await getJSON(`/api/compare?${qs}`);
        if (req !== state.cmpRequest) return;
        state.cmp = data;
        $('cmp-body').hidden = false;
        renderCompare(data);
    } catch (e) {
        if (req !== state.cmpRequest) return;
        err.textContent = e.message;
        err.hidden = false;
        return;
    } finally {
        if (req === state.cmpRequest) $('cmp-body').removeAttribute('aria-busy');
    }

    const aiEl = $('cmp-ai');
    showSkeleton(aiEl);
    try {
        const { text, model } = await explain(`/api/ai/compare?${qs}`);
        if (req !== state.cmpRequest) return;
        renderMarkdown(aiEl, text);
        tagModel('compare', model);
    } catch (e) {
        if (req !== state.cmpRequest) return;
        showError(aiEl, aiErrorMessage(e));
    }
}

function renderCompare(data) {
    const [a, b] = data.stocks;
    const w = data.window;

    $('cmp-heads').innerHTML = data.stocks.map((s, i) => `
        <div class="cmp-head ${CMP_CLASSES[i]}">
            <div class="quote-ticker">${escapeHTML(s.ticker)}<span class="quote-name">${escapeHTML(s.name)}</span></div>
            <div class="price num">${escapeHTML(money(s.price, s))}</div>
            <div class="move num ${directionClass(s.stats.return_pct)}">${signedPct(s.stats.return_pct)} <span class="muted">since ${escapeHTML(formatDay(w.start))}</span></div>
        </div>`).join('');

    const win = $('cmp-window');
    win.classList.toggle('warn', Boolean(w.short_history));
    const when = w.short_history
        ? `Both measured from ${formatDay(w.start)}, when the newer stock's trading history starts. That is shorter than the ${data.period_label} you picked.`
        : `Both measured over the same dates: ${formatDay(w.start)} to ${formatDay(w.end)}.`;
    win.textContent = when + (data.same_currency ? '' : ' Prices are in different currencies, so compare the % figures.');

    renderCompareChart(data);
    renderCompareTable(a, b);
}

function renderCompareChart(data) {
    const el = $('cmp-chart');
    if (state.cmpChart) { state.cmpChart.remove(); state.cmpChart = null; }
    if (!window.LightweightCharts) {
        el.innerHTML = '<p class="empty">The chart library did not load. Reload the page to try again.</p>';
        return;
    }
    el.innerHTML = '';
    const pct = (v) => `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(1)}%`;
    const chart = LightweightCharts.createChart(el, {
        width: el.clientWidth,
        height: el.clientHeight || 340,
        layout: { background: { type: 'solid', color: 'transparent' }, textColor: COLORS.slate, fontFamily: 'Anek, system-ui, sans-serif', fontSize: 12 },
        grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(255, 255, 255, 0.06)' } },
        rightPriceScale: { borderVisible: false },
        timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
        crosshair: {
            vertLine: { color: COLORS.slate, labelBackgroundColor: COLORS.label, style: 3 },
            horzLine: { color: COLORS.slate, labelBackgroundColor: COLORS.label, style: 3 },
        },
        localization: { priceFormatter: pct },
        handleScroll: false,
        handleScale: false,
    });
    const series = data.stocks.map((s, i) => {
        const line = chart.addLineSeries({ color: CMP_COLORS[i], lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: shortTicker(s) });
        line.setData(s.series);
        return line;
    });
    series[0].createPriceLine({ price: 0, color: 'rgba(255, 255, 255, 0.25)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
    chart.timeScale().fitContent();

    const hover = $('cmp-hover');
    const resting = hover.textContent;
    chart.subscribeCrosshairMove((param) => {
        if (!param.time) { hover.textContent = resting; return; }
        const parts = data.stocks.map((s, i) => {
            const p = param.seriesData.get(series[i]);
            return p ? `${shortTicker(s)} ${pct(p.value)}` : null;
        }).filter(Boolean);
        hover.textContent = `${formatDay(timeToISO(param.time))}: ${parts.join(' · ')}`;
    });
    state.cmpChart = chart;
    if (!state.cmpResize) {
        state.cmpResize = new ResizeObserver(() => {
            const box = $('cmp-chart');
            if (state.cmpChart && box.clientWidth > 0) state.cmpChart.applyOptions({ width: box.clientWidth, height: box.clientHeight });
        });
        state.cmpResize.observe(el);
    }
}

function fundamentalCell(key, s) {
    const v = s.fundamentals[key];
    if (v === undefined || v === null) return '<span class="muted">—</span>';
    if (key === 'marketCap') {
        const sym = s.currency_symbol;
        if (s.currency === 'INR') {
            const cr = v / 1e7;
            return cr >= 1e5 ? `${sym}${(cr / 1e5).toFixed(2)} lakh cr` : `${sym}${formatNumber(cr, { currency: 'INR', digits: 0 })} cr`;
        }
        if (v >= 1e12) return `${sym}${(v / 1e12).toFixed(2)} trillion`;
        if (v >= 1e9) return `${sym}${(v / 1e9).toFixed(1)} billion`;
        return `${sym}${(v / 1e6).toFixed(0)} million`;
    }
    if (key === 'profitMargins' || key === 'revenueGrowth') return `${(v * 100).toFixed(1)}%`;
    if (key === 'dividend_yield_pct') return `${v.toFixed(2)}%`;
    if (key === 'sector') return escapeHTML(v);
    return Number(v).toFixed(2);
}

function renderCompareTable(a, b) {
    const pair = [a, b];
    const row = (label, cell, hint = '') => `<tr><th scope="row">${label}${hint ? `<small>${hint}</small>` : ''}</th>${pair.map(cell).join('')}</tr>`;
    const pctCell = (key, colour = false) => (s) => {
        const v = s.stats[key];
        return `<td class="${colour ? directionClass(v) : ''}">${signedPct(v)}</td>`;
    };
    const head = `<thead><tr><th></th>${pair.map((s, i) => `<th scope="col" title="${escapeHTML(s.name)}"><span class="cmp-key ${CMP_CLASSES[i]}"></span>${escapeHTML(shortTicker(s))}</th>`).join('')}</tr></thead>`;
    const rows = [
        '<tr class="group"><th colspan="3">Growth and ups and downs</th></tr>',
        row('Growth over this window', pctCell('return_pct', true)),
        row('Typical daily move', (s) => `<td>${s.stats.typical_daily_move_pct == null ? '—' : `${s.stats.typical_daily_move_pct.toFixed(2)}%`}</td>`, 'Average size of a day\'s change'),
        row('Deepest fall from a high', pctCell('max_drawdown_pct', true), 'Biggest drop before it recovered'),
        row('Best day', pctCell('best_day_pct', true)),
        row('Worst day', pctCell('worst_day_pct', true)),
        row('Up days', (s) => `<td>${s.stats.up_days_pct == null ? '—' : `${s.stats.up_days_pct}%`}</td>`),
    ];
    const fkeys = [
        ['trailingPE', 'P/E ratio', 'Price ÷ last year\'s profit per share'],
        ['priceToBook', 'Price to book', ''],
        ['dividend_yield_pct', 'Dividend yield', 'Yearly dividend ÷ price'],
        ['profitMargins', 'Profit margin', ''],
        ['revenueGrowth', 'Revenue growth', 'Year on year'],
        ['marketCap', 'Company size', 'Market value of all shares'],
        ['sector', 'Sector', ''],
    ];
    const anyF = fkeys.some(([k]) => pair.some((s) => s.fundamentals[k] !== undefined));
    if (anyF) {
        rows.push('<tr class="group"><th colspan="3">Price tags and business</th></tr>');
        fkeys.forEach(([k, label, hint]) => {
            if (pair.some((s) => s.fundamentals[k] !== undefined)) rows.push(row(label, (s) => `<td>${fundamentalCell(k, s)}</td>`, hint));
        });
    }
    $('cmp-table').innerHTML = head + `<tbody>${rows.join('')}</tbody>`;
}

function setupCompare() {
    $('compare-form').addEventListener('submit', (e) => { e.preventDefault(); loadCompare(); });
    document.querySelectorAll('[data-pair]').forEach((chip) => chip.addEventListener('click', () => {
        const [x, y] = chip.dataset.pair.split(',');
        $('cmp-a').value = x;
        $('cmp-b').value = y;
        loadCompare();
    }));
    document.querySelectorAll('[data-cperiod]').forEach((btn) => btn.addEventListener('click', () => {
        state.cmpPeriod = btn.dataset.cperiod;
        setPressed('[data-cperiod]', 'cperiod', state.cmpPeriod);
        if (state.loaded.compare) loadCompare();
    }));
    setPressed('[data-cperiod]', 'cperiod', state.cmpPeriod);
    // Picking a suggestion fills that box; it compares once both boxes are filled.
    const maybeRun = () => { if ($('cmp-a').value.trim() && $('cmp-b').value.trim()) loadCompare(); };
    setupAutocomplete('cmp-a', 'cmp-a-sug', maybeRun);
    setupAutocomplete('cmp-b', 'cmp-b-sug', maybeRun);
}

/* ------------------------------------------------- floating Ask AI panel */

const MARKET_SUGGESTIONS = [
    'Why did gold move today?',
    'What do US markets mean for India today?',
    'Is the rupee getting weaker?',
    'Which headline matters most for me?',
];

function currentView() {
    return VIEWS.find((v) => !$(`view-${v}`).hidden) || 'today';
}

/** Stocks tab with a stock loaded: jump to its Ask box. Anywhere else: open the market chat. */
function onAskFab() {
    if (currentView() === 'stock' && state.stock) {
        document.querySelector('.ask').scrollIntoView({ behavior: 'smooth', block: 'center' });
        $('question-input').focus({ preventScroll: true });
        return;
    }
    openMarketPanel();
}

function openMarketPanel() {
    $('ask-panel').hidden = false;
    $('ask-fab').setAttribute('aria-expanded', 'true');
    renderMarketChat();
    $('market-input').focus();
}

function hideMarketPanel() {
    $('ask-panel').hidden = true;
    $('ask-fab').setAttribute('aria-expanded', 'false');
    updateFabLabel();
    $('ask-fab').focus();
}

/** Minimise: hide the panel, keep the conversation. */
function minimiseMarketPanel() {
    hideMarketPanel();
}

/** Close: hide the panel and start fresh next time. An answer still on its way is dropped. */
function closeMarketPanel() {
    state.marketChat = [];
    state.marketAsking = false;
    state.marketChatId += 1;
    $('market-input').value = '';
    renderMarketChat();
    hideMarketPanel();
}

function updateFabLabel() {
    const kept = state.marketChat.length > 0;
    $('ask-fab-label').textContent = kept ? 'Continue chat' : 'Ask AI';
    $('ask-fab').classList.toggle('has-chat', kept);
}

function renderMarketChat() {
    const thread = $('market-thread');
    const chat = state.marketChat;
    thread.innerHTML = chat.map((turn, i) => {
        let answer;
        if (turn.pending) answer = '<p class="turn-status">Reading today\'s prices and headlines…</p>';
        else if (turn.error) answer = `<p class="error-line">${escapeHTML(turn.error)}</p>`;
        else {
            answer = `<div class="reading" data-mturn="${i}"></div>
                <ol class="sources" data-msources="${i}" hidden></ol>`;
        }
        return `<li class="turn"><p class="turn-q">${escapeHTML(turn.question)}</p><div class="turn-a">${answer}</div></li>`;
    }).join('');
    chat.forEach((turn, i) => {
        if (turn.pending || turn.error) return;
        renderMarkdown(thread.querySelector(`[data-mturn="${i}"]`), linkCitations(turn.answer, turn.sources));
        renderSources(thread.querySelector(`[data-msources="${i}"]`), turn.sources);
    });
    const asked = new Set(chat.map((t) => t.question));
    const chips = MARKET_SUGGESTIONS.filter((q) => !asked.has(q)).slice(0, chat.length ? 2 : 4);
    $('market-chips').innerHTML = chips.map((q) => `<button type="button" class="chip">${escapeHTML(q)}</button>`).join('');
    $('market-chips').querySelectorAll('.chip').forEach((chip) => chip.addEventListener('click', () => askMarketQuestion(chip.textContent)));
    $('market-submit').disabled = state.marketAsking;
}

async function askMarketQuestion(preset) {
    const input = $('market-input');
    const question = (preset || input.value).trim();
    if (question.length < 2 || state.marketAsking) return;
    const history = state.marketChat
        .filter((t) => !t.pending && !t.error)
        .slice(-3)
        .map((t) => ({ question: t.question, answer: t.answer }));
    const turn = { question, pending: true };
    state.marketChat.push(turn);
    state.marketAsking = true;
    input.value = '';
    renderMarketChat();
    $('market-thread').lastElementChild?.scrollIntoView({ block: 'nearest' });
    const chatId = state.marketChatId;
    try {
        const result = await explain('/api/ai/ask-market', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question, history }),
        });
        Object.assign(turn, { pending: false, answer: result.text, sources: result.sources, model: result.model });
    } catch (err) {
        console.error('AI error (market question):', err);
        Object.assign(turn, { pending: false, error: aiErrorMessage(err) });
    } finally {
        if (chatId === state.marketChatId) { // the chat wasn't closed while we waited
            state.marketAsking = false;
            renderMarketChat();
            $('market-thread').lastElementChild?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
    }
}

function setupAskFab() {
    $('ask-fab').addEventListener('click', onAskFab);
    $('ask-panel-close').addEventListener('click', closeMarketPanel);
    $('ask-panel-min').addEventListener('click', minimiseMarketPanel);
    $('market-form').addEventListener('submit', (e) => { e.preventDefault(); askMarketQuestion(); });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !$('ask-panel').hidden) minimiseMarketPanel(); // never wipes a chat by accident
    });
}

/* ---------------------------------------------------------- autocomplete */

/** Company-name suggestions under a ticker box. onChoose runs after a pick. */
function setupAutocomplete(inputId = 'ticker-input', boxId = 'suggestions', onChoose = null) {
    const input = $(inputId);
    const box = $(boxId);
    let timer = null;
    let items = [];
    let highlighted = -1;
    let latestQuery = '';

    const close = () => {
        box.hidden = true;
        input.setAttribute('aria-expanded', 'false');
        input.removeAttribute('aria-activedescendant');
        highlighted = -1;
    };

    const choose = (item) => {
        input.value = item.symbol;
        close();
        if (onChoose) { onChoose(item); return; }
        state.loaded.stock = true;
        loadStock();
    };

    const highlight = (index) => {
        highlighted = index;
        [...box.children].forEach((el, i) => el.setAttribute('aria-selected', String(i === index)));
        if (index >= 0) input.setAttribute('aria-activedescendant', `${boxId}-${index}`);
    };

    input.addEventListener('input', () => {
        clearTimeout(timer);
        const query = input.value.trim();
        if (!query) { close(); box.replaceChildren(); return; }
        timer = setTimeout(async () => {
            latestQuery = query;
            try {
                const results = await getJSON(`/api/search?q=${encodeURIComponent(query)}`);
                if (query !== latestQuery) return; // a newer query is in flight
                items = results || [];
                box.replaceChildren(...items.map((item, i) => {
                    const row = document.createElement('div');
                    row.className = 'suggestion';
                    row.id = `${boxId}-${i}`;
                    row.setAttribute('role', 'option');
                    row.setAttribute('aria-selected', 'false');
                    const sym = document.createElement('b');
                    sym.textContent = item.symbol;
                    const name = document.createElement('span');
                    name.textContent = item.name;
                    const exch = document.createElement('small');
                    exch.textContent = item.exchange;
                    row.append(sym, name, exch);
                    row.addEventListener('mousedown', (e) => { e.preventDefault(); choose(item); });
                    row.addEventListener('mouseenter', () => highlight(i));
                    return row;
                }));
                if (items.length) {
                    box.hidden = false;
                    input.setAttribute('aria-expanded', 'true');
                    highlighted = -1;
                } else {
                    close();
                }
            } catch (err) {
                console.error('Search error:', err);
            }
        }, 250);
    });

    input.addEventListener('keydown', (e) => {
        const open = !box.hidden;
        if (e.key === 'ArrowDown' && open) { e.preventDefault(); highlight(Math.min(highlighted + 1, items.length - 1)); }
        else if (e.key === 'ArrowUp' && open) { e.preventDefault(); highlight(Math.max(highlighted - 1, 0)); }
        else if (e.key === 'Enter' && open && highlighted >= 0) { e.preventDefault(); choose(items[highlighted]); }
        else if (e.key === 'Escape') close();
    });

    input.addEventListener('blur', () => setTimeout(close, 100));
}

/* ------------------------------------------------------------------ init */

function init() {
    document.querySelectorAll('.tab').forEach((tab) => tab.addEventListener('click', () => showView(tab.dataset.view)));

    document.querySelectorAll('[data-period]').forEach((btn) => btn.addEventListener('click', () => {
        state.period = btn.dataset.period;
        setPressed('[data-period]', 'period', state.period);
        if (state.loaded.stock) loadStock();
    }));
    setPressed('[data-period]', 'period', state.period);


    $('ticker-form').addEventListener('submit', (e) => { e.preventDefault(); state.loaded.stock = true; loadStock(); });
    document.querySelectorAll('.popular [data-ticker]').forEach((chip) => chip.addEventListener('click', () => {
        $('ticker-input').value = chip.dataset.ticker;
        state.loaded.stock = true;
        loadStock();
    }));
    $('question-form').addEventListener('submit', (e) => { e.preventDefault(); askStockQuestion(); });
    setupAskFab();
    $('ask-reset').addEventListener('click', () => { resetChat(state.stock); $('question-input').focus(); });

    setupAutocomplete();
    setupCompare();
    new ResizeObserver(resizeChart).observe($('chart'));

    showView(location.hash.replace('#', ''));
    window.addEventListener('hashchange', () => showView(location.hash.replace('#', '')));
}

document.addEventListener('DOMContentLoaded', init);
