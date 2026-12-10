# -*- coding: utf-8 -*-
import os
import ast
import hmac
import logging
import time
import asyncio
import threading
from functools import wraps
from email import message_from_bytes
from flask import Flask, request, jsonify, render_template, session, redirect, url_for

from database import init_db, get_settings, save_setting, log_sms, get_logs
from huawei_client import HuaweiGateway
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logger = logging.getLogger('sms-gateway')
# aiosmtpd protokolliert sonst jeden SMTP-Befehl
logging.getLogger('mail.log').setLevel(logging.WARNING)

# Felder, die nie in den SMS-Text gelangen duerfen (Zugangsdaten bzw. Steuerfelder)
WEBHOOK_CONTROL_KEYS = {'api_key', 'apikey', 'token', 'password', 'to', 'phone', 'number'}

init_db()
app = Flask(__name__)
app.secret_key = os.urandom(24)

WEB_PORT = 5000
SMTP_PORT = 1025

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
    if not configured_key:
        return True
    if not isinstance(provided_key, str):
        return False
    return hmac.compare_digest(provided_key.encode('utf-8'), configured_key.encode('utf-8'))

def dispatch_sms(phone, message, source):
    settings = get_settings()
    url = settings.get('router_url')
    user = settings.get('router_user')
    pwd = settings.get('router_password')
    default_phone = settings.get('default_phone')

    target_phone = phone if phone else default_phone
    if not target_phone:
        err = "Keine Rufnummer uebergeben und keine Standard-Zielrufnummer konfiguriert."
        log_sms('UNBEKANNT', message or '[Kein Text]', source, 'FAILED', err)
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

        error_detail = None if success else (msg or "Unbekannter Modem-Fehler")
        log_sms(target_phone, message, source, 'SENT' if success else 'FAILED', error_detail)
        return success, msg
    except Exception as e:
        err_msg = f"Modem Exception: {str(e)}"
        log_sms(target_phone, message, source, 'FAILED', err_msg)
        return False, err_msg

def parse_universal_payload(data):
    if isinstance(data, str):
        data_str = data.strip()
        if (data_str.startswith('{') and data_str.endswith('}')) or (data_str.startswith('[') and data_str.endswith(']')):
            try:
                parsed = ast.literal_eval(data_str)
                return parse_universal_payload(parsed)
            except Exception:
                pass
        return data_str, []

    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if str(k).lower() not in WEBHOOK_CONTROL_KEYS}

    if not isinstance(data, dict):
        if isinstance(data, list):
            texts = []
            for item in data:
                txt, _ = parse_universal_payload(item)
                if txt:
                    texts.append(txt)
            return " | ".join(texts), []
        return str(data), []

    # Direct Lookup für Shoutrr/Beszel Wurzel-Felder
    shoutrr_title = data.get('title') or data.get('subject') or data.get('topic')
    shoutrr_msg = data.get('message') or data.get('msg') or data.get('text') or data.get('content')

    if shoutrr_msg and isinstance(shoutrr_msg, str) and shoutrr_msg.strip() and shoutrr_msg != '{}':
        msg_str = shoutrr_msg.strip()
        if shoutrr_title and isinstance(shoutrr_title, str) and shoutrr_title.strip():
            title_str = shoutrr_title.strip()
            if not msg_str.lower().startswith(title_str.lower()):
                return f"{title_str}: {msg_str}", [title_str]
        return msg_str, [str(shoutrr_title)] if shoutrr_title else []

    header_keys = ['severity', 'level', 'type', 'source', 'event', 'event_type', 'title', 'subject', 'app', 'system', 'host']
    body_keys = ['message', 'msg', 'text', 'summary', 'description', 'content', 'payload', 'detail', 'details', 'body', 'value']

    header_parts = []
    body_text = None

    for hk in header_keys:
        if hk in data and data[hk] is not None:
            val = str(data[hk]).strip()
            if val and val.lower() not in [p.lower() for p in header_parts]:
                header_parts.append(val)

    for bk in body_keys:
        if bk in data and data[bk] is not None:
            txt, sub_headers = parse_universal_payload(data[bk])
            if txt and txt != '{}':
                body_text = txt
                header_parts.extend([sh for sh in sub_headers if sh not in header_parts])
                break

    if not body_text:
        non_header_vals = []
        for k, v in data.items():
            if k not in header_keys and v is not None:
                txt, _ = parse_universal_payload(v)
                if txt and txt != '{}':
                    non_header_vals.append(txt)
        if non_header_vals:
            body_text = " - ".join(non_header_vals)

    if not body_text or body_text == '{}':
        body_text = "Beszel Notification / Test-Alert empfangen"

    return body_text, header_parts

@app.route('/login', methods=['GET', 'POST'])
def login_page():
    if request.method == 'POST':
        data = request.get_json(silent=True) or request.form
        password = data.get('password')
        s = get_settings()
        if password and password == s.get('web_password'):
            session['logged_in'] = True
            return jsonify({'status': 'success'}), 200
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

@app.route('/api/v1/settings', methods=['GET', 'POST'])
@login_required
def api_settings():
    if request.method == 'POST':
        data = request.get_json() or {}
        for key in ['router_url', 'router_user', 'router_password', 'default_phone', 'api_key', 'web_password']:
            if key in data and data[key] != '':
                save_setting(key, data[key])
        return jsonify({'status': 'success', 'message': 'Einstellungen gespeichert'}), 200

    settings = get_settings()
    return jsonify({
        'router_url': settings.get('router_url'),
        'router_user': settings.get('router_user'),
        'has_password': bool(settings.get('router_password')),
        'default_phone': settings.get('default_phone'),
        'api_key': settings.get('api_key')
    }), 200

@app.route('/api/v1/logs', methods=['GET'])
@login_required
def api_logs():
    try:
        logs = get_logs(20)
        return jsonify(logs), 200
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

@app.route('/api/v1/sms/send', methods=['POST'])
def api_send_sms():
    data = request.get_json(silent=True) or {}
    s = get_settings()
    configured_key = s.get('api_key')
    
    if session.get('logged_in'):
        pass
    else:
        provided_key = request.headers.get('X-API-Key') or data.get('api_key') or request.args.get('api_key')
        if not api_key_valid(provided_key, configured_key):
            logger.warning("API: ungueltiger oder fehlender API-Key von %s", request.remote_addr)
            return jsonify({'status': 'error', 'message': 'Ungueltiger oder fehlender API-Key'}), 401

    phone = data.get('to')
    message = data.get('message') or data.get('text')
    source = 'WEB' if session.get('logged_in') else 'API'
    
    if not message:
        log_sms(phone or 'UNBEKANNT', '[Leer]', source, 'FAILED', 'Nachrichteninhalt ("message") fehlt')
        return jsonify({'status': 'error', 'message': 'Nachrichteninhalt ("message") fehlt'}), 400

    success, msg = dispatch_sms(phone, message, source)
    return jsonify({'status': 'success' if success else 'error', 'message': msg}), 200 if success else 500

@app.route('/api/v1/webhook', methods=['POST'])
def api_webhook():
    try:
        s = get_settings()
        configured_key = s.get('api_key')

        # API-Key Prüfen
        provided_key = (
            request.headers.get('X-API-Key') 
            or request.args.get('api_key')
        )
        
        # Versuche JSON zu lesen
        data = request.get_json(force=True, silent=True) or {}
        if not provided_key and isinstance(data, dict):
            provided_key = data.get('api_key')

        if not session.get('logged_in'):
            if not api_key_valid(provided_key, configured_key):
                logger.warning("Webhook: ungueltiger oder fehlender API-Key von %s", request.remote_addr)
                return jsonify({'status': 'error', 'message': 'Ungueltiger oder fehlender API-Key'}), 401

        # Fallback falls kein JSON gesendet wurde sondern Raw Data / Plain Text (z.B. von Shoutrr)
        if not data:
            raw_text = request.get_data(as_text=True)
            if raw_text and raw_text.strip():
                final_message = raw_text.strip()
                phone = request.args.get('to') or request.args.get('phone')
                success, msg = dispatch_sms(phone, final_message, 'WEBHOOK')
                return jsonify({'status': 'success' if success else 'error', 'message': msg}), 200 if success else 500

        if not isinstance(data, dict):
            data = {'message': data}

        phone = data.get('to') or data.get('phone') or data.get('number')
        body, headers = parse_universal_payload(data)

        if 'monitor' in data and isinstance(data['monitor'], dict) and 'heartbeat' in data:
            monitor_name = data['monitor'].get('name', 'Dienst')
            status = "DOWN" if data.get('heartbeat', {}).get('status') == 0 else "UP"
            msg_text = data.get('heartbeat', {}).get('msg', '')
            final_message = f"[UPTIME KUMA - {monitor_name}] Status: {status} ({msg_text})"
        else:
            if headers and not body.startswith('['):
                prefix = " - ".join([h.upper() if len(h) <= 8 else h for h in headers])
                final_message = f"[{prefix}] {body}"
            else:
                final_message = body

        success, msg = dispatch_sms(phone, final_message, 'WEBHOOK')
        return jsonify({'status': 'success' if success else 'error', 'message': msg}), 200 if success else 500

    except Exception as e:
        err_str = f"Webhook Error: {str(e)}"
        log_sms('UNBEKANNT', 'Webhook Verarbeitung', 'WEBHOOK', 'FAILED', err_str)
        return jsonify({'status': 'error', 'message': err_str}), 500

class Authenticator:
    # aiosmtpd >= 1.3 ruft den Authenticator mit (server, session, envelope, mechanism, auth_data) auf.
    # Bei PLAIN/LOGIN ist auth_data ein LoginPassword-Tupel mit bytes-Werten.
    def __call__(self, server, session, envelope, mechanism, auth_data):
        fail = AuthResult(success=False, handled=False)
        password = getattr(auth_data, 'password', None)
        if not isinstance(password, (bytes, bytearray)) or not password:
            return fail

        s = get_settings()
        for candidate in (s.get('api_key'), s.get('web_password')):
            if candidate and hmac.compare_digest(password, candidate.encode('utf-8')):
                return AuthResult(success=True, auth_data=auth_data)

        logger.warning("SMTP: fehlgeschlagene Anmeldung (%s) von %s", mechanism, session.peer)
        return fail

class SMTPSMSHandler:
    async def handle_DATA(self, server, session, envelope):
        try:
            msg = message_from_bytes(envelope.content)
            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    if part.get_content_type() == 'text/plain' and 'attachment' not in str(part.get('Content-Disposition')):
                        body = part.get_payload(decode=True).decode('utf-8', errors='ignore')
                        break
            else:
                body = msg.get_payload(decode=True).decode('utf-8', errors='ignore')

            if not body.strip():
                body = msg.get('Subject', '[Kein Text]')

            for recipient in envelope.rcpt_tos:
                phone_part = recipient.split('@')[0]
                phone = phone_part if phone_part.replace('+', '').isdigit() else None
                dispatch_sms(phone, body.strip(), 'SMTP')

            return '250 OK - SMS weitergeleitet'
        except Exception as e:
            log_sms('UNBEKANNT', 'SMTP Nachricht', 'SMTP', 'FAILED', f"SMTP Error: {str(e)}")
            return '554 Internal Error'

def run_smtp_server():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    handler = SMTPSMSHandler()
    controller = Controller(
        handler, 
        hostname='0.0.0.0', 
        port=SMTP_PORT, 
        authenticator=Authenticator(),
        auth_required=True,
        auth_require_tls=False
    )
    controller.start()
    loop.run_forever()

if __name__ == '__main__':
    threading.Thread(target=run_smtp_server, daemon=True).start()
    app.run(host='0.0.0.0', port=WEB_PORT)
