'use strict';

/* =========================================================================
 * StockSense India frontend
 * - Market data comes from our FastAPI backend (/api/*).
 * - AI text comes from Claude through Puter.js, called from the browser, so
 *   usage is billed to the visitor's Puter account, not to the site owner.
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

const state = {
    period: '1mo',
    language: 'english',
    stock: null,          // last successful /api/stock response
    stockRequest: 0,      // increments on every stock load, so stale responses are ignored
    abort: null,
    loaded: { overview: false, crisis: false, stock: false },
    chart: null,
    modelsRefreshed: false,
};

const $ = (id) => document.getElementById(id);

/* ---------------------------------------------------------------- helpers */

function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>'"]/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
    }[ch]));
}

function formatNumber(value, { currency = null, digits = 2 } = {}) {
    if (value === null || value === undefined || Number.isNaN(value)) return '—';
    const locale = currency === 'INR' || currency === '₹' ? 'en-IN' : 'en-US';
    return Number(value).toLocaleString(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function formatChange(pct) {
    if (pct === null || pct === undefined) return { text: '—', up: null };
    const up = pct >= 0;
    return { text: `${up ? '▲' : '▼'} ${Math.abs(pct).toFixed(2)}%`, up };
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

function showLoading(el, message) {
    el.innerHTML = `<span class="loader align-middle mr-2"></span> ${escapeHTML(message)}`;
}

function showError(el, message) {
    el.innerHTML = `<span class="text-red">${escapeHTML(message)}</span>`;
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

function setSource(id, source) {
    const el = $(id);
    if (!el || !source) return;
    el.textContent = source.name;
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
    select.innerHTML = '';
    for (const m of models) {
        const opt = document.createElement('option');
        opt.value = m.id;
        opt.textContent = m.name || m.id;
        select.appendChild(opt);
    }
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
    if (!window.puter?.ai?.chat) throw new Error('Puter.js did not load, so AI features are unavailable.');
    const model = selectedModel();
    const response = await puter.ai.chat(prompt, { model, normalize: true });
    const text = extractText(response).trim();
    if (!text) throw new Error('The AI returned an empty answer.');
    refreshModelList();
    return { text, model };
}

function aiErrorMessage(err) {
    const msg = String(err?.message || err || 'unknown error');
    return `AI summary unavailable: ${msg}. If this keeps happening, pick a different model in the sidebar.`;
}

function tagModel(target, model) {
    document.querySelectorAll(`[data-ai-model-for="${target}"]`).forEach((el) => {
        el.textContent = model ? `AI-generated by ${model}. Can be wrong.` : '';
    });
}

function languageInstruction() {
    return state.language === 'hindi'
        ? 'Respond entirely in Hindi (Devanagari script).'
        : 'Respond entirely in English.';
}

/* ------------------------------------------------------------------ tabs */

const TABS = ['overview', 'crisis', 'commodities', 'stock'];

function switchTab(tabId) {
    if (!TABS.includes(tabId)) tabId = 'overview';
    document.querySelectorAll('.nav-btn').forEach((btn) => {
        const active = btn.dataset.tab === tabId;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-current', active ? 'page' : 'false');
        if (active) btn.scrollIntoView({ block: 'nearest', inline: 'nearest' }); // horizontal nav on mobile
    });
    document.querySelectorAll('.tab-content').forEach((el) => el.classList.add('hidden'));
    $(`tab-${tabId}`).classList.remove('hidden');
    if (location.hash !== `#${tabId}`) history.replaceState(null, '', `#${tabId}`);

    if ((tabId === 'overview' || tabId === 'commodities') && !state.loaded.overview) loadOverview();
    if (tabId === 'crisis' && !state.loaded.crisis) loadCrisis();
    if (tabId === 'stock' && !state.loaded.stock) { state.loaded.stock = true; loadStock(); }
    if (tabId === 'stock' && state.chart) resizeChart();
}

/* ------------------------------------------------- overview & commodities */

const ASSET_STYLE = {
    nifty: { emoji: '📊', color: 'text-blue' },
    usdinr: { emoji: '💱', color: 'text-purple' },
    gold: { emoji: '🥇', color: 'text-yellow' },
    silver: { emoji: '🥈', color: 'text-slate-300' },
    brent: { emoji: '🛢️', color: 'text-orange' },
};

function assetPrice(a) {
    if (a.price === null) return 'Unavailable';
    return `${a.prefix}${formatNumber(a.price, { currency: a.prefix })}`;
}

function changeBadge(pct, extraClass = '') {
    const c = formatChange(pct);
    const color = c.up === null ? 'bg-white/5 text-slate-400' : c.up ? 'bg-green/10 text-green' : 'bg-red/10 text-red';
    return `<span class="text-xs font-bold px-2 py-0.5 rounded ${color} ${extraClass}">${c.text}</span>`;
}

async function loadOverview() {
    state.loaded.overview = true;
    const grid = $('commodities-grid');
    const ovGrid = $('overview-metrics');
    try {
        const data = await getJSON('/api/commodities');

        grid.innerHTML = data.assets.map((a) => {
            const s = ASSET_STYLE[a.key] || { emoji: '📌', color: 'text-slate-200' };
            return `
            <div class="glass-card flex items-start gap-4">
                <span class="text-3xl" aria-hidden="true">${s.emoji}</span>
                <div class="flex-1">
                    <h4 class="text-[13px] font-bold ${s.color}">${escapeHTML(a.label)} <span class="text-slate-500 font-normal">(${escapeHTML(a.unit)})</span></h4>
                    <div class="flex justify-between items-end mt-1 gap-2">
                        <span class="text-lg font-black text-white">${escapeHTML(assetPrice(a))}</span>
                        ${changeBadge(a.change_pct)}
                    </div>
                    <div class="text-[10px] text-slate-500 mt-1">Change: ${escapeHTML(a.change_basis)}${a.as_of ? ` · close of ${escapeHTML(a.as_of)}` : ''}</div>
                    ${a.note ? `<p class="text-[10.5px] text-slate-500 mt-1 leading-snug">${escapeHTML(a.note)}</p>` : ''}
                </div>
            </div>`;
        }).join('');

        const byKey = Object.fromEntries(data.assets.map((a) => [a.key, a]));
        ovGrid.innerHTML = ['nifty', 'usdinr', 'gold', 'brent'].filter((k) => byKey[k]).map((k) => {
            const a = byKey[k];
            return `
            <div class="glass-card px-4 py-3">
                <h4 class="text-[11px] font-bold text-slate-400 uppercase tracking-wider">${escapeHTML(a.label)}</h4>
                <div class="text-lg font-black text-white mt-1">${escapeHTML(assetPrice(a))}</div>
                <div class="text-[10px] text-slate-500">${escapeHTML(a.unit)}</div>
                <div class="mt-1.5">${changeBadge(a.change_pct, 'text-[11px]')} <span class="text-[10px] text-slate-500">1 day</span></div>
            </div>`;
        }).join('');

        setSource('overview-ai-source', data.source);
        setSource('commodities-ai-source', data.source);

        try {
            const { text, model } = await askAI(data.ai_prompt);
            renderMarkdown($('overview-ai-summary'), text);
            renderMarkdown($('commodities-ai-outlook'), text);
            tagModel('overview', model);
        } catch (err) {
            console.error('AI error (overview):', err);
            showError($('overview-ai-summary'), aiErrorMessage(err));
            showError($('commodities-ai-outlook'), aiErrorMessage(err));
        }
    } catch (err) {
        console.error(err);
        state.loaded.overview = false; // allow a retry on the next tab visit
        const msg = `Could not load market data: ${err.message}`;
        showError(grid, msg);
        showError(ovGrid, msg);
        showError($('overview-ai-summary'), 'No data to summarize.');
        showError($('commodities-ai-outlook'), 'No data to summarize.');
    }
}

/* ---------------------------------------------------------------- crisis */

async function loadCrisis() {
    state.loaded.crisis = true;
    const list = $('crisis-news-list');
    const analysis = $('crisis-ai-analysis');
    try {
        const data = await getJSON('/api/crisis');
        setSource('crisis-ai-source', data.source);

        if (!data.news.length) {
            list.innerHTML = '<p class="text-sm text-slate-400">No headlines found right now.</p>';
            analysis.textContent = 'Nothing to analyze.';
            return;
        }

        list.innerHTML = data.news.map((n, i) => `
            <div class="bg-black/40 border border-white/5 rounded-lg p-3">
                <a href="${escapeHTML(n.link)}" target="_blank" rel="noopener noreferrer"
                   class="text-[13.5px] font-bold text-slate-200 hover:text-blue transition-colors">${i + 1}. ${escapeHTML(n.title)}</a>
                <div class="text-[11px] text-slate-500 mt-1">${escapeHTML(n.source)}${n.published ? ` • ${escapeHTML(formatDateTime(n.published))}` : ''}</div>
            </div>`).join('');

        try {
            const { text, model } = await askAI(data.ai_prompt);
            const [firstLine, ...rest] = text.split('\n');
            const crisisMatch = firstLine.match(new RegExp(`${data.markers.crisis}\\s*:?\\s*(.*)`));
            const body = firstLine.includes(data.markers.crisis) || firstLine.includes(data.markers.no_crisis)
                ? rest.join('\n').trim()
                : text;

            if (crisisMatch) {
                $('crisis-banner').classList.remove('hidden');
                $('crisis-alert-text').textContent = `${crisisMatch[1].replace(/[[\]]/g, '').trim()}. `
                    + 'The AI flagged this from the headlines alone. Read the articles before acting on it.';
            }
            renderMarkdown(analysis, body || text);
            tagModel('crisis', model);
        } catch (err) {
            console.error('AI error (crisis):', err);
            showError(analysis, aiErrorMessage(err));
        }
    } catch (err) {
        console.error(err);
        state.loaded.crisis = false;
        showError(list, `Could not load headlines: ${err.message}`);
        showError(analysis, 'No headlines to analyze.');
    }
}

/* ----------------------------------------------------------------- stock */

function setActive(selector, attr, value) {
    document.querySelectorAll(selector).forEach((btn) => btn.classList.toggle('active', btn.dataset[attr] === value));
}

function resizeChart() {
    const el = $('tv-chart');
    if (state.chart && el.clientWidth > 0) state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
}

function drawChart(points, up) {
    const el = $('tv-chart');
    if (state.chart) { state.chart.remove(); state.chart = null; }
    if (!window.LightweightCharts) {
        el.innerHTML = '<p class="text-sm text-slate-400 p-4">Chart library failed to load.</p>';
        return;
    }
    el.innerHTML = '';
    state.chart = LightweightCharts.createChart(el, {
        width: el.clientWidth,
        height: el.clientHeight || 360,
        layout: { background: { type: 'solid', color: 'transparent' }, textColor: '#cbd5e1' },
        grid: { vertLines: { color: 'rgba(255,255,255,0.05)' }, horzLines: { color: 'rgba(255,255,255,0.05)' } },
        rightPriceScale: { borderColor: 'rgba(255,255,255,0.1)' },
        timeScale: { borderColor: 'rgba(255,255,255,0.1)' },
    });
    const series = state.chart.addLineSeries({ color: up === false ? '#f87171' : '#22c55e', lineWidth: 2 });
    series.setData(points.filter((p) => p.value !== null));
    state.chart.timeScale().fitContent();
}

async function generateStockSummary() {
    const data = state.stock;
    if (!data) return;
    const el = $('stock-ai-summary');
    const requestId = state.stockRequest;
    showLoading(el, `Analyzing with ${selectedModel()}...`);
    tagModel('stock', null);
    try {
        const { text, model } = await askAI(`${data.ai_prompt}\n${languageInstruction()}`);
        if (requestId !== state.stockRequest) return; // a newer stock was loaded meanwhile
        renderMarkdown(el, text);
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

    $('stock-content').classList.add('hidden');
    $('stock-error').classList.add('hidden');
    $('stock-loader').classList.remove('hidden');
    $('stock-question-response').classList.add('hidden');
    $('stock-question-footer').classList.add('hidden');

    try {
        const data = await getJSON(`/api/stock/${encodeURIComponent(ticker)}?period=${state.period}`, { signal: state.abort.signal });
        if (requestId !== state.stockRequest) return;
        state.stock = data;

        $('stock-loader').classList.add('hidden');
        $('stock-content').classList.remove('hidden');

        const sym = data.currency_symbol;
        const money = (v) => (v === null ? '—' : `${sym}${formatNumber(v, { currency: data.currency })}`);
        $('stock-ticker').textContent = data.ticker;
        $('stock-high').textContent = money(data.high_52w);
        $('stock-low').textContent = money(data.low_52w);
        $('stock-asof').textContent = data.as_of;
        $('stock-price').textContent = money(data.current_price);

        const periodChange = formatChange(data.period_change_pct);
        const periodEl = $('stock-change-period');
        periodEl.textContent = `${periodChange.text} over ${data.period_label}`;
        periodEl.className = `text-sm font-bold mt-1 ${periodChange.up === false ? 'text-red' : 'text-green'}`;

        const dayChange = formatChange(data.day_change_pct);
        const dayEl = $('stock-change-day');
        dayEl.textContent = `${dayChange.text} last day`;
        dayEl.className = `text-[11px] font-bold mt-0.5 ${dayChange.up === false ? 'text-red/80' : 'text-green/80'}`;

        setSource('stock-ai-source', data.source);
        drawChart(data.chart, periodChange.up);
        generateStockSummary();
    } catch (err) {
        if (err.name === 'AbortError' || requestId !== state.stockRequest) return;
        $('stock-loader').classList.add('hidden');
        const errEl = $('stock-error');
        errEl.classList.remove('hidden');
        errEl.textContent = err.message;
    }
}

function setStockLinks(ticker) {
    const yahoo = $('source-link-yahoo');
    yahoo.href = `https://finance.yahoo.com/quote/${encodeURIComponent(ticker)}`;

    let tv = ticker;
    if (tv.endsWith('.NS')) tv = `NSE-${tv.slice(0, -3)}`;
    else if (tv.endsWith('.BO')) tv = `BSE-${tv.slice(0, -3)}`;
    $('source-link-tv').href = `https://www.tradingview.com/symbols/${encodeURIComponent(tv)}/`;

    const screener = $('source-link-screener');
    const indian = /\.(NS|BO)$/.test(ticker);
    screener.classList.toggle('hidden', !indian);
    if (indian) screener.href = `https://www.screener.in/company/${encodeURIComponent(ticker.replace(/\.(NS|BO)$/, ''))}/`;
}

async function askStockQuestion() {
    const question = $('stock-question-input').value.trim();
    const data = state.stock;
    if (!question || !data) return;

    const responseEl = $('stock-question-response');
    const footer = $('stock-question-footer');
    responseEl.classList.remove('hidden');
    footer.classList.add('hidden');
    showLoading(responseEl, 'Thinking...');
    const requestId = state.stockRequest;

    const sym = data.currency_symbol;
    const fmt = (v) => (v === null ? 'not available' : `${sym}${v}`);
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
        renderMarkdown(responseEl, text);
        tagModel('question', model);
        setStockLinks(data.ticker);
        footer.classList.remove('hidden');
    } catch (err) {
        if (requestId !== state.stockRequest) return;
        console.error('AI error (question):', err);
        showError(responseEl, aiErrorMessage(err));
    }
}

/* ---------------------------------------------------------- autocomplete */

function setupAutocomplete() {
    const input = $('ticker-input');
    const dropdown = $('autocomplete-dropdown');
    let timer = null;
    let items = [];
    let highlighted = -1;
    let latestQuery = '';

    const close = () => {
        dropdown.classList.add('hidden');
        input.setAttribute('aria-expanded', 'false');
        highlighted = -1;
    };

    const choose = (item) => {
        input.value = item.symbol;
        close();
        loadStock();
    };

    const highlight = (index) => {
        highlighted = index;
        [...dropdown.children].forEach((el, i) => el.classList.toggle('highlighted', i === index));
    };

    input.addEventListener('input', () => {
        clearTimeout(timer);
        const query = input.value.trim();
        if (!query) { close(); dropdown.replaceChildren(); return; }
        timer = setTimeout(async () => {
            latestQuery = query;
            try {
                const results = await getJSON(`/api/search?q=${encodeURIComponent(query)}`);
                if (query !== latestQuery) return; // a newer query is in flight
                items = results || [];
                dropdown.replaceChildren();
                items.forEach((item, i) => {
                    const row = document.createElement('div');
                    row.className = 'ac-item px-3 py-2 hover:bg-white/10 cursor-pointer border-b border-white/5 last:border-0';
                    row.setAttribute('role', 'option');
                    const sym = document.createElement('div');
                    sym.className = 'font-bold text-sm text-white';
                    sym.textContent = item.symbol;
                    const meta = document.createElement('div');
                    meta.className = 'text-xs text-slate-400 flex justify-between';
                    const name = document.createElement('span');
                    name.className = 'truncate pr-2';
                    name.textContent = item.name;
                    const exch = document.createElement('span');
                    exch.className = 'text-[10px] text-slate-500 bg-white/5 px-1 rounded';
                    exch.textContent = item.exchange;
                    meta.append(name, exch);
                    row.append(sym, meta);
                    row.addEventListener('mousedown', (e) => { e.preventDefault(); choose(item); });
                    row.addEventListener('mouseenter', () => highlight(i));
                    dropdown.appendChild(row);
                });
                if (items.length) {
                    dropdown.classList.remove('hidden');
                    input.setAttribute('aria-expanded', 'true');
                    highlighted = -1;
                } else {
                    close();
                }
            } catch (err) {
                console.error('Search error:', err);
            }
        }, 300);
    });

    input.addEventListener('keydown', (e) => {
        const open = !dropdown.classList.contains('hidden');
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

    document.querySelectorAll('.nav-btn').forEach((btn) => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));

    document.querySelectorAll('.period-btn').forEach((btn) => btn.addEventListener('click', () => {
        state.period = btn.dataset.period;
        setActive('.period-btn', 'period', state.period);
        if (state.loaded.stock) loadStock();
    }));
    setActive('.period-btn', 'period', state.period);

    document.querySelectorAll('.lang-btn').forEach((btn) => btn.addEventListener('click', () => {
        if (state.language === btn.dataset.lang) return;
        state.language = btn.dataset.lang;
        setActive('.lang-btn', 'lang', state.language);
        generateStockSummary(); // re-explain the current chart in the new language
    }));
    setActive('.lang-btn', 'lang', state.language);

    $('ticker-form').addEventListener('submit', (e) => { e.preventDefault(); state.loaded.stock = true; loadStock(); });
    $('question-form').addEventListener('submit', (e) => { e.preventDefault(); askStockQuestion(); });

    setupAutocomplete();
    new ResizeObserver(resizeChart).observe($('tv-chart'));

    const initial = location.hash.replace('#', '');
    switchTab(TABS.includes(initial) ? initial : 'overview');
    window.addEventListener('hashchange', () => switchTab(location.hash.replace('#', '')));
}

document.addEventListener('DOMContentLoaded', init);
