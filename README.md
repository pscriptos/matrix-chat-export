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

![Übersicht mit gesicherten Chats, neuen Nachrichten und freiem Speicher](docs/screenshots/uebersicht.png)

<p align="center"><sub>Alle Screenshots zeigen erfundene Testdaten.</sub></p>

**Inhalt:** [Funktionen](#funktionen) · [Installation](#installation) · [Erste Schritte](#erste-schritte) · [Chats ansehen](#chats-ansehen-und-durchsuchen) · [Automatische Exporte](#automatische-exporte) · [Update von Version 1](#update-von-version-1) · [Häufige Fragen](#häufige-fragen)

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
- **Protokoll** — zeigt zu den letzten 100 Exporten, was wann passiert ist, bei laufenden Exporten live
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

Das fertige Image gibt es für `linux/amd64` und `linux/arm64`, läuft also auch auf einem Raspberry Pi mit 64-Bit-System. Selbst bauen geht auch, die Zeile dafür steht in der `docker-compose.yml`.

Die Anwendung ist anschließend unter `http://<host>:8092` erreichbar. Port und Netzwerk passt du bei Bedarf in der `docker-compose.yml` an.

**Aktualisieren:** vorher den Ordner `data` sichern, dann

```bash
git pull
docker compose pull
docker compose up -d
```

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
| `/app/exports` | Gespeicherte Chat-Exporte |
| `/app/store` | Matrix-Sitzung, Schlüssel, Einstellungen und Protokoll |

## Erste Schritte

### 1. Anmelden und mit Matrix verbinden

Öffne die App im Browser und melde dich mit `APP_PASSWORD` an. Verbinde sie danach mit deinem Matrix-Server. Am besten nimmst du **„Im Browser anmelden“**, dann bekommt die App eine eigene Sitzung. Benutzername und Passwort oder ein Access Token gehen auch.

Ein Admin-Zugang ist nicht nötig. Die App sieht nur Räume, in denen du selbst Mitglied bist.

### 2. Schlüssel für verschlüsselte Chats holen

![Konto mit Matrix-Anmeldung und Wiederherstellungsschlüssel](docs/screenshots/konto.png)

Gib unter **„Konto“** deinen Wiederherstellungsschlüssel ein. Er beginnt mit `Es`, dein Matrix-Client hat ihn beim Einrichten der Schlüsselsicherung angezeigt. Damit liest die App die Nachrichtenschlüssel aus dem Backup auf deinem Matrix-Server.

Kein Backup? Dann exportiere in Element die Raumschlüssel als Datei und lies sie über „Schlüsseldatei aus Element einlesen“ ein. Die Passphrase dazu legst du beim Export in Element selbst fest, sie ist nicht der Wiederherstellungsschlüssel.

### 3. Chats sichern

![Liste der Räume, die noch nicht gesichert sind](docs/screenshots/raeume.png)

Unter **„Räume“** findest du alles, was noch nicht gesichert ist. Ein Klick auf „Sichern“ startet den Export. Der erste Lauf kann bei großen Chats dauern, danach kommen nur noch neue Nachrichten dazu.

### 4. Auf dem Laufenden bleiben

![Gesicherte Chats mit Verlauf pro Monat](docs/screenshots/chats.png)

**„Chats“** zeigt pro Monat, was gesichert ist (blau), was neu ist (gelb) und wo der Server die meisten Medien schon gelöscht hat (grau). „Alle aktualisieren“ holt alles Neue in einem Rutsch.

Löscht dein Server alte Medien, trag die Frist unter **„Einstellungen“** ein. Dann warnt dich die Übersicht rechtzeitig.

## Chats ansehen und durchsuchen

![Chatansicht mit Bild und Sprachnachricht](docs/screenshots/chatansicht.png)

Die Chatansicht beginnt bei den neuesten Nachrichten und lädt beim Scrollen nach. Die Suche durchsucht immer den ganzen Chat, auch Bildtexte und Dateinamen:

![Suche mit Trefferliste](docs/screenshots/suche.png)

Ein Klick auf ein Bild oder Video öffnet die Großansicht. Mit den Pfeiltasten oder durch Wischen blätterst du weiter:

![Großansicht eines Bildes](docs/screenshots/grossansicht.png)

Das alles funktioniert auch ohne die App: ZIP herunterladen, entpacken und `chat.html` öffnen.

Auf dem Handy wandert die Navigation nach unten, helles und dunkles Design gibt es überall:

<img src="docs/screenshots/handy.png" alt="Übersicht auf dem Handy im dunklen Design" width="280" />

## Automatische Exporte

![Automatik mit Rhythmus, Uhrzeit und Kommandozeile](docs/screenshots/automatik.png)

Unter „Automatik“ einschalten, Rhythmus und Uhrzeit wählen, fertig. Die Zeit richtet sich nach `TZ`. War die App zum geplanten Zeitpunkt aus, holt sie den Export beim nächsten Start nach. Gab es Probleme, steht das auf der Übersicht, Einzelheiten findest du unter „Protokoll“.

Dafür einmal unter „Konto“ einrichten:

1. **Im Browser anmelden.** Ein eingefügter Access Token endet mit der Sitzung, aus der er stammt.
2. **Wiederherstellungsschlüssel eingeben** und „Für automatische Exporte merken“ eingeschaltet lassen.

Löscht dein Server Medien nach einer Frist, exportiere deutlich öfter als diese Frist. Dann schadet auch ein ausgefallener Lauf nicht.

### Protokoll

![Protokoll mit den Schritten eines Exports](docs/screenshots/protokoll.png)

Unter „Protokoll“ steht zu den letzten 100 Exporten, was wann passiert ist, auch zu automatischen. Läuft gerade einer, siehst du live mit. Löschst du einen Chat, verschwinden auch seine Einträge.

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

## Update von Version 1

1. **Sichere zuerst den Ordner `data`.** Er kann Nachrichten und Medien enthalten, die es auf dem Server nicht mehr gibt.
2. **Lege `APP_PASSWORD` in einer `.env` fest.** Die Weboberfläche ist jetzt immer mit einem Passwort geschützt.
3. Hole die neue Version: `git pull && docker compose pull && docker compose up -d`

Vorhandene Exporte bleiben erhalten und werden beim nächsten Export fortgesetzt. Alte Sitzungen und Schlüssel übernimmt die App, falls die Anmeldung abgelaufen ist, meldest du dich unter „Konto“ neu an.

## Häufige Fragen

**Einige Nachrichten werden als „nicht lesbar“ angezeigt.**
Dafür fehlt der Schlüssel. Gib unter „Konto“ den Wiederherstellungsschlüssel ein und aktualisiere den Chat. Was in deinem Schlüssel-Backup nicht enthalten ist, kann die App nicht entschlüsseln.

**Alte Bilder fehlen.**
Viele Server löschen Medien nach einer Frist. Was vor dem ersten Export gelöscht wurde, lässt sich nicht mehr holen. Alles, was einmal gesichert ist, bleibt.

**Die Matrix-Anmeldung ist abgelaufen.**
Das passiert vor allem mit eingefügten Access Tokens. Melde dich unter „Konto“ mit „Im Browser anmelden“ neu an, deine Exporte bleiben unverändert.

**Kann ich einen Export löschen und neu anlegen?**
Ja, aber neu geladen wird nur, was noch auf dem Server liegt. Lade dir vorher das ZIP herunter.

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