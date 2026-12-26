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
- **Bleibt erhalten** — was einmal gesichert ist, bleibt im Export, auch wenn der Server es später löscht
- **Übersicht** — zeigt pro Chat Monat für Monat, was gesichert ist, was neu ist und welche Medien der Server schon gelöscht hat. Mit eingetragener Löschfrist warnt die App rechtzeitig
- **Alle aktualisieren** — sichert alle Chats der Liste nacheinander, mit Fortschritt und Abbrechen
- **Automatik** — sichert alle Chats täglich, wöchentlich, monatlich, alle drei oder sechs Monate, direkt in der Weboberfläche einstellbar
- **Chatansicht** — beginnt bei den neuesten Nachrichten und lädt beim Scrollen nach. Die Suche findet Text, Bildtexte und Dateinamen im ganzen Chat, Bilder, Videos und Audio öffnen sich in einer Großansicht. Funktioniert auch offline aus dem ZIP
- **Kommandozeile** — für eigene Skripte, lässt sich in der Weboberfläche ein- und ausschalten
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
3. Für verschlüsselte Räume: unter „Konto“ den Wiederherstellungsschlüssel eingeben
4. Räume laden und die gewünschten Chats sichern
5. Export als HTML ansehen oder als ZIP herunterladen
6. Später genügt „Alle aktualisieren“

> **Hinweis:** Es wird kein Admin-Token benötigt. Ein normaler Benutzer-Access-Token ist ausreichend.
> Die Anwendung greift ausschließlich auf Räume zu, in denen der Benutzer Mitglied ist.

## Automatische Exporte

Unter „Automatik“ einschalten, Rhythmus und Uhrzeit wählen, fertig. Die Zeit richtet sich nach `TZ`. War die App zum geplanten Zeitpunkt aus, holt sie den Export beim nächsten Start nach. Gab es Probleme, steht das auf der Übersicht.

Dafür einmal unter „Konto“ einrichten:

1. **Im Browser anmelden.** Ein eingefügter Access Token endet mit der Sitzung, aus der er stammt.
2. **Wiederherstellungsschlüssel eingeben** und „Für automatische Exporte merken“ eingeschaltet lassen.

Löscht dein Server Medien nach einer Frist, exportiere deutlich öfter als diese Frist. Dann schadet auch ein ausgefallener Lauf nicht.

### Kommandozeile

Für eigene Skripte gibt es im Container den Befehl `mce`. Er ist ausgeschaltet, bis du ihn unter „Automatik“ erlaubst. Das schützt vor versehentlicher Nutzung, nicht vor jemandem, der auf dem Host schon Docker-Rechte hat.

Der Befehl nutzt die laufende App, Weboberfläche und Kommandozeile kommen sich also nicht in die Quere.

```bash
docker exec matrix-chat-export mce status                   # Anmeldung und Schlüssel prüfen
docker exec matrix-chat-export mce list                     # gesicherte Chats
docker exec matrix-chat-export mce list --rooms             # alle Räume des Kontos
docker exec matrix-chat-export mce export "Name oder ID"    # einzelne Chats sichern
docker exec matrix-chat-export mce export --all             # alle bereits gesicherten Chats aktualisieren
```

Beispiel für Cron, am ersten Tag jedes Monats um 03:15 Uhr. Mit `--quiet` gibt es nur bei Problemen eine Ausgabe:

```cron
15 3 1 * * docker exec matrix-chat-export mce export --all --quiet
```

| Exit-Code | Bedeutung |
|-----------|-----------|
| `0` | Alles vollständig gesichert |
| `1` | Mindestens ein Chat braucht Aufmerksamkeit, zum Beispiel unvollständig oder neue Nachrichten nicht lesbar |
| `2` | Nichts gestartet, zum Beispiel weil die Matrix-Anmeldung abgelaufen ist |

## Sicherheit

Der Wiederherstellungsschlüssel selbst wird nie gespeichert. Auf Wunsch merkt sich die App den daraus gewonnenen
Schlüssel für das Nachrichten-Backup. Bei sehr alten Matrix-Konten können beide identisch sein.

Im Datenverzeichnis liegen Chats, Schlüssel, der gemerkte Backup-Zugang und der Matrix-Zugang im Klartext. Es gehört nicht in ein Repository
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