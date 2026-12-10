# -*- coding: utf-8 -*-
import ast
import asyncio
import email.policy
import hmac
import html
import logging
import os
import re
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta
from email import message_from_bytes
from functools import wraps

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logger = logging.getLogger('sms-gateway')
# aiosmtpd protokolliert sonst jeden SMTP-Befehl
logging.getLogger('mail.log').setLevel(logging.WARNING)

from database import (get_logs, get_settings, get_stats, init_db, insecure_defaults, log_sms,  # noqa: E402
                      save_setting, verify_web_password)
from huawei_client import HuaweiGateway  # noqa: E402


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ('1', 'true', 'yes', 'on')


WEB_PORT = int(os.environ.get('WEB_PORT', '5000'))
SMTP_PORT = int(os.environ.get('SMTP_PORT', '1025'))
# Laengere Nachrichten werden gekuerzt (640 Zeichen = ca. 5 verkettete SMS)
MAX_SMS_LENGTH = int(os.environ.get('MAX_SMS_LENGTH', '640'))
# Fehlversuche pro IP, bevor Login/API/SMTP fuer LOCKOUT_SECONDS gesperrt werden
MAX_AUTH_FAILURES = int(os.environ.get('MAX_AUTH_FAILURES', '5'))
LOCKOUT_SECONDS = int(os.environ.get('LOCKOUT_SECONDS', '900'))

# Felder, die nie in den SMS-Text gelangen duerfen (Zugangsdaten bzw. Steuerfelder)
WEBHOOK_CONTROL_KEYS = {'api_key', 'apikey', 'token', 'password', 'to', 'phone', 'number'}
HEADER_KEYS = ['severity', 'level', 'type', 'source', 'event', 'event_type', 'title', 'subject', 'topic',
               'app', 'system', 'host']
BODY_KEYS = ['message', 'msg', 'text', 'summary', 'description', 'content', 'payload', 'detail', 'details',
             'body', 'value']
EMPTY_PAYLOAD_TEXT = "Beszel Notification / Test-Alert empfangen"

PHONE_RE = re.compile(r'^\+?\d{3,20}$')

init_db()
app = Flask(__name__)
app.secret_key = get_settings()['flask_secret_key']
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    # Nur aktivieren, wenn das UI ausschliesslich per HTTPS (Reverse Proxy) erreichbar ist
    SESSION_COOKIE_SECURE=env_bool('SESSION_COOKIE_SECURE'),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)
if env_bool('TRUST_PROXY'):
    # Hinter einem Reverse Proxy: echte Client-IP aus X-Forwarded-For (fuer die Login-Sperre)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


# --- Schutz gegen Passwort-Ausprobieren -------------------------------------------------

class FailureLimiter:
    """Sperrt eine IP nach zu vielen Fehlversuchen innerhalb des Zeitfensters."""

    def __init__(self, max_failures, window_seconds):
        self.max_failures = max_failures
        self.window = window_seconds
        self._failures = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key, now):
        q = self._failures[key]
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            del self._failures[key]
        return q

    def is_blocked(self, key):
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.max_failures

    def record_failure(self, key):
        with self._lock:
            now = time.monotonic()
            self._prune(key, now)
            self._failures[key].append(now)

    def reset(self, key):
        with self._lock:
            self._failures.pop(key, None)

    def clear(self):
        with self._lock:
            self._failures.clear()


limiter = FailureLimiter(MAX_AUTH_FAILURES, LOCKOUT_SECONDS)


def too_many_attempts():
    return jsonify({'status': 'error',
                    'message': 'Zu viele Fehlversuche. Bitte spaeter erneut versuchen.'}), 429


@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    return response


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('logged_in'):
            if request.path.startswith('/api/'):
                return jsonify({'status': 'error', 'message': 'Nicht eingeloggt'}), 401
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated_function


def api_key_valid(provided_key, configured_key):
    if not configured_key or not isinstance(provided_key, str):
        return False
    return hmac.compare_digest(provided_key.encode('utf-8'), configured_key.encode('utf-8'))


def check_api_key(provided_key, channel):
    """Prueft den API-Key inkl. Sperre. Gibt None oder eine Fehlerantwort zurueck."""
    key = f"api:{request.remote_addr}"
    if limiter.is_blocked(key):
        return too_many_attempts()
    if not api_key_valid(provided_key, get_settings().get('api_key')):
        limiter.record_failure(key)
        logger.warning("%s: ungueltiger oder fehlender API-Key von %s", channel, request.remote_addr)
        return jsonify({'status': 'error', 'message': 'Ungueltiger oder fehlender API-Key'}), 401
    return None


# --- SMS-Versand ----------------------------------------------------------------------

def normalize_phone(phone):
    """Entfernt Leer- und Trennzeichen. Gibt None bei ungueltiger Rufnummer zurueck."""
    if phone is None:
        return None
    cleaned = re.sub(r'[\s\-/().]', '', str(phone))
    if cleaned.startswith('00'):
        cleaned = '+' + cleaned[2:]
    return cleaned if PHONE_RE.match(cleaned) else None


def limit_length(message):
    message = str(message).strip()
    if MAX_SMS_LENGTH > 3 and len(message) > MAX_SMS_LENGTH:
        return message[:MAX_SMS_LENGTH - 3].rstrip() + '...'
    return message


def dispatch_sms(phone, message, source):
    settings = get_settings()
    url = settings.get('router_url')
    user = settings.get('router_user')
    pwd = settings.get('router_password')
    message = limit_length(message) if message else ''

    raw_target = phone if phone else settings.get('default_phone')
    if not raw_target:
        err = "Keine Rufnummer uebergeben und keine Standard-Zielrufnummer konfiguriert."
        log_sms('UNBEKANNT', message or '[Kein Text]', source, 'FAILED', err)
        return False, err

    target_phone = normalize_phone(raw_target)
    if not target_phone:
        err = f"Ungueltige Rufnummer: {raw_target}"
        log_sms(str(raw_target), message or '[Kein Text]', source, 'FAILED', err)
        return False, err

    if not message:
        err = "Nachrichteninhalt fehlt"
        log_sms(target_phone, '[Leer]', source, 'FAILED', err)
        return False, err

    try:
        # 1. Sendeversuch
        success, msg, retryable = HuaweiGateway.send_sms(url, user, pwd, target_phone, message)

        # 2. Erneuter Versuch nur, wenn der Sendebefehl das Modem nie erreicht hat
        #    (Verbindungs-/Login-Fehler). Sonst droht eine doppelte SMS.
        if not success and retryable:
            logger.warning("SMS-Versand: Verbindung zum Modem fehlgeschlagen, neuer Versuch in 3 s (%s)", msg)
            time.sleep(3)
            success, msg, _ = HuaweiGateway.send_sms(url, user, pwd, target_phone, message)

        if not success:
            logger.error("SMS an %s fehlgeschlagen (%s): %s", target_phone, source, msg)
        error_detail = None if success else (msg or "Unbekannter Modem-Fehler")
        log_sms(target_phone, message, source, 'SENT' if success else 'FAILED', error_detail)
        return success, msg
    except Exception as e:
        logger.exception("Unerwarteter Fehler beim SMS-Versand")
        err_msg = f"Modem Exception: {str(e)}"
        log_sms(target_phone, message, source, 'FAILED', err_msg)
        return False, err_msg


# --- Webhook-Auswertung ---------------------------------------------------------------

def parse_universal_payload(data):
    """Macht aus beliebigen Webhook-Daten (JSON, Text, Listen) einen SMS-Text.

    Rueckgabe: (text, kopfzeilen). Kopfzeilen sind z. B. Titel, Schweregrad oder Host
    und werden spaeter als [PRAEFIX] vor den Text gesetzt.
    """
    if isinstance(data, str):
        data_str = data.strip()
        if (data_str.startswith('{') and data_str.endswith('}')) or (data_str.startswith('[') and data_str.endswith(']')):
            try:
                return parse_universal_payload(ast.literal_eval(data_str))
            except Exception:
                pass
        return data_str, []

    if isinstance(data, list):
        texts = [parse_universal_payload(item)[0] for item in data]
        return " | ".join(t for t in texts if t), []

    if not isinstance(data, dict):
        return str(data), []

    data = {k: v for k, v in data.items() if str(k).lower() not in WEBHOOK_CONTROL_KEYS}

    header_parts = []
    for hk in HEADER_KEYS:
        value = data.get(hk)
        if value is None or isinstance(value, (dict, list)):
            continue
        val = str(value).strip()
        if val and val.lower() not in [p.lower() for p in header_parts]:
            header_parts.append(val)

    body_text = None
    for bk in BODY_KEYS:
        if data.get(bk) is not None:
            txt, sub_headers = parse_universal_payload(data[bk])
            if txt and txt != '{}':
                body_text = txt
                header_parts.extend(sh for sh in sub_headers if sh not in header_parts)
                break

    if not body_text:
        non_header_vals = []
        for k, v in data.items():
            if k not in HEADER_KEYS and v is not None:
                txt, _ = parse_universal_payload(v)
                if txt and txt != '{}':
                    non_header_vals.append(txt)
        body_text = " - ".join(non_header_vals)

    if not body_text or body_text == '{}':
        body_text = EMPTY_PAYLOAD_TEXT

    # Kopfzeilen weglassen, mit denen der Text ohnehin beginnt (z. B. Titel im Text)
    header_parts = [h for h in header_parts if not body_text.lower().startswith(h.lower())]
    return body_text, header_parts


def build_webhook_message(data):
    if isinstance(data.get('monitor'), dict) and isinstance(data.get('heartbeat'), dict):
        monitor_name = data['monitor'].get('name', 'Dienst')
        status = "DOWN" if data['heartbeat'].get('status') == 0 else "UP"
        msg_text = data['heartbeat'].get('msg', '')
        return f"[UPTIME KUMA - {monitor_name}] Status: {status} ({msg_text})"

    body, headers = parse_universal_payload(data)
    if headers and not body.startswith('['):
        prefix = " - ".join(h.upper() if len(h) <= 8 else h for h in headers)
        return f"[{prefix}] {body}"
    return body


# --- Web-UI ---------------------------------------------------------------------------

@app.route('/login', methods=['GET', 'POST'])
def login_page():
    if request.method == 'POST':
        key = f"web:{request.remote_addr}"
        if limiter.is_blocked(key):
            return too_many_attempts()
        data = request.get_json(silent=True) or request.form
        if verify_web_password(data.get('password')):
            limiter.reset(key)
            session.clear()
            session.permanent = True
            session['logged_in'] = True
            return jsonify({'status': 'success'}), 200
        limiter.record_failure(key)
        logger.warning("Web-Login: falsches Passwort von %s", request.remote_addr)
        return jsonify({'status': 'error', 'message': 'Falsches Passwort'}), 401
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login_page'))


@app.route('/')
@login_required
def index():
    return render_template('index.html')


@app.route('/healthz')
def healthz():
    try:
        get_settings()
        return jsonify({'status': 'ok'}), 200
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 503


def validate_settings(data):
    if data.get('router_url') and not re.match(r'^https?://\S+$', str(data['router_url'])):
        return "Router-URL muss mit http:// oder https:// beginnen."
    if data.get('default_phone') and not normalize_phone(data['default_phone']):
        return "Standard-Rufnummer ist ungueltig."
    if data.get('api_key') and len(str(data['api_key'])) < 12:
        return "API-Key muss mindestens 12 Zeichen lang sein."
    if data.get('web_password') and len(str(data['web_password'])) < 8:
        return "Web-Passwort muss mindestens 8 Zeichen lang sein."
    return None


@app.route('/api/v1/settings', methods=['GET', 'POST'])
@login_required
def api_settings():
    if request.method == 'POST':
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'status': 'error', 'message': 'JSON-Body erwartet'}), 400
        error = validate_settings(data)
        if error:
            return jsonify({'status': 'error', 'message': error}), 400

        for key in ['router_url', 'router_user', 'router_password', 'api_key', 'web_password']:
            if key in data and data[key] != '':
                save_setting(key, str(data[key]).strip() if key != 'router_password' else str(data[key]))
        # Standard-Rufnummer darf auch geleert werden
        if 'default_phone' in data:
            save_setting('default_phone', normalize_phone(data['default_phone']) or '')
        return jsonify({'status': 'success', 'message': 'Einstellungen gespeichert'}), 200

    settings = get_settings()
    return jsonify({
        'router_url': settings.get('router_url'),
        'router_user': settings.get('router_user'),
        'has_password': bool(settings.get('router_password')),
        'default_phone': settings.get('default_phone'),
        'api_key': settings.get('api_key'),
        'insecure_defaults': insecure_defaults(settings),
        'max_sms_length': MAX_SMS_LENGTH,
    }), 200


@app.route('/api/v1/stats', methods=['GET'])
@login_required
def api_stats():
    return jsonify(get_stats()), 200


@app.route('/api/v1/logs', methods=['GET'])
@login_required
def api_logs():
    try:
        return jsonify(get_logs(20)), 200
    except Exception as e:
        logger.exception("Logbuch konnte nicht gelesen werden")
        return jsonify({'status': 'error', 'message': str(e)}), 500


# --- REST-API & Webhook ---------------------------------------------------------------

@app.route('/api/v1/sms/send', methods=['POST'])
def api_send_sms():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}

    if session.get('logged_in'):
        source = 'WEB'
    else:
        source = 'API'
        provided_key = request.headers.get('X-API-Key') or data.get('api_key') or request.args.get('api_key')
        error = check_api_key(provided_key, 'API')
        if error:
            return error

    phone = data.get('to')
    message = data.get('message') or data.get('text')
    if not message or not str(message).strip():
        log_sms(str(phone or 'UNBEKANNT'), '[Leer]', source, 'FAILED', 'Nachrichteninhalt ("message") fehlt')
        return jsonify({'status': 'error', 'message': 'Nachrichteninhalt ("message") fehlt'}), 400

    success, msg = dispatch_sms(phone, message, source)
    return jsonify({'status': 'success' if success else 'error', 'message': msg}), 200 if success else 500


@app.route('/api/v1/webhook', methods=['POST'])
def api_webhook():
    data = request.get_json(force=True, silent=True)
    is_json = data is not None
    if data is None:
        data = {}

    # Webhooks werden nur per API-Key angenommen (kein Login-Cookie -> kein CSRF)
    provided_key = request.headers.get('X-API-Key') or request.args.get('api_key')
    if not provided_key and isinstance(data, dict):
        provided_key = data.get('api_key')
    error = check_api_key(provided_key, 'Webhook')
    if error:
        return error

    try:
        # Kein JSON, sondern reiner Text (z. B. Shoutrrr generic)
        if not is_json:
            raw_text = request.get_data(as_text=True)
            if raw_text and raw_text.strip():
                phone = request.args.get('to') or request.args.get('phone')
                success, msg = dispatch_sms(phone, raw_text.strip(), 'WEBHOOK')
                return jsonify({'status': 'success' if success else 'error', 'message': msg}), 200 if success else 500

        if not isinstance(data, dict):
            data = {'message': data}

        phone = data.get('to') or data.get('phone') or data.get('number') or request.args.get('to')
        success, msg = dispatch_sms(phone, build_webhook_message(data), 'WEBHOOK')
        return jsonify({'status': 'success' if success else 'error', 'message': msg}), 200 if success else 500

    except Exception as e:
        logger.exception("Webhook konnte nicht verarbeitet werden")
        err_str = f"Webhook Error: {str(e)}"
        log_sms('UNBEKANNT', 'Webhook Verarbeitung', 'WEBHOOK', 'FAILED', err_str)
        return jsonify({'status': 'error', 'message': err_str}), 500


# --- SMTP-Server ----------------------------------------------------------------------

class Authenticator:
    # aiosmtpd >= 1.3 ruft den Authenticator mit (server, session, envelope, mechanism, auth_data) auf.
    # Bei PLAIN/LOGIN ist auth_data ein LoginPassword-Tupel mit bytes-Werten.
    def __call__(self, server, session, envelope, mechanism, auth_data):
        fail = AuthResult(success=False, handled=False)
        peer_ip = session.peer[0] if session.peer else 'unbekannt'
        key = f"smtp:{peer_ip}"
        if limiter.is_blocked(key):
            logger.warning("SMTP: Anmeldung von %s gesperrt (zu viele Fehlversuche)", peer_ip)
            return fail

        password = getattr(auth_data, 'password', None)
        if isinstance(password, (bytes, bytearray)) and password:
            settings = get_settings()
            api_key = settings.get('api_key')
            if api_key and hmac.compare_digest(bytes(password), api_key.encode('utf-8')):
                limiter.reset(key)
                return AuthResult(success=True, auth_data=auth_data)
            if verify_web_password(password.decode('utf-8', errors='replace'), settings):
                limiter.reset(key)
                return AuthResult(success=True, auth_data=auth_data)

        limiter.record_failure(key)
        logger.warning("SMTP: fehlgeschlagene Anmeldung (%s) von %s", mechanism, peer_ip)
        return fail


def html_to_text(markup):
    markup = re.sub(r'(?is)<(script|style)[^>]*>.*?</\1>', ' ', markup)
    markup = re.sub(r'(?i)<br\s*/?>|</p>|</div>', '\n', markup)
    text = html.unescape(re.sub(r'<[^>]+>', ' ', markup))
    lines = (re.sub(r'[ \t]+', ' ', line).strip() for line in text.splitlines())
    return '\n'.join(line for line in lines if line)


def extract_mail_text(msg):
    """Liefert den Text einer E-Mail: text/plain bevorzugt, sonst bereinigtes HTML."""
    plain, markup = None, None
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == 'attachment':
            continue
        ctype = part.get_content_type()
        if ctype not in ('text/plain', 'text/html'):
            continue
        payload = part.get_payload(decode=True) or b''
        charset = part.get_content_charset() or 'utf-8'
        try:
            text = payload.decode(charset, errors='replace')
        except LookupError:
            text = payload.decode('utf-8', errors='replace')
        if ctype == 'text/plain' and plain is None:
            plain = text
        elif ctype == 'text/html' and markup is None:
            markup = text

    if plain and plain.strip():
        return plain.strip()
    if markup:
        return html_to_text(markup)
    return ''


class SMTPSMSHandler:
    async def handle_DATA(self, server, session, envelope):
        try:
            msg = message_from_bytes(envelope.content, policy=email.policy.default)
            body = extract_mail_text(msg) or str(msg.get('Subject') or '').strip() or '[Kein Text]'

            loop = asyncio.get_running_loop()
            results = []
            for recipient in envelope.rcpt_tos:
                phone = normalize_phone(recipient.split('@')[0])
                # Versand blockiert -> im Thread-Pool, damit der SMTP-Server reaktionsfaehig bleibt
                success, _ = await loop.run_in_executor(None, dispatch_sms, phone, body, 'SMTP')
                results.append(success)

            if results and not any(results):
                return '554 SMS-Versand fehlgeschlagen'
            return '250 OK - SMS weitergeleitet'
        except Exception as e:
            logger.exception("SMTP-Nachricht konnte nicht verarbeitet werden")
            log_sms('UNBEKANNT', 'SMTP Nachricht', 'SMTP', 'FAILED', f"SMTP Error: {str(e)}")
            return '554 Internal Error'


def start_smtp_server():
    # Controller.start() betreibt den SMTP-Server in einem eigenen Thread mit eigener Event-Loop
    controller = Controller(
        SMTPSMSHandler(),
        hostname='0.0.0.0',
        port=SMTP_PORT,
        authenticator=Authenticator(),
        auth_required=True,
        auth_require_tls=False,
    )
    controller.start()
    logger.info("SMTP-Server laeuft auf Port %s", SMTP_PORT)
    return controller


if __name__ == '__main__':
    from waitress import serve

    start_smtp_server()
    logger.info("Web-UI und API laufen auf Port %s", WEB_PORT)
    serve(app, host='0.0.0.0', port=WEB_PORT, threads=8)
