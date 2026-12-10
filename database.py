# -*- coding: utf-8 -*-
import os
import sqlite3
from datetime import datetime

# Nutzt vorrangig den gemappten Volume-Pfad, sonst Fallback auf das lokale Verzeichnis
DB_DIR = os.environ.get('DATA_DIR', '/app/data')
if not os.path.exists(DB_DIR):
    os.makedirs(DB_DIR, exist_ok=True)

DB_FILE = os.path.join(DB_DIR, 'gateway.db')

def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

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

    defaults = {
        'router_url': 'http://192.168.8.1',
        'router_user': 'admin',
        'router_password': '',
        'default_phone': '',
        'api_key': 'secret123',
        'web_password': 'admin'
    }
    for k, v in defaults.items():
        cursor.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (k, v))
        
    conn.commit()
    conn.close()

def get_settings():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT key, value FROM settings')
    rows = cursor.fetchall()
    conn.close()
    return {row['key']: row['value'] for row in rows}

def save_setting(key, value):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, value))
    conn.commit()
    conn.close()

def log_sms(phone, message, source, status, error_details=None):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cursor.execute('''
        INSERT INTO sms_logs (timestamp, phone, message, source, status, error_details)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (now, phone, message, source, status, error_details))
    conn.commit()
    conn.close()

def get_logs(limit=20):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, timestamp, phone, message, source, status, error_details FROM sms_logs ORDER BY id DESC LIMIT ?', (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]
