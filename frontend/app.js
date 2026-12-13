'use strict';

/* =========================================================================
 * StockSense India frontend
 * - Market data comes from our FastAPI backend (/api/*).
 * - AI text comes from Claude through Puter.js, called from the browser, so
 *   usage goes on the visitor's Puter account, not the site owner's.
 * ========================================================================= */

// Fallback model list, used until (or if) Puter's live model list loads.
// Model names change over time; the live list from puter.ai.listModels() wins.
const FALLBACK_MODELS = [
    { id: 'claude-sonnet-4-6', name: 'Claude Sonnet 4.6' },
    { id: 'claude-opus-4-7', name: 'Claude Opus 4.7' },
    { id: 'claude-haiku-4-5', name: 'Claude Haiku 4.5' },
];
const DEFAULT_MODEL = 'claude-sonnet-4-6';
const MODEL_STORAGE_KEY = 'stocksense.model';

const COLORS = { ink: '#1F1B3D', slate: '#5A5675', rule: '#D6D1E3', gain: '#0B7353', loss: '#B0362A' };

const VIEWS = ['today', 'stock', 'news'];
const LEGACY_HASHES = { overview: 'today', commodities: 'today', crisis: 'news' };

const state = {
    period: '1mo',
    language: 'english',
    stock: null, // last successful /api/stock response
    stockRequest: 0, // increments on every stock load, so stale responses are ignored
    abort: null,
    loaded: { today: false, news: false, stock: false },
    chart: null,
    series: null,
    modelsRefreshed: false,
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
        el.querySelectorAll('a').forEach((a) => { a.target = '_blank'; a.rel = 'noopener noreferrer'; });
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

function storageGet(key) { try { return localStorage.getItem(key); } catch { return null; } }
function storageSet(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } }

function selectedModel() {
    return $('model-selector').value || DEFAULT_MODEL;
}

function populateModels(models) {
    const select = $('model-selector');
    const wanted = select.value || storageGet(MODEL_STORAGE_KEY) || DEFAULT_MODEL;
    select.replaceChildren(...models.map((m) => new Option(m.name || m.id, m.id)));
    if (models.some((m) => m.id === wanted)) select.value = wanted;
}

/**
 * Replace the fallback list with Claude models Puter currently offers.
 * Called only after a successful AI call, so it never triggers an extra sign-in prompt.
 */
async function refreshModelList() {
    if (state.modelsRefreshed || !window.puter?.ai?.listModels) return;
    state.modelsRefreshed = true;
    try {
        const all = await puter.ai.listModels();
        const claude = (all || [])
            .filter((m) => /claude/i.test(`${m.id} ${m.provider || ''}`))
            .sort((a, b) => String(b.release_date || '').localeCompare(String(a.release_date || '')))
            .slice(0, 8)
            .map((m) => ({ id: m.id, name: m.name || m.id }));
        if (claude.length) populateModels(claude);
    } catch (err) {
        console.info('Could not load the live model list; keeping the fallback list.', err);
    }
}

/** Puter returns Claude text either as content blocks or as a plain string, depending on the model. */
function extractText(response) {
    if (typeof response === 'string') return response;
    const content = response?.message?.content;
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) {
        return content.map((block) => (typeof block === 'string' ? block : block?.text || '')).join('');
    }
    return '';
}

async function askAI(prompt) {
    if (!window.puter?.ai?.chat) throw new Error('Puter.js did not load, so explanations are unavailable');
    const model = selectedModel();
    const response = await puter.ai.chat(prompt, { model, normalize: true });
    const text = extractText(response).trim();
    if (!text) throw new Error('The AI returned an empty answer');
    refreshModelList();
    return { text, model };
}

function aiErrorMessage(err) {
    const msg = String(err?.message || err || 'unknown error');
    return `Couldn't write an explanation: ${msg}. Try again, or choose another model in AI settings.`;
}

function tagModel(target, model) {
    document.querySelectorAll(`[data-ai-model-for="${target}"]`).forEach((el) => {
        el.textContent = model ? `Written by ${model} from the data shown. It can be wrong.` : '';
    });
}

function languageInstruction() {
    return state.language === 'hindi'
        ? 'Respond entirely in Hindi (Devanagari script).'
        : 'Respond entirely in English.';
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
};

async function loadToday() {
    state.loaded.today = true;
    const list = $('markets');
    try {
        const data = await getJSON('/api/commodities');
        const byKey = Object.fromEntries(data.assets.map((a) => [a.key, a]));

        const asOf = byKey.nifty?.as_of || data.assets.find((a) => a.as_of)?.as_of;
        $('today-dateline').textContent = asOf ? `Close of ${formatDay(asOf, true)}` : 'Latest close';
        $('today-heading').innerHTML = marketSentence(byKey);

        list.innerHTML = data.assets.map((a) => `
            <li class="market">
                <div>
                    <div class="market-name">${escapeHTML(a.label)}</div>
                    <div class="market-unit">${escapeHTML(UNIT_LABELS[a.key] || a.unit)}</div>
                </div>
                ${sparkline(a.spark)}
                <div class="market-price num">${a.price === null ? '<span class="muted">Unavailable</span>' : `${escapeHTML(a.prefix)}${formatNumber(a.price, { currency: a.prefix })}`}</div>
                <div class="market-change num ${directionClass(a.change_pct)}">${signedPct(a.change_pct)}</div>
            </li>`).join('')
            + `<li class="market-note">*Converted from international futures prices. Indian prices are higher because they include import duty and GST. The change shown is for the dollar price.</li>`;

        setLink('today-source', data.source);

        const aiEl = $('today-ai');
        try {
            const { text, model } = await askAI(data.ai_prompt);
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
            const { text, model } = await askAI(data.ai_prompt);
            const [firstLine, ...rest] = text.split('\n');
            const crisis = firstLine.match(new RegExp(`${data.markers.crisis}\\s*:?\\s*(.*)`));
            const hasMarker = firstLine.includes(data.markers.crisis) || firstLine.includes(data.markers.no_crisis);
            const body = hasMarker ? rest.join('\n').trim() : text;

            if (crisis) {
                const title = crisis[1].replace(/[[\]]/g, '').trim();
                $('crisis-title').textContent = title ? `Possible crisis: ${title}` : 'Possible crisis flagged';
                $('crisis-notice').hidden = false;
            }
            renderMarkdown(aiEl, body || text);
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
    const tint = up === false ? '176, 54, 42' : '11, 115, 83';

    state.chart = LightweightCharts.createChart(el, {
        width: el.clientWidth,
        height: el.clientHeight || 340,
        layout: { background: { type: 'solid', color: 'transparent' }, textColor: COLORS.slate, fontFamily: 'Anek, system-ui, sans-serif', fontSize: 12 },
        grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(214, 209, 227, 0.7)' } },
        rightPriceScale: { borderVisible: false },
        timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
        crosshair: {
            vertLine: { color: COLORS.slate, labelBackgroundColor: COLORS.ink, style: 3 },
            horzLine: { color: COLORS.slate, labelBackgroundColor: COLORS.ink, style: 3 },
        },
        localization: { priceFormatter: (p) => money(p, data) },
        handleScroll: false,
        handleScale: false,
    });
    state.series = state.chart.addAreaSeries({
        lineColor: line,
        lineWidth: 2,
        topColor: `rgba(${tint}, 0.18)`,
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
    const requestId = state.stockRequest;
    showSkeleton(el);
    tagModel('stock', null);
    try {
        const { text, model } = await askAI(`${data.ai_prompt}\n${languageInstruction()}`);
        if (requestId !== state.stockRequest) return; // a newer stock was loaded meanwhile
        renderMarkdown(el, text);
        el.lang = state.language === 'hindi' ? 'hi' : 'en';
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
    $('ask-answer').hidden = true;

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

        $('ask-title').textContent = `Ask about ${data.ticker}`;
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

function setStockLinks(ticker) {
    $('link-yahoo').href = `https://finance.yahoo.com/quote/${encodeURIComponent(ticker)}`;

    let tv = ticker;
    if (tv.endsWith('.NS')) tv = `NSE-${tv.slice(0, -3)}`;
    else if (tv.endsWith('.BO')) tv = `BSE-${tv.slice(0, -3)}`;
    $('link-tv').href = `https://www.tradingview.com/symbols/${encodeURIComponent(tv)}/`;

    const screener = $('link-screener');
    const indian = /\.(NS|BO)$/.test(ticker);
    screener.hidden = !indian;
    if (indian) screener.href = `https://www.screener.in/company/${encodeURIComponent(ticker.replace(/\.(NS|BO)$/, ''))}/`;
}

async function askStockQuestion() {
    const question = $('question-input').value.trim();
    const data = state.stock;
    if (!question || !data) return;

    const answer = $('ask-answer');
    const textEl = $('ask-text');
    answer.hidden = false;
    showSkeleton(textEl, [90, 75, 60]);
    tagModel('question', null);
    const requestId = state.stockRequest;

    const fmt = (v) => (v === null ? 'not available' : money(v, data));
    const pct = (v) => (v === null ? 'not available' : `${v.toFixed(2)}%`);
    const prompt = `You are helping a retail investor understand a stock. You only have the price data below.
You do NOT have news, company filings, financial statements, analyst reports or any live information.

Data (Yahoo Finance, last close ${data.as_of}):
- Stock: ${data.ticker}
- Last close: ${fmt(data.current_price)}
- Change over ${data.period_label}: ${pct(data.period_change_pct)}
- Change on the last trading day: ${pct(data.day_change_pct)}
- 52-week high: ${fmt(data.high_52w)} | 52-week low: ${fmt(data.low_52w)}

Question: ${question}

Answer in 3-5 sentences:
- Answer what you can from the data above.
- If the question needs information you don't have (earnings, news, valuation, management), say so plainly and suggest where to check, such as the company's exchange filings or annual report.
- Never name or quote a source you were not given, and never present guesses as facts.
- Do not tell the user to buy or sell.
${languageInstruction()}
End with: "Not investment advice."`;

    try {
        const { text, model } = await askAI(prompt);
        if (requestId !== state.stockRequest) return;
        renderMarkdown(textEl, text);
        textEl.lang = state.language === 'hindi' ? 'hi' : 'en';
        tagModel('question', model);
        setStockLinks(data.ticker);
    } catch (err) {
        if (requestId !== state.stockRequest) return;
        console.error('AI error (question):', err);
        showError(textEl, aiErrorMessage(err));
    }
}

/* ---------------------------------------------------------- autocomplete */

function setupAutocomplete() {
    const input = $('ticker-input');
    const box = $('suggestions');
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
        state.loaded.stock = true;
        loadStock();
    };

    const highlight = (index) => {
        highlighted = index;
        [...box.children].forEach((el, i) => el.setAttribute('aria-selected', String(i === index)));
        if (index >= 0) input.setAttribute('aria-activedescendant', `suggestion-${index}`);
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
                    row.id = `suggestion-${i}`;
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
    populateModels(FALLBACK_MODELS);
    $('model-selector').addEventListener('change', (e) => storageSet(MODEL_STORAGE_KEY, e.target.value));

    // Close the settings popover when clicking elsewhere or pressing Escape
    const settings = document.querySelector('.settings');
    document.addEventListener('click', (e) => { if (settings.open && !settings.contains(e.target)) settings.open = false; });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && settings.open) { settings.open = false; settings.querySelector('summary').focus(); } });

    document.querySelectorAll('.tab').forEach((tab) => tab.addEventListener('click', () => showView(tab.dataset.view)));

    document.querySelectorAll('[data-period]').forEach((btn) => btn.addEventListener('click', () => {
        state.period = btn.dataset.period;
        setPressed('[data-period]', 'period', state.period);
        if (state.loaded.stock) loadStock();
    }));
    setPressed('[data-period]', 'period', state.period);

    document.querySelectorAll('[data-lang]').forEach((btn) => btn.addEventListener('click', () => {
        if (state.language === btn.dataset.lang) return;
        state.language = btn.dataset.lang;
        setPressed('[data-lang]', 'lang', state.language);
        generateStockSummary(); // re-explain the current chart in the new language
    }));

    $('ticker-form').addEventListener('submit', (e) => { e.preventDefault(); state.loaded.stock = true; loadStock(); });
    $('question-form').addEventListener('submit', (e) => { e.preventDefault(); askStockQuestion(); });

    setupAutocomplete();
    new ResizeObserver(resizeChart).observe($('chart'));

    showView(location.hash.replace('#', ''));
    window.addEventListener('hashchange', () => showView(location.hash.replace('#', '')));
}

document.addEventListener('DOMContentLoaded', init);
