import smtplib
import socket

import pytest
from aiosmtpd.controller import Controller

import app as appmod
from conftest import API_KEY, WEB_PASSWORD


@pytest.fixture
def smtp_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    controller = Controller(appmod.SMTPSMSHandler(), hostname='127.0.0.1', port=port,
                            authenticator=appmod.Authenticator(), auth_required=True, auth_require_tls=False)
    controller.start()
    yield port
    controller.stop()


def test_wrong_password_rejected(smtp_port, modem):
    with smtplib.SMTP('127.0.0.1', smtp_port) as smtp:
        with pytest.raises(smtplib.SMTPAuthenticationError) as exc:
            smtp.login('admin', 'falsch')
        assert exc.value.smtp_code == 535


@pytest.mark.parametrize('password', [API_KEY, WEB_PASSWORD])
def test_send_plain_mail(smtp_port, modem, password):
    with smtplib.SMTP('127.0.0.1', smtp_port) as smtp:
        smtp.login('admin', password)
        smtp.sendmail('a@example.org', ['+4917123@sms.local'], 'Subject: Test\r\n\r\nHallo SMTP')
    assert modem.calls == [('+4917123', 'Hallo SMTP')]


def test_latin1_and_html_mail(smtp_port, modem):
    latin1 = ('Subject: x\r\nContent-Type: text/plain; charset=iso-8859-1\r\n'
              'Content-Transfer-Encoding: 8bit\r\n\r\n').encode() + 'Störung im Netz'.encode('latin-1')
    html_mail = ('Subject: x\r\nContent-Type: text/html; charset=utf-8\r\n\r\n'
                 '<html><body><p>Server <b>down</b></p><style>p{}</style></body></html>')
    with smtplib.SMTP('127.0.0.1', smtp_port) as smtp:
        smtp.login('admin', API_KEY)
        smtp.sendmail('a@example.org', ['+4917123@sms.local'], latin1)
        smtp.sendmail('a@example.org', ['+4917123@sms.local'], html_mail)
    assert [m for _, m in modem.calls] == ['Störung im Netz', 'Server down']


def test_failed_sms_returns_554(smtp_port, modem):
    modem.mode = 'modem_error'
    with smtplib.SMTP('127.0.0.1', smtp_port) as smtp:
        smtp.login('admin', API_KEY)
        with pytest.raises(smtplib.SMTPDataError) as exc:
            smtp.sendmail('a@example.org', ['+4917123@sms.local'], 'Subject: x\r\n\r\ny')
        assert exc.value.smtp_code == 554
