# Huawei 5G CPE SMS Gateway (H153-381)

Ein schlankes Docker-Gateway für Huawei 5G/LTE CPE Router (z. B. H153-381, B535, B818), das SMS über das Modem verschickt: per Web-Oberfläche, REST-API, Webhook (Uptime Kuma, Beszel, Apprise, Shoutrrr …) oder E-Mail (SMTP).

## Features

- **Web-Interface:** SMS manuell versenden, Router-Zugangsdaten, Standard-Rufnummer, API-Key und Passwort konfigurieren, Logbuch der letzten Nachrichten.
- **REST-API & universeller Webhook:** versteht JSON von Uptime Kuma, Beszel, Grafana, Home Assistant, Zabbix u. a. sowie reinen Text.
- **SMTP-Server:** E-Mails an `+491701234567@sms.local` werden als SMS weitergeleitet (Port 1025, mit Anmeldung).

## Schnellstart

```bash
docker compose up -d
docker logs huawei_sms_gateway   # zeigt beim ersten Start das Web-Passwort und den API-Key
```

Danach `http://<server-ip>:5000` im Browser öffnen, anmelden und unter **Einstellungen** die Router-Zugangsdaten eintragen. Das Initialpasswort bitte sofort ändern.

Statt zufälliger Zugangsdaten können beim **ersten** Start auch `WEB_PASSWORD` und `API_KEY` als Umgebungsvariablen gesetzt werden. Danach gelten die Werte aus der Datenbank (änderbar im Web-UI).

> **Update von einer älteren Version:** Die bestehende Datenbank wird automatisch umgestellt. Das Web-Passwort wird dabei verschlüsselt (gehasht) gespeichert. Solange noch das alte Standardpasswort `admin` oder ein alter Standard-API-Key aktiv ist, zeigt das Web-UI eine Warnung.

## Konfiguration (Umgebungsvariablen)

| Variable | Standard | Bedeutung |
|---|---|---|
| `TZ` | – | Zeitzone für die Zeitstempel, z. B. `Europe/Berlin` |
| `WEB_PASSWORD` | zufällig | Web-Passwort beim ersten Start |
| `API_KEY` | zufällig | API-Key beim ersten Start |
| `MAX_SMS_LENGTH` | `640` | Längere Nachrichten werden gekürzt |
| `LOG_RETENTION_DAYS` | `90` | Logbuch-Einträge älter als X Tage werden gelöscht (`0` = nie) |
| `MAX_AUTH_FAILURES` | `5` | Fehlversuche pro IP, bevor Login/API/SMTP gesperrt werden |
| `LOCKOUT_SECONDS` | `900` | Dauer der Sperre |
| `TRUST_PROXY` | `false` | Hinter einem Reverse Proxy: Client-IP aus `X-Forwarded-For` übernehmen |
| `SESSION_COOKIE_SECURE` | `false` | Login-Cookie nur über HTTPS senden (bei Reverse Proxy mit TLS) |

## API

Der API-Key wird bevorzugt als Header `X-API-Key` übergeben. Alternativ als URL-Parameter `?api_key=` (landet dann aber in Proxy-Logs) oder im JSON-Body als `api_key`.

### SMS senden

```bash
curl -X POST http://SERVER_IP:5000/api/v1/sms/send \
  -H "X-API-Key: DEIN_KEY" -H "Content-Type: application/json" \
  -d '{"to": "+491701234567", "message": "Hallo"}'
```

Ohne `to` wird die Standard-Zielrufnummer verwendet.

### Webhook

```bash
curl -X POST http://SERVER_IP:5000/api/v1/webhook \
  -H "X-API-Key: DEIN_KEY" -H "Content-Type: application/json" \
  -d '{"title": "Alert", "severity": "critical", "message": "Disk voll"}'
# SMS-Text: [CRITICAL - ALERT] Disk voll
```

- Text kommt aus `message`, `msg`, `text`, `summary`, `description`, `content` …
- `title`, `severity`, `host` usw. werden als `[PRÄFIX]` vorangestellt.
- Uptime-Kuma-Benachrichtigungen werden erkannt: `[UPTIME KUMA - Name] Status: DOWN (…)`.
- Empfänger optional über `to`, `phone` oder `number` (im Body) bzw. `?to=` (URL).
- Reiner Text (kein JSON) wird direkt als SMS verschickt.

### Apprise

```
json://SERVER_IP:5000/api/v1/webhook?+X-API-Key=DEIN_KEY
```

Das `+` vor `X-API-Key` lässt Apprise den Key als HTTP-Header senden (bei HTTPS: `jsons://`). Ein normales `?api_key=` gibt Apprise bei `json://` nicht an den Server weiter, der Aufruf wird dann mit 401 abgelehnt.

### SMTP

| Einstellung | Wert |
|---|---|
| Server / Port | `SERVER_IP` / `1025` |
| Benutzer | beliebig |
| Passwort | API-Key oder Web-Passwort |
| Empfänger | `+491701234567@sms.local` (ohne gültige Nummer → Standard-Zielrufnummer) |

Der SMTP-Server bietet kein TLS. Er sollte daher nur im lokalen Netz erreichbar sein.

## Entwicklung

```bash
pip install -r requirements-dev.txt
python -m pytest tests
```

Die GitHub Action führt die Tests aus und baut danach das Image für `linux/amd64` und `linux/arm64` (`ghcr.io/kernelguru/huawei-sms-gateway`).
