# -*- coding: utf-8 -*-
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta

from werkzeug.security import check_password_hash, generate_password_hash

logger = logging.getLogger('sms-gateway')

# Nutzt vorrangig den gemappten Volume-Pfad, sonst Fallback auf das lokale Verzeichnis
DB_DIR = os.environ.get('DATA_DIR', '/app/data')
os.makedirs(DB_DIR, exist_ok=True)
DB_FILE = os.path.join(DB_DIR, 'gateway.db')

# SMS-Logeintraege, die aelter sind, werden automatisch geloescht (0 = nie loeschen)
LOG_RETENTION_DAYS = int(os.environ.get('LOG_RETENTION_DAYS', '90'))

# Werte frueherer Versionen, die oeffentlich im Repository standen
KNOWN_DEFAULT_PASSWORDS = {'admin'}
KNOWN_DEFAULT_API_KEYS = {'secret123', 'MeinGeheimerApiKey123'}

TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'


def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def is_password_hash(value):
    return isinstance(value, str) and value.startswith(('scrypt:', 'pbkdf2:'))


def hash_password(password):
    return generate_password_hash(password)


def verify_web_password(password, settings=None):
    if not password:
        return False
    stored = (settings or get_settings()).get('web_password') or ''
    if not is_password_hash(stored):
        return False
    return check_password_hash(stored, password)


def init_db():
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS sms_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            phone TEXT,
            message TEXT,
            source TEXT,
            status TEXT,
            error_details TEXT
        )
    ''')

    # Migration aelterer Datenbanken (gemountetes Volume aus frueheren Versionen)
    cursor.execute("PRAGMA table_info(sms_logs)")
    columns = [column[1] for column in cursor.fetchall()]
    # Fruehere Versionen nannten die Empfaenger-Spalte 'recipient'
    if 'recipient' in columns and 'phone' not in columns:
        cursor.execute("ALTER TABLE sms_logs RENAME COLUMN recipient TO phone")
    if 'error_details' not in columns:
        cursor.execute("ALTER TABLE sms_logs ADD COLUMN error_details TEXT")

    cursor.execute('SELECT key, value FROM settings')
    existing = {row['key']: row['value'] for row in cursor.fetchall()}

    def set_value(key, value):
        cursor.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, value))
        existing[key] = value

    for key, value in {
        'router_url': 'http://192.168.8.1',
        'router_user': 'admin',
        'router_password': '',
        'default_phone': '',
    }.items():
        if key not in existing:
            set_value(key, value)

    # API-Key: beim ersten Start aus der Umgebung oder zufaellig erzeugen
    if not existing.get('api_key'):
        api_key = os.environ.get('API_KEY') or secrets.token_urlsafe(24)
        set_value('api_key', api_key)
        if not os.environ.get('API_KEY'):
            logger.warning("Neuer API-Key erzeugt: %s (im Web-UI aenderbar)", api_key)

    # Web-Passwort: beim ersten Start aus der Umgebung oder zufaellig erzeugen
    if not existing.get('web_password'):
        password = os.environ.get('WEB_PASSWORD')
        if not password:
            password = secrets.token_urlsafe(12)
            logger.warning("Initiales Web-Passwort erzeugt: %s (bitte nach dem Login aendern)", password)
        set_value('web_password', hash_password(password))
    elif not is_password_hash(existing['web_password']):
        # Klartext-Passwort aus frueherer Version in einen Hash umwandeln
        set_value('web_password', hash_password(existing['web_password']))

    # Dauerhafter Schluessel fuer Session-Cookies (Login bleibt ueber Neustarts erhalten)
    if not existing.get('flask_secret_key'):
        set_value('flask_secret_key', secrets.token_hex(32))

    conn.commit()
    conn.close()


def insecure_defaults(settings=None):
    """Liefert eine Liste der noch aktiven, oeffentlich bekannten Standard-Zugangsdaten."""
    s = settings or get_settings()
    findings = []
    if any(verify_web_password(p, s) for p in KNOWN_DEFAULT_PASSWORDS):
        findings.append('web_password')
    if s.get('api_key') in KNOWN_DEFAULT_API_KEYS:
        findings.append('api_key')
    return findings


def get_settings():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT key, value FROM settings')
    rows = cursor.fetchall()
    conn.close()
    return {row['key']: row['value'] for row in rows}


def save_setting(key, value):
    if key == 'web_password':
        value = hash_password(value)
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, value))
    conn.commit()
    conn.close()


def log_sms(phone, message, source, status, error_details=None):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.now()
    cursor.execute('''
        INSERT INTO sms_logs (timestamp, phone, message, source, status, error_details)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (now.strftime(TIMESTAMP_FORMAT), phone, message, source, status, error_details))
    if LOG_RETENTION_DAYS > 0:
        cutoff = (now - timedelta(days=LOG_RETENTION_DAYS)).strftime(TIMESTAMP_FORMAT)
        cursor.execute('DELETE FROM sms_logs WHERE timestamp < ?', (cutoff,))
    conn.commit()
    conn.close()


def get_logs(limit=20):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, timestamp, phone, message, source, status, error_details FROM sms_logs ORDER BY id DESC LIMIT ?', (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_stats():
    """Kennzahlen fuer das Dashboard: Versand der letzten 24 Stunden und letzte SMS."""
    since = (datetime.now() - timedelta(hours=24)).strftime(TIMESTAMP_FORMAT)
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT
            SUM(CASE WHEN status = 'SENT' THEN 1 ELSE 0 END) AS sent_24h,
            SUM(CASE WHEN status != 'SENT' THEN 1 ELSE 0 END) AS failed_24h
        FROM sms_logs WHERE timestamp >= ?
    ''', (since,))
    row = cursor.fetchone()
    cursor.execute("SELECT timestamp FROM sms_logs WHERE status = 'SENT' ORDER BY id DESC LIMIT 1")
    last = cursor.fetchone()
    conn.close()
    return {
        'sent_24h': row['sent_24h'] or 0,
        'failed_24h': row['failed_24h'] or 0,
        'last_sent_at': last['timestamp'] if last else None,
    }
