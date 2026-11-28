const $ = id => document.getElementById(id);
let events = [];
let socket;
let reconnectTimer = null;

const COOKIE_NAME = 'akima_ws_secret';
const money = n => '$' + Number(n || 0).toFixed(4);
const number = n => Number(n || 0).toLocaleString('ru-RU');
const date = s => {
    const d = new Date(s);
    return isNaN(d) ? s : d.toLocaleString('ru-RU', {
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit'
    });
};

// --- Работа с Cookie ---
function setCookie(name, value, days = 30) {
    const expires = new Date(Date.now() + days * 864e5).toUTCString();
    document.cookie = `${name}=${encodeURIComponent(value)}; expires=${expires}; path=/; SameSite=Strict`;
}

function deleteCookie(name) {
    document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/; SameSite=Strict`;
}

function getCookie(name) {
    const match = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    return match ? decodeURIComponent(match[1]) : '';
}

function connect() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    socket = new WebSocket(`${scheme}://${location.host}/ws`);

    socket.onopen = () => {
        // Отправляем токен из куки для авторизации самого WebSocket
        socket.send(JSON.stringify({type: 'auth', token: getCookie('akima_ws_secret')}));
    };

    socket.onmessage = e => {
        const msg = JSON.parse(e.data);
        if (msg.type === 'auth_ok') {
            $('wsDot').classList.add('ok');
            $('wsState').textContent = 'WebSocket подключён';
            return;
        }
        if (msg.type === 'error' && msg.error === 'auth failed') {
            deleteCookie(COOKIE_NAME);
            location.reload();
            return;
        }

        if (msg.type === 'snapshot') {
            events = msg.data || [];
            render();
        }
        if (msg.type === 'usage') {
            events.unshift(msg.data);
            events = events.slice(0, 500);
            render();
        }
    };

    socket.onclose = () => {
        $('wsDot').classList.remove('ok');
        $('wsState').textContent = 'Переподключение…';
        setTimeout(connect, 1500);
    };
    socket.onerror = () => socket.close();
}


// --- Фильтры и рендер ---
function filtered() {
    const period = $('period').value, model = $('modelFilter').value, provider = $('providerFilter').value;
    const now = Date.now();
    return events.filter(e => {
        const t = new Date(e.created_at).getTime();
        if (period === 'today' && new Date(t).toDateString() !== new Date().toDateString()) return false;
        if (period === 'hour' && now - t > 3600000) return false;
        if (model !== 'all' && e.model !== model) return false;
        if (provider !== 'all' && e.provider !== provider) return false;
        return true;
    });
}

function updateFilters() {
    const currentM = $('modelFilter').value, currentP = $('providerFilter').value;
    const models = [...new Set(events.map(e => e.model).filter(Boolean))],
        providers = [...new Set(events.map(e => e.provider).filter(Boolean))];
    $('modelFilter').innerHTML = '<option value="all">Все модели</option>' + models.map(x => `<option>${escapeHtml(x)}</option>`).join('');
    $('providerFilter').innerHTML = '<option value="all">Все провайдеры</option>' + providers.map(x => `<option>${escapeHtml(x)}</option>`).join('');
    $('modelFilter').value = models.includes(currentM) ? currentM : 'all';
    $('providerFilter').value = providers.includes(currentP) ? currentP : 'all';
}

function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    }[c]));
}

function render() {
    updateFilters();
    const list = filtered();
    const cost = list.reduce((s, e) => s + Number(e.cost || 0), 0);
    $('totalCost').textContent = money(cost);
    $('totalRequests').textContent = `${number(list.length)} запросов`;
    $('inputTokens').textContent = number(list.reduce((s, e) => s + Number(e.input_tokens || 0), 0));
    $('outputTokens').textContent = number(list.reduce((s, e) => s + Number(e.output_tokens || 0), 0));
    const avg = list.length ? list.reduce((s, e) => s + Number(e.duration_ms || 0), 0) / list.length : 0;
    $('avgLatency').textContent = Math.round(avg) + ' ms';
    const today = events.filter(e => new Date(e.created_at).toDateString() === new Date().toDateString());
    $('todayCost').textContent = money(today.reduce((s, e) => s + Number(e.cost || 0), 0));
    $('todayRequests').textContent = `${number(today.length)} запросов`;
    $('rowCount').textContent = `${list.length} событий`;
    $('rows').innerHTML = list.length ? list.slice(0, 100).map(e => `<tr>
    <td>${escapeHtml(date(e.created_at))}</td><td class="model">${escapeHtml(e.model)}</td>
    <td class="provider">${escapeHtml(e.provider || '—')}</td><td>${number(e.input_tokens)}</td>
    <td>${number(e.output_tokens)}</td>
    <td>${Number(e.cached_tokens || 0).toLocaleString()}</td>
<td>${Number(e.reasoning_tokens || 0).toLocaleString()}</td><td class="cost">${money(e.cost)}</td>
    <td>${Math.round(e.duration_ms || 0)} ms</td><td><span class="status ${String(e.status).toLowerCase().includes('error') ? 'error' : ''}">${escapeHtml(e.status || 'completed')}</span></td>
    <td>${escapeHtml(e.api_key_label || '—')}</td></tr>`).join('') : '<tr><td colspan="9" class="empty">Нет запросов для выбранных фильтров</td></tr>';
    const chart = $('chart'), points = list.slice(0, 30).reverse();
    if (!points.length) {
        chart.innerHTML = '<div class="empty-chart">Ожидаем первые запросы агента…</div>';
        return;
    }
    const max = Math.max(...points.map(e => Number(e.cost || 0)), 0.000001);
    chart.innerHTML = points.map(e => `<div class="bar" style="height:${Math.max(3, Number(e.cost || 0) / max * 100)}%" data-tip="${escapeHtml(e.model)} · ${money(e.cost)}"></div>`).join('');
}

// --- События ---
['period', 'modelFilter', 'providerFilter'].forEach(id => $(id).addEventListener('change', render));
$('clearBtn').addEventListener('click', () => {
    $('period').value = 'all';
    $('modelFilter').value = 'all';
    $('providerFilter').value = 'all';
    render();
});

connect();
