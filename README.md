<p align="center">
  <a href="https://techniverse.net">
    <img src="https://assets.techniverse.net/f1/git/graphics/repo-techniverse-logo.png" alt="Techniverse Community" height="70" />
  </a>
</p>

<h1 align="center">Matrix Chat Export</h1>

<h4 align="center">
  Web-basiertes Tool zum Exportieren von Matrix-Chaträumen inkl. Medien und E2E-Verschlüsselung
</h4>

<h6 align="center">
  <a href="https://www.cleveradmin.de">🏰 Website</a>
  ·
  <a href="https://techniverse.net">📰 Community</a>
  ·
  <a href="https://social.techniverse.net/@donnerwolke">🐘 Mastodon</a>
  ·
  <a href="https://matrix.to/#/#support:techniverse.net">💬 Support</a>
</h6>
<br><br>


## Funktionen

- **Matrix-Chaträume exportieren** — vollständiger Nachrichtenverlauf als HTML-Datei
- **Medien-Download** — Bilder, Videos, Audio, Dateien und Sticker werden mitgespeichert
- **E2E-Verschlüsselung** — holt die Schlüssel mit deinem Wiederherstellungsschlüssel (beginnt mit `Es`) aus dem Backup auf dem Matrix-Server, alternativ aus einer exportierten Schlüsseldatei
- **Inkrementeller Export** — bei erneutem Export werden nur neue Nachrichten geladen. Nach einem Abbruch holt der nächste Export den Rest
- **Eigenes Passwort** — die Weboberfläche und alle Exporte sind nur nach Anmeldung erreichbar
- **ZIP-Download** — fertigen Export als ZIP-Archiv herunterladen
- **Drei Login-Methoden** — Anmeldung im Browser über den Matrix-Server (SSO), per Benutzername/Passwort oder Access Token
- **Session-Wiederherstellung** — bestehende Sitzungen werden automatisch wiederhergestellt

## Voraussetzungen

- Docker & Docker Compose

## Installation

```bash
git clone https://git.techniverse.net/scriptos/matrix-chat-export.git
cd matrix-chat-export
echo "APP_PASSWORD=ein-langes-passwort" > .env
docker compose up -d
```

Die Anwendung ist anschließend unter `http://<host>:8092` erreichbar.

## Konfiguration

| Variable | Beschreibung | Standard |
|----------|-------------|----------|
| `APP_PASSWORD` | Passwort für die Weboberfläche. Fehlt es, erzeugt die App bei jedem Start ein neues und schreibt es ins Log | – |
| `PUBLIC_URL` | Öffentliche Adresse hinter einem Reverse Proxy, z. B. `https://export.example.com` | – |
| `TZ` | Zeitzone, auch für die Uhrzeiten im Export | `Europe/Berlin` |
| `LOG_LEVEL` | Log-Level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) | `INFO` |

### Volumes

| Pfad (Container) | Beschreibung |
|-------------------|-------------|
| `/app/exports` | Gespeicherte Chat-Exports |
| `/app/store` | Session-Daten und importierte Schlüssel |

## Verwendung

1. Anwendung im Browser öffnen und mit `APP_PASSWORD` anmelden
2. Mit dem Matrix-Homeserver verbinden (im Browser, per Passwort oder Token)
3. Für verschlüsselte Räume: Wiederherstellungsschlüssel eingeben
4. Raum auswählen und Export starten
5. Export als HTML ansehen oder als ZIP herunterladen

> **Hinweis:** Es wird kein Admin-Token benötigt. Ein normaler Benutzer-Access-Token ist ausreichend.
> Die Anwendung greift ausschließlich auf Räume zu, in denen der Benutzer Mitglied ist.

## Sicherheit

Im Datenverzeichnis liegen Chats, Schlüssel und der Matrix-Zugang im Klartext. Es gehört nicht in ein Repository
und sollte nur für den Docker-Host lesbar sein. Von außen betreibst du die App am besten nur hinter HTTPS.

## Entwicklung

```bash
pip install -r requirements-dev.txt
pytest
```

## Technologie

- **Backend:** Python 3.13, FastAPI, matrix-nio
- **Container:** Docker mit Python-Slim Base Image


<br><br>
<p align="center">
  <img src="https://assets.techniverse.net/f1/git/graphics/gray0-catonline.svg" alt="">
</p>

<p align="center">
  <sub>
     © Patrick Asmus · Techniverse Network · <a href="./LICENSE">Lizenz</a>
  </sub>
</p>