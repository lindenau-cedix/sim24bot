# sim24 mit docker compose deployen

> **Hinweis:** Das ist der empfohlene Deploymentweg. Der alte
> `systemd/install-user-service.sh` bleibt im Repo, ist aber nicht mehr
> der primäre Pfad – wer noch ein nacktes Linux ohne Docker hostet, kann
> ihn weiterhin nutzen (das Tool selbst hat keine Docker-Abhängigkeit).

## Voraussetzungen

- Docker Engine ≥ 20.10 mit Compose v2 (`docker compose …`, **nicht**
  `docker-compose`).
- Gültige sim24-Zugangsdaten (eine Variante):
  - `./config.json`  → `{"user": "...", "password": "..."}`
  - `./credentials.txt` → `benutzer:passwort`
  - `.env` (Compose-Env) → `SIM24_USER=…`, `SIM24_PASS=…` (höchste Priorität)

## Schnellstart

```bash
# 1. Repository klonen
git clone <repo-url> sim24 && cd sim24

# 2. Zugangsdaten vorbereiten (eine der drei Varianten)
echo 'maxmustermann:meinGeheimesPasswort' > credentials.txt
chmod 600 credentials.txt
# oder: cp config.example.json config.json und ausfüllen
# oder: cp .env.example .env und mit $EDITOR anpassen

# 3. (Optional) Captcha-OCR-Modell – drei Optionen, eine reicht:
#
#    a) Vortrainiertes Modell ins Image backen:
#       Wer bereits ein trainiertes models/captcha_net.pt hat (entweder
#       lokal gebaut oder per `docker compose run ... train` erzeugt und
#       ins Repo gelegt), kopiert es nach models/ und macht `docker compose
#       build`. Das Dockerfile uebernimmt die Datei automatisch ins Image
#       unter /app/models/captcha_net.pt. sim24.py findet sie dort
#       ohne weitere Konfiguration.
#
#    b) Modell zur Laufzeit per bind-mount einspielen:
#       Wenn das Image ohne Modell gebaut wurde (frischer Klon ohne
#       models/captcha_net.pt), legt man die Datei ins Repo unter
#       models/captcha_net.pt – das Volume ./models:/app/models reicht
#       sie automatisch in den Container durch.
#
#    c) Frisch im Container trainieren – dauert auf CPU 10-30 min,
#       auf GPU Sekunden. ACHTUNG: die Trainingsbilder (examples/ +
#       examples1/, 75 echte sim24-Captchas aus dem Upstream-Repo
#       lindenau-cedix/sim24_captcha) liegen in diesem Checkout NICHT
#       vor und sind auch nicht im Image. Sie muessen vorher beschafft
#       und gemountet werden, sonst meldet der CLI
#       "No labelled captchas found in ['examples']":
#
#       git clone --depth 1 https://github.com/lindenau-cedix/sim24_captcha.git /tmp/cap
#       cp -r /tmp/cap/examples /tmp/cap/examples1 .
#
docker compose run --rm -v "$PWD/examples:/app/examples:ro" \
                    -v "$PWD/examples1:/app/examples1:ro" \
                    sim24 python3 /app/captcha_solver_cli.py train \
                    --data examples examples1
#       trainiertes Modell landet in ./models/captcha_net.pt und wird
#       vom Container per bind-mount gelesen (Variante b).

# 4. Bauen + starten
docker compose build
docker compose up -d
docker compose logs -f
```

> **Hinweis Modell-Integration:** Wenn `models/captcha_net.pt` im
> Repo liegt (egal ob selbst gebaut oder mitkopiert), wird sie beim
> `docker compose build` automatisch ins Image uebernommen
> (`COPY models/ /app/models/`). Fehlt sie im Build-Kontext, laeuft der
> Build trotzdem durch und gibt einen klaren Hinweis aus – das Image
> startet dann ohne Modell, und sim24 faellt auf die manuelle
> Captcha-Eingabe (Antwortdatei / Env) zurueck.

## Was passiert beim Start

Der Compose-Stack startet einen einzigen Container (`sim24-monitor`), der
im Vordergrund `python3 sim24.py monitor --mode button-poll …` ausführt –
also dauerhaft den „Buchen"-Button prüft und sofort nachbucht, sobald er
aktiv ist (kein Speedtest, kein CDN-Endpoint). Der `command:`-Block in
`docker-compose.yml` überschreibt dabei den `CMD` aus dem `Dockerfile`;
wer lieber den klassischen Speedtest-Monitor will, tauscht den Block gegen
den auskommentierten `ALT`-Block. Logs landen via `docker compose logs -f`
auf der Konsole; ohne `-f` kann man sie z. B. mit `journalctl -u docker`
oder einem Log-Collector (Promtail/Loki etc.) abholen.

### Der Login bleibt erhalten

Der Monitor meldet sich **nicht** bei jedem Poll-Tick neu an – ein Login
kostet bei sim24 ein Captcha (und bei aktivem 2FA einen Code). Stattdessen
wird die Sitzung (Cookie-Session) über alle Ticks hinweg weiterverwendet;
neu angemeldet wird nur, wenn sim24 die Sitzung wirklich verworfen hat
(die Seite zeigt dann wieder das Login-Formular).

Damit das auch über `docker compose restart` bzw. einen Absturz hinaus
klappt, legt sim24.py die Session-Cookies in
`./captcha-runtime/cookies.json` ab (gemountetes Volume, auf dem Host
sichtbar) und liest sie beim nächsten Start wieder ein:

```
4 gespeicherte Session-Cookies geladen (/app/captcha-runtime/cookies.json).
[2/?] Nachbuchseite laden ...
[2026-12-13 16:44:00] Poll: 'Buchen' = nein (Button derzeit deaktiviert – noch Datenvolumen vorhanden).
```

Im Log siehst du also an einem **„Login OK."**, dass tatsächlich neu
angemeldet wurde (mit Captcha/2FA). Fehlt diese Zeile, wird die
bestehende Sitzung weiterverwendet.

Die Datei enthält gültige Sitzungs-Token und wird mit `chmod 600`
angelegt. Sie gehört nicht ins Git-Repo (`captcha-runtime/` ist bereits
ausgeschlossen). Erzwungener Neustart der Anmeldung:

```bash
# Session-Datei löschen (der Container schreibt sie mit root-Rechten)
docker compose run --rm --entrypoint sh sim24 -c 'rm -f /app/captcha-runtime/cookies.json'
docker compose restart
```

Der Pfad lässt sich per `--cookie-file PFAD` bzw. `SIM24_COOKIE_FILE`
umbiegen; `--no-persist-session` schaltet die Persistenz ganz ab.

## Zugangsdaten: drei Quellen, eine Wahrheit

sim24.py liest die Zugangsdaten in dieser Reihenfolge:

1. `--user`/`--password` bzw. `SIM24_USER`/`SIM24_PASS` (CLI schlägt Env)
2. `--config <pfad>` (falls gesetzt)
3. `./config.json`, `./credentials.txt`
4. `~/.config/sim24/config.json`, `~/.config/sim24/credentials.txt`

Wichtig: `.env` ist **keine** eigenständige Quelle im Container, sondern
speist nur die `${...}`-Platzhalter in `docker-compose.yml`. Damit die
Werte aus `.env` wirklich im Container landen, stehen dort ausdrücklich
Einträge wie `SIM24_USER: "${SIM24_USER:-}"`.

Wenn mehrere Quellen existieren und sich widersprechen (z.B. ein altes
Passwort in `config.json`, ein neues in `credentials.txt`), probiert
sim24.py **alle** vollständigen Paare nacheinander durch – das erste
funktionierende gewinnt. Ein veraltetes Passwort in einer Datei macht
damit die anderen Quellen nicht mehr unerreichbar.

### 2FA (Authentifizierungs-App)

Hat sim24 den zweiten Faktor aktiv, fragt der Login zusätzlich einen
zeitbasierten Code ab. Im Container rechnet sim24.py ihn selbst –
es gibt dort ja kein TTY zum Handeingeben. Das Secret kommt aus der
`.env` neben `docker-compose.yml`:

```bash
# in .env eintragen (Base32-String aus dem sim24-2FA-Setup)
SIM24_TOTP_SECRET=JBSWY3DPEHPK3PXP
```

Das Compose-File reicht es als `SIM24_TOTP_SECRET: "${SIM24_TOTP_SECRET:-}"`
in den Container durch. Alternativ steht das Secret in der `config.json`
(Schlüssel `totp_secret`) – die ist ohnehin als Volume eingebunden und
damit für Host **und** Container wirksam.

Prüfen, ob das Secret stimmt:

```bash
docker compose run --rm sim24 python3 /app/sim24.py totp
# -> 2FA-Code: 123456   (noch 18s gueltig)
```

Der Code muss mit dem in der Auth-App übereinstimmen. Das Secret wird
nie ausgegeben oder geloggt.

**Im Log erkennst du den 2FA-Schritt an:**

```
2FA-Secret aus config.json
2FA-Schritt erkannt (Feld 'totpCode') – sende TOTP-Code ...
Login OK.
```

sim24 fragt den Code nach dem Passwort in einem zweiten Formular ab
(„Code aus der Authentifizierungs-App"). sim24.py trägt den errechneten
Code ein und schickt ihn ab; bei Ablehnung wird automatisch ein neuer
Code versucht.

## Volumes & Persistenz

| Host-Pfad             | Container-Pfad              | Modus | Zweck                                          |
|-----------------------|----------------------------|-------|------------------------------------------------|
| `./config.json`       | `/app/config.json`         | ro    | sim24-Zugangsdaten (JSON)                      |
| `./credentials.txt`   | `/app/credentials.txt`     | ro    | sim24-Zugangsdaten (Legacy-Format)             |
| `./models/`           | `/app/models/`             | rw    | Trainiertes Captcha-OCR-Modell – ueberschreibt ggf. das im Image gebackene Modell |
| `./captcha-runtime/`  | `/app/captcha-runtime/`    | rw    | Antwortdatei + Bild, falls OCR inaktiv         |

> **Warum `cap_add: DAC_OVERRIDE`?** Der Container läuft als root mit
> `cap_drop: ALL`. Zugangsdaten-Dateien stehen typischerweise auf
> `chmod 600` (Eigentümer = Host-Benutzer). **Ohne `CAP_DAC_OVERRIDE`
> darf root die Datei des uid 1000 nicht lesen** – SELinux ist dann
> korrekt eingestellt, aber der Zugriff scheitert trotzdem an den
> Unix-Dateirechten. Symptom: `Kein Benutzername angegeben` bzw.
> `Kein 2FA-Secret gefunden`, obwohl die Datei existiert.
>
> Gegenprobe:
> ```bash
> docker run --rm                -v "$PWD/config.json:/c:ro,z" alpine:3 cat /c   # liest
> docker run --rm --cap-drop ALL -v "$PWD/config.json:/c:ro,z" alpine:3 cat /c   # Permission denied
> ```
>
> Alternative: den Container als Host-Benutzer laufen lassen
> (`user: "1000:1000"`) – dann braucht es das Cap nicht, aber
> `./captcha-runtime` muss dem Host-Benutzer gehören.

`/app/models/` wird beim `docker compose build` zusaetzlich mit dem
Modell aus dem Build-Kontext befuellt (sofern `models/captcha_net.pt`
im Repo liegt). Der `./models`-Volume-Mount ueberlagert das
Image-Modell zur Laufzeit, falls der User eigene Modelle testen will –
ohne Rebuild.

Der Container selbst hat `read_only: true` – die oben genannten rw-Mounts
sind die einzigen beschreibbaren Pfade (zusätzlich zwei `tmpfs` für
`/tmp` und `/app/.captcha`).

> **SELinux (Fedora/RHEL):** alle vier Mounts tragen in `docker-compose.yml`
> die Option `:z`. Ohne sie tragen die Host-Dateien ihr SELinux-Label
> (z.B. `user_home_t`), während der Container-Prozess in `container_t`
> läuft – SELinux verweigert dann den Zugriff und sim24.py meldet
> `Kein Benutzername angegeben` bzw. `Permission denied`. `:z` relabelt
> die Dateien beim Container-Start auf `container_file_t`.
> Wird `config.json` auf dem Host *ersetzt* (neue inode, z.B. via `sed -i`
> oder neues Editor-Speichern), ist das Label wieder weg – dann hilft:
> `docker compose up -d --force-recreate`.

> Hinweis: Wenn du sowohl `config.json` *als auch* `credentials.txt`
> anlegst, gewinnt `config.json` (Reihenfolge steht in
> `sim24.py:load_credentials`). Enthalten die beiden **verschiedene**
> Passwörter, probiert sim24.py aber beide durch, bis eines funktioniert.

## Häufige Befehle

```bash
# Status / Buchen (einmalig, ohne Monitor)
docker compose run --rm sim24 status
docker compose run --rm sim24 book -n 3
docker compose run --rm sim24 login

# Captcha-Modell (re-)trainieren
docker compose run --rm sim24 python3 captcha_solver_cli.py train
docker compose run --rm sim24 python3 captcha_solver_cli.py train \
                    --data examples examples1   # 75 Bilder

# Modellgenauigkeit messen (nach Training, ohne Netz)
docker compose run --rm sim24 python3 captcha_solver_cli.py eval
docker compose run --rm sim24 python3 captcha_solver_cli.py eval \
                    --data examples examples1

# Logs
docker compose logs -f --tail=200

# Stoppen / Neustarten
docker compose down
docker compose restart
```

## Captcha ohne OCR-Vertrauen lösen

Wenn die OCR nicht zuverlässig genug ist (Confidence zu niedrig), kann man
das Captcha **manuell** eingeben, ohne in den Container zu shellen:

```bash
# 1) Code in die Antwortdatei schreiben (Pfad entspricht dem
#    captcha-runtime-Volume auf dem Host).
echo "a7b2c" > captcha-runtime/sim24_captcha.txt

# 2) Bzw. als Env im Compose-File setzen:
#    SIM24_CAPTCHA=a7b2c
```

Der Monitor pollt diese Datei bis zu 300 s und schickt den Code mit dem
nächsten Buchungs-/Login-Versuch.

## Anpassung der Monitor-Parameter

`sim24.py` akzeptiert diverse Flags (`--interval`, `--speed-threshold`,
`--cooldown`, …). Im Compose-File ist der Aufruf hart im `CMD` des
Dockerfile verdrahtet; wer den ändern will, hat zwei Optionen:

1. **Per `command:` in docker-compose.yml** überschreiben (überschreibt
   das `CMD` aus dem Image):

   ```yaml
   services:
     sim24:
       # ...
       command: >
         python3 /app/sim24.py monitor
           --interval 30
           --speed-threshold 2.0
           --cooldown 300
   ```

2. **Eigene Varianten als zweiter Service** (z. B. ein "aggressiver"
   Monitor für Notfälle):

   ```yaml
   services:
     sim24:
       # ... Standard-Setup
     sim24-aggressive:
       <<: *sim24
       command: python3 /app/sim24.py monitor --interval 10 --speed-threshold 5
   ```

### Button-Polling-Modus (ohne Speedtest)

Wer den Drosselungs-Speedtest gegen `https://speed.cloudflare.com/__down`
nicht machen will (z. B. weil die Leitung gerade den CDN-Endpoint nicht
erreicht, oder weil man das messbedingte Volumen sparen möchte), kann auf
`--mode button-poll` umstellen. Der Monitor pollt dann nur die
`/mytariff/invoice/showGprsDataUsage`-Seite und bucht sofort, sobald der
„Buchen"-Button aktiv ist. Wenn der Button inaktiv ist, wartet der Monitor
sein `--poll-interval` ab und prüft erneut (kein endloses Warten).

```yaml
services:
  sim24:
    # ... Standard-Setup
    command:
      - python3
      - /app/sim24.py
      - monitor
      - --mode
      - button-poll
      - --poll-interval
      - "60"          # alle 60 s pruefen (Standard)
      - --cooldown
      - "180"         # nach jedem Buchungslauf
      - --config
      - /app/config.json
```

Das Intervall kann auch ueber `SIM24_POLL_INTERVAL` (Compose-Env) gesetzt
werden – z. B. `SIM24_POLL_INTERVAL=30` in der `.env` neben
`docker-compose.yml`. Voraussetzung: sim24 muss den Buchen-Button bei
Drosselung oder freiem Volumen-Kontingent zuverlaessig aktivieren. Wer
darauf nicht vertraut, bleibt beim klassischen `--mode speedtest` (Default).

## Migration von systemd

Wer vorher `systemd/install-user-service.sh` benutzt hat:

1. Service stoppen und deaktivieren:
   ```bash
   systemctl --user disable --now sim24-autobook.service
   ```
2. `/opt/sim24bot/`-Inhalt ist nicht mehr nötig (das Dockerfile baut das
   Image selbständig). Die Datei `models/captcha_net.pt` aus
   `/opt/sim24bot/models/` jetzt ins Repo nach `./models/` kopieren –
   dann wird sie beim `docker compose build` automatisch ins Image
   uebernommen. Wer das Modell lieber zur Laufzeit einspielen will,
   ueberspringt den Kopier-Schritt und nutzt Variante (b)/(c) aus dem
   Schnellstart oben.
3. Diese Repo-Pfade mit dem alten Setup abgleichen (Volumes in
   `docker-compose.yml` zeigen auf `./config.json`, `./models/`,
   `./captcha-runtime/` – nicht mehr auf `~/.config/sim24/`).
4. `docker compose up -d` und `docker compose logs -f`.

Die Env-Variablen aus `~/.config/sim24/autobook.env` (falls vorhanden)
einfach in die neue `.env` übertragen.

## Troubleshooting

### `FEHLER: Kein Benutzername angegeben.`

Der Container startet nicht, weil sim24.py keine Zugangsdaten findet und
nicht interaktiv nachfragen kann (im Container ist stdin zu → EOFError).
Seit 2026-12-13 meldet sim24.py in dem Fall zusätzlich eine `WARNUNG`,
welche Datei nicht lesbar war und warum.

Zwei mögliche Ursachen:

**a) SELinux** – die Bind-Mounts tragen das Label der Host-Datei
(`user_home_t`), während der Container-Prozess in `container_t` läuft.

```bash
docker compose run --rm --entrypoint sh sim24 -c 'cat /app/config.json'
# -> "Permission denied"  = SELinux
```

Gegenprobe ohne SELinux-Confinement:

```bash
docker run --rm --security-opt label=disable \
  -v "$PWD/config.json:/app/config.json:ro" alpine:3 cat /app/config.json
```

Abhilfe: alle vier Mounts tragen die Option `:z`
(`./config.json:/app/config.json:ro,z` usw.), danach den Container neu
erstellen, damit die Labels neu gesetzt werden:

```bash
docker compose up -d --force-recreate
```

Nach jedem *Ersetzen* von `config.json`/`credentials.txt` auf dem Host
(neue inode → neues Label) ist das erneut nötig.

**b) Unix-Dateirechte (DAC)** – die Datei ist `chmod 600` und gehört dem
Host-Benutzer. Der Container läuft als root mit `cap_drop: ALL` und darf
ohne `CAP_DAC_OVERRIDE` die Datei nicht lesen. Prüfen:

```bash
docker run --rm --cap-drop ALL \
  -v "$PWD/config.json:/c:ro,z" alpine:3 cat /c   # Permission denied = DAC
```

Abhilfe: `cap_add: DAC_OVERRIDE` in `docker-compose.yml` (ist dort
bereits gesetzt) oder den Container als Host-Benutzer laufen lassen.


### `FEHLER: Login fehlgeschlagen – Benutzername/Passwort pruefen`

Die Zugangsdaten wurden gefunden, sim24 lehnt sie aber ab. Häufigste
Ursache: ein veraltetes Passwort in einer der Quellen. sim24.py probiert
alle vollständigen Paare nacheinander durch; wenn keines klappt, hilft
der Abgleich der Quellen (Ausgabe ohne Klartext-Passwörter):

```bash
python3 -c "
import json, re
h = lambda s: hash(s) % 10**8
print('config.json    :', h(json.load(open('config.json'))['password']))
print('credentials.txt:', h(open('credentials.txt').read().strip().split(':', 1)[1]))
print('.env           :', h(re.search(r'(?m)^SIM24_PASS=(.*)$', open('.env').read()).group(1)))
"
```

Stimmen die Zahlen nicht überein, ist eine Quelle veraltet – das
funktionierende Passwort in alle Quellen kopieren.

### `Login fehlgeschlagen` obwohl 2FA-Secret gesetzt ist

Prüf zuerst die Uhrzeit – der TOTP-Code hängt an der Systemzeit:

```bash
docker compose run --rm sim24 date
```

Weicht die Uhr ab, stimmt der errechnete Code nicht. Danach das Secret
selbst prüfen:

```bash
docker compose run --rm sim24 python3 /app/sim24.py totp
# -> 2FA-Code: 123456   (noch 18s gueltig)
```

Der Code muss mit dem in der Auth-App übereinstimmen (innerhalb von 1–2
Sekunden kann es schon der nächste sein).

### Der Monitor bucht nicht

Der Button-Polling-Modus setzt voraus, dass sim24 den „Buchen"-Button
bei Drosselung bzw. freiem Kontingent aktiviert. Im Log steht
`'Buchen' = nein (Button derzeit deaktiviert – noch Datenvolumen
vorhanden)` – dann ist schlicht noch Volumen da. Wer unsicher ist, ob
sim24 den Button zuverlässig aktiviert, wechselt auf `--mode speedtest`
(siehe `command:`-Block in `docker-compose.yml`).
