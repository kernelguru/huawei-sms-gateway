import sqlite3

import database


def test_migrates_old_schema(tmp_path, monkeypatch):
    db_file = tmp_path / 'gateway.db'
    conn = sqlite3.connect(db_file)
    conn.execute('''CREATE TABLE sms_logs (id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP, recipient TEXT NOT NULL, message TEXT NOT NULL,
        source TEXT NOT NULL, status TEXT NOT NULL, error_details TEXT)''')
    conn.execute('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)')
    conn.execute("INSERT INTO sms_logs (recipient, message, source, status) VALUES ('+491', 'alt', 'API', 'SENT')")
    conn.execute("INSERT INTO settings VALUES ('web_password', 'admin'), ('api_key', 'secret123')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, 'DB_FILE', str(db_file))
    database.init_db()
    database.log_sms('+492', 'neu', 'API', 'SENT')

    logs = database.get_logs()
    assert [l['phone'] for l in logs] == ['+492', '+491']

    settings = database.get_settings()
    # Klartext-Passwort wurde in einen Hash umgewandelt, funktioniert aber weiter
    assert database.is_password_hash(settings['web_password'])
    assert database.verify_web_password('admin')
    assert settings['flask_secret_key']
    assert sorted(database.insecure_defaults()) == ['api_key', 'web_password']


def test_fresh_install_generates_random_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_FILE', str(tmp_path / 'gateway.db'))
    monkeypatch.delenv('WEB_PASSWORD', raising=False)
    monkeypatch.delenv('API_KEY', raising=False)
    database.init_db()
    settings = database.get_settings()
    assert len(settings['api_key']) >= 24
    assert not database.verify_web_password('admin')
    assert database.insecure_defaults() == []


def test_log_retention(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_FILE', str(tmp_path / 'gateway.db'))
    database.init_db()
    conn = database.get_db()
    conn.execute("INSERT INTO sms_logs (timestamp, phone, message, source, status) "
                 "VALUES ('2000-01-01 00:00:00', '+491', 'uralt', 'API', 'SENT')")
    conn.commit()
    conn.close()
    database.log_sms('+492', 'neu', 'API', 'SENT')
    assert [l['message'] for l in database.get_logs()] == ['neu']
