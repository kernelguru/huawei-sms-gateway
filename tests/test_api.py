from conftest import API_KEY

import app as appmod

H = {'X-API-Key': API_KEY}


def test_api_requires_key(client, modem):
    assert client.post('/api/v1/sms/send', json={'message': 'x'}).status_code == 401
    assert client.post('/api/v1/sms/send', json={'message': 'x'}, headers={'X-API-Key': 'falsch'}).status_code == 401
    r = client.post('/api/v1/sms/send', json={'to': '0170 123 45-67', 'message': 'Hallo'}, headers=H)
    assert r.status_code == 200
    assert modem.calls == [('01701234567', 'Hallo')]


def test_failed_auth_is_not_written_to_sms_log(client, modem):
    before = len(appmod.get_logs(1000))
    client.post('/api/v1/webhook?api_key=falsch', json={'msg': 'x'})
    assert len(appmod.get_logs(1000)) == before


def test_lockout_after_too_many_failures(client, modem):
    for _ in range(appmod.MAX_AUTH_FAILURES):
        assert client.post('/login', json={'password': 'falsch'}).status_code == 401
    assert client.post('/login', json={'password': 'test-password'}).status_code == 429


def test_webhook_ignores_session_cookie(logged_in, modem):
    # Webhook nur per API-Key (Schutz vor CSRF ueber das Login-Cookie)
    assert logged_in.post('/api/v1/webhook', json={'msg': 'x'}).status_code == 401


def test_webhook_never_leaks_api_key(client, modem):
    r = client.post('/api/v1/webhook', json={'api_key': API_KEY, 'to': '+4917', 'alert': 'Disk voll'})
    assert r.status_code == 200
    assert modem.calls == [('+4917', 'Disk voll')]


def test_webhook_title_and_severity_prefix(client, modem):
    client.post('/api/v1/webhook', headers=H, json={'title': 'Alert', 'message': 'Systemfehler'})
    client.post('/api/v1/webhook', headers=H, json={'severity': 'critical', 'host': 'nas', 'message': 'Disk voll'})
    assert [m for _, m in modem.calls] == ['[ALERT] Systemfehler', '[CRITICAL - NAS] Disk voll']


def test_webhook_uptime_kuma(client, modem):
    client.post('/api/v1/webhook', headers=H, json={
        'msg': '[web] [Down] timeout', 'monitor': {'name': 'web'}, 'heartbeat': {'status': 0, 'msg': 'timeout'}})
    assert modem.calls[0][1] == '[UPTIME KUMA - web] Status: DOWN (timeout)'


def test_webhook_list_and_plain_text(client, modem):
    assert client.post('/api/v1/webhook', headers=H, json=['a', 'b']).status_code == 200
    assert client.post('/api/v1/webhook', headers=H, data='Nur Text',
                       content_type='text/plain').status_code == 200
    assert [m for _, m in modem.calls] == ['a | b', 'Nur Text']


def test_retry_only_on_connection_errors(client, modem):
    modem.mode = 'connection_error'
    client.post('/api/v1/sms/send', json={'message': 'x'}, headers=H)
    assert len(modem.calls) == 2

    modem.calls.clear()
    modem.mode = 'modem_error'
    client.post('/api/v1/sms/send', json={'message': 'x'}, headers=H)
    assert len(modem.calls) == 1


def test_invalid_phone_and_long_message(client, modem):
    r = client.post('/api/v1/sms/send', json={'to': 'abc', 'message': 'x'}, headers=H)
    assert r.status_code == 500 and modem.calls == []
    client.post('/api/v1/sms/send', json={'message': 'x' * 2000}, headers=H)
    assert len(modem.calls[0][1]) == appmod.MAX_SMS_LENGTH


def test_settings_validation_and_password_change(logged_in, client):
    assert logged_in.post('/api/v1/settings', json={'web_password': 'kurz'}).status_code == 400
    assert logged_in.post('/api/v1/settings', json={'router_url': 'ftp://x'}).status_code == 400
    assert logged_in.post('/api/v1/settings', json={'web_password': 'neues-passwort'}).status_code == 200
    data = logged_in.get('/api/v1/settings').get_json()
    assert 'web_password' not in data and data['insecure_defaults'] == []
    logged_in.get('/logout')
    assert client.post('/login', json={'password': 'neues-passwort'}).status_code == 200


def test_healthz_and_security_headers(client):
    r = client.get('/healthz')
    assert r.status_code == 200
    assert r.headers['X-Frame-Options'] == 'DENY'


def test_stats(logged_in, modem):
    before = logged_in.get('/api/v1/stats').get_json()
    logged_in.post('/api/v1/sms/send', json={'message': 'ok'})
    modem.mode = 'modem_error'
    logged_in.post('/api/v1/sms/send', json={'message': 'kaputt'})
    after = logged_in.get('/api/v1/stats').get_json()
    assert after['sent_24h'] == before['sent_24h'] + 1
    assert after['failed_24h'] == before['failed_24h'] + 1
    assert after['last_sent_at']
