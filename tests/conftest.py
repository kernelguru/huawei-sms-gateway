import os
import sys
import tempfile

# Vor dem Import der App: Datenbank in ein temporaeres Verzeichnis legen
os.environ['DATA_DIR'] = tempfile.mkdtemp(prefix='sms-gateway-test-')
os.environ['WEB_PASSWORD'] = 'test-password'
os.environ['API_KEY'] = 'test-api-key-123'
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import app as appmod  # noqa: E402
import database  # noqa: E402

API_KEY = os.environ['API_KEY']
WEB_PASSWORD = os.environ['WEB_PASSWORD']


class FakeModem:
    """Ersetzt HuaweiGateway.send_sms und merkt sich alle Sendeversuche."""

    def __init__(self):
        self.calls = []
        self.mode = 'ok'

    def send_sms(self, url, user, pwd, phone, message):
        self.calls.append((phone, message))
        if self.mode == 'ok':
            return True, 'ok', False
        if self.mode == 'connection_error':
            return False, 'connection refused', True
        return False, 'modem error 113004', False


@pytest.fixture
def modem(monkeypatch):
    fake = FakeModem()
    monkeypatch.setattr(appmod.HuaweiGateway, 'send_sms', staticmethod(fake.send_sms))
    monkeypatch.setattr(appmod.time, 'sleep', lambda s: None)
    return fake


@pytest.fixture(autouse=True)
def reset_state():
    appmod.limiter.clear()
    database.save_setting('api_key', API_KEY)
    database.save_setting('web_password', WEB_PASSWORD)
    database.save_setting('default_phone', '+4900000')
    yield
    appmod.limiter.clear()


@pytest.fixture
def client():
    return appmod.app.test_client()


@pytest.fixture
def logged_in(client):
    assert client.post('/login', json={'password': WEB_PASSWORD}).status_code == 200
    return client
