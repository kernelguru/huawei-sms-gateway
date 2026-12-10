// Huawei SMS Gateway – Dashboard
'use strict';

const $ = (id) => document.getElementById(id);
let maxSmsLength = 640;

// HTML-Sonderzeichen maskieren (Schutz vor XSS durch Webhook-/SMTP-Inhalte)
function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
}

function icon(name, cls = 'icon icon-sm') {
    return `<svg class="${cls}"><use href="#i-${name}"/></svg>`;
}

async function api(url, options = {}) {
    const res = await fetch(url, options);
    if (res.status === 401 && !url.includes('/sms/send')) {
        window.location.href = '/login';
        throw new Error('Nicht eingeloggt');
    }
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data };
}

// ---------- Meldungen ----------
function toast(text, ok = true) {
    const el = document.createElement('div');
    el.className = `toast ${ok ? 'ok' : 'bad'}`;
    el.innerHTML = `${icon(ok ? 'check' : 'alert', 'icon')}<span class="toast-text">${esc(text)}</span>`;
    $('toasts').appendChild(el);
    setTimeout(() => el.remove(), ok ? 3500 : 7000);
}

function setBusy(button, busy, label) {
    if (busy) {
        button.dataset.label = button.innerHTML;
        button.disabled = true;
        button.innerHTML = `<span class="btn-spinner"></span> ${esc(label)}`;
    } else {
        button.disabled = false;
        button.innerHTML = button.dataset.label;
    }
}

// ---------- Tabs ----------
function showTab(name) {
    document.querySelectorAll('.tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.tab === name)));
    document.querySelectorAll('[role=tabpanel]').forEach(p => { p.hidden = p.id !== `tab-${name}`; });
    if (location.hash !== `#${name}`) history.replaceState(null, '', name === 'overview' ? location.pathname : `#${name}`);
    window.scrollTo({ top: 0 });
}
document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => showTab(t.dataset.tab)));
document.querySelectorAll('[data-goto]').forEach(a => a.addEventListener('click', (e) => {
    e.preventDefault();
    showTab(a.dataset.goto);
}));

// ---------- Zeit ----------
function parseTimestamp(ts) {
    const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})/.exec(ts || '');
    return m ? new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6]) : null;
}

function relativeTime(ts) {
    const d = parseTimestamp(ts);
    if (!d) return ts || '–';
    const sec = Math.round((Date.now() - d.getTime()) / 1000);
    if (sec < 45) return 'gerade eben';
    if (sec < 3600) return `vor ${Math.round(sec / 60)} Min.`;
    if (sec < 86400) return `vor ${Math.round(sec / 3600)} Std.`;
    if (sec < 7 * 86400) return `vor ${Math.round(sec / 86400)} Tag${sec < 1.5 * 86400 ? '' : 'en'}`;
    return d.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric' });
}

// ---------- Zeichen- und SMS-Zähler ----------
const GSM_BASIC = '@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !"#¤%&\'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà';
const GSM_EXT = '^{}\\[~]|€';

function smsInfo(text) {
    let gsmLength = 0;
    let unicode = false;
    for (const ch of text) {
        if (GSM_BASIC.includes(ch)) gsmLength += 1;
        else if (GSM_EXT.includes(ch)) gsmLength += 2;
        else { unicode = true; break; }
    }
    const length = unicode ? [...text].length : gsmLength;
    const [single, multi] = unicode ? [70, 67] : [160, 153];
    const parts = length === 0 ? 0 : length <= single ? 1 : Math.ceil(length / multi);
    return { parts, unicode };
}

function updateCounter() {
    const text = $('message').value;
    const chars = [...text].length;
    const { parts, unicode } = smsInfo(text);
    $('counterChars').textContent = `${chars} / ${maxSmsLength} Zeichen${unicode ? ' · Unicode' : ''}`;
    $('counterParts').textContent = chars > maxSmsLength ? 'wird gekürzt' : `${parts} SMS`;
    $('counter').classList.toggle('over', chars > maxSmsLength);
}
$('message').addEventListener('input', updateCounter);

// ---------- Kennzahlen & Logbuch ----------
async function loadStats() {
    try {
        const { ok, data } = await api('/api/v1/stats');
        if (!ok) return;
        $('statSent').textContent = data.sent_24h;
        $('statFailed').textContent = data.failed_24h;
        $('statLast').textContent = data.last_sent_at ? relativeTime(data.last_sent_at) : 'noch keine';
        $('statLast').title = data.last_sent_at || '';
    } catch (err) { /* Anzeige bleibt unverändert */ }
}

const SOURCE_ICONS = { WEB: 'dashboard', API: 'code', WEBHOOK: 'zap', SMTP: 'mail' };

function renderLog(log) {
    const ok = log.status === 'SENT';
    const error = !ok && log.error_details
        ? `<div class="activity-error">${esc(log.error_details)}</div>` : '';
    return `
        <li class="activity-item">
            <div class="status-dot ${ok ? 'ok' : 'bad'}" title="${ok ? 'Gesendet' : 'Fehlgeschlagen'}">${icon(ok ? 'check' : 'x')}</div>
            <div>
                <p class="activity-msg">${esc(log.message)}</p>
                <div class="activity-meta">
                    <span class="mono">${esc(log.phone)}</span>
                    <span class="chip">${icon(SOURCE_ICONS[log.source] || 'send', 'icon icon-sm')}${esc(log.source)}</span>
                    <span title="${esc(log.timestamp)}">${esc(relativeTime(log.timestamp))}</span>
                </div>
                ${error}
            </div>
        </li>`;
}

async function loadLogs() {
    const list = $('logList');
    try {
        const { ok, data } = await api('/api/v1/logs');
        if (!ok) throw new Error(data.message || 'Fehler');
        list.innerHTML = data.length
            ? data.map(renderLog).join('')
            : `<li class="empty">${icon('inbox', 'icon')}<div>Noch keine Nachrichten.</div></li>`;
    } catch (err) {
        list.innerHTML = `<li class="empty">Logbuch konnte nicht geladen werden.</li>`;
    }
}

function refreshOverview() {
    loadLogs();
    loadStats();
}

$('refreshLogs').addEventListener('click', refreshOverview);

// ---------- SMS senden ----------
$('smsForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const message = $('message').value.trim();
    if (!message) { toast('Bitte eine Nachricht eingeben.', false); $('message').focus(); return; }
    const button = $('sendButton');
    setBusy(button, true, 'Wird gesendet …');
    try {
        const { ok, data } = await api('/api/v1/sms/send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ to: $('phone').value.trim(), message })
        });
        if (ok) {
            toast('SMS wurde gesendet.');
            $('message').value = '';
            updateCounter();
        } else {
            toast(`Senden fehlgeschlagen: ${data.message || 'unbekannter Fehler'}`, false);
        }
    } catch (err) {
        toast('Server nicht erreichbar.', false);
    }
    setBusy(button, false);
    refreshOverview();
});

// ---------- Einstellungen ----------
function showInsecureDefaults(items) {
    const names = { web_password: 'Das Web-Passwort', api_key: 'Der API-Key' };
    $('insecureDefaults').hidden = items.length === 0;
    if (items.length) {
        const subject = items.map(i => names[i] || i).join(' und ').replace(' und Der', ' und der');
        $('insecureDefaultsText').textContent = `${subject} entspricht noch einem öffentlich bekannten Standardwert.`;
    }
}

async function loadSettings() {
    try {
        const { ok, data } = await api('/api/v1/settings');
        if (!ok) return;
        $('cfg_router_url').value = data.router_url || '';
        $('cfg_router_user').value = data.router_user || '';
        $('cfg_default_phone').value = data.default_phone || '';
        $('cfg_api_key').value = data.api_key || '';
        $('routerPasswordHint').textContent = data.has_password ? 'Gespeichert – leer lassen, um es zu behalten.' : 'Noch nicht hinterlegt.';
        $('phoneHint').textContent = data.default_phone
            ? `Leer lassen, um an die Standard-Rufnummer ${data.default_phone} zu senden.`
            : 'Keine Standard-Rufnummer hinterlegt – bitte Empfänger angeben.';
        if (data.max_sms_length) maxSmsLength = data.max_sms_length;
        updateCounter();
        showInsecureDefaults(data.insecure_defaults || []);
    } catch (err) { /* Formular bleibt leer */ }
}

$('settingsForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const webPassword = $('cfg_web_password').value;
    if (webPassword && webPassword !== $('cfg_web_password_confirm').value) {
        toast('Die beiden Web-Passwörter stimmen nicht überein.', false);
        $('cfg_web_password_confirm').focus();
        return;
    }
    const payload = {
        router_url: $('cfg_router_url').value.trim(),
        router_user: $('cfg_router_user').value.trim(),
        default_phone: $('cfg_default_phone').value.trim(),
        api_key: $('cfg_api_key').value.trim()
    };
    if ($('cfg_router_password').value) payload.router_password = $('cfg_router_password').value;
    if (webPassword) payload.web_password = webPassword;

    const button = $('saveButton');
    setBusy(button, true, 'Wird gespeichert …');
    try {
        const { ok, data } = await api('/api/v1/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (ok) {
            toast('Einstellungen gespeichert.');
            ['cfg_router_password', 'cfg_web_password', 'cfg_web_password_confirm'].forEach(id => { $(id).value = ''; });
            loadSettings();
        } else {
            toast(data.message || 'Speichern fehlgeschlagen.', false);
        }
    } catch (err) {
        toast('Server nicht erreichbar.', false);
    }
    setBusy(button, false);
});

$('generateApiKey').addEventListener('click', (e) => {
    e.preventDefault();
    const bytes = crypto.getRandomValues(new Uint8Array(24));
    const key = btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    $('cfg_api_key').value = key;
    $('cfg_api_key').type = 'text';
    toast('Neuer API-Key erzeugt – zum Übernehmen bitte speichern.');
});

document.querySelectorAll('[data-toggle-visibility]').forEach(btn => btn.addEventListener('click', () => {
    const input = $(btn.dataset.toggleVisibility);
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.querySelector('use').setAttribute('href', show ? '#i-eye-off' : '#i-eye');
}));

// ---------- Kopieren ----------
async function copyText(text, button) {
    try {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
        } else {
            // Fallback fuer http:// ohne Clipboard-API
            const area = document.createElement('textarea');
            area.value = text;
            area.style.position = 'fixed';
            area.style.opacity = '0';
            document.body.appendChild(area);
            area.select();
            document.execCommand('copy');
            area.remove();
        }
        const use = button.querySelector('use');
        use.setAttribute('href', '#i-check');
        button.classList.add('ok');
        setTimeout(() => { use.setAttribute('href', '#i-copy'); button.classList.remove('ok'); }, 1500);
    } catch (err) {
        toast('Kopieren nicht möglich.', false);
    }
}

document.querySelectorAll('[data-copy]').forEach(btn => btn.addEventListener('click', () => {
    copyText(btn.parentElement.querySelector('pre').textContent, btn);
}));
document.querySelectorAll('[data-copy-input]').forEach(btn => btn.addEventListener('click', () => {
    copyText($(btn.dataset.copyInput).value, btn);
}));

// ---------- Integration: Beispiele mit der echten Adresse ----------
const origin = window.location.origin;
document.querySelectorAll('pre[data-template]').forEach(pre => {
    pre.textContent = pre.dataset.template
        .replaceAll('{origin}', origin)
        .replaceAll('{json_origin}', origin.replace(/^http/, 'json'));
});
$('smtpHost').textContent = window.location.hostname;

// ---------- Start ----------
const initialTab = location.hash.slice(1);
showTab(['overview', 'integration', 'settings'].includes(initialTab) ? initialTab : 'overview');
loadSettings();
refreshOverview();
setInterval(() => { if (!document.hidden) refreshOverview(); }, 30000);
