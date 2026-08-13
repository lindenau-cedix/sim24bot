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
#       auf GPU Sekunden. Die Trainingsbilder liegen schon im Repo
#       (examples/ + examples1/, 75 echte sim24-Captchas, MIT vom
#       Upstream):
docker compose run --rm sim24 python3 captcha_solver_cli.py train \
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
im Vordergrund `python3 sim24.py monitor` ausführt – also dauerhaft alle
`--interval` Sekunden (Standard 20 s) einen Speedtest macht und bei
Drosselung automatisch nachbucht. Logs landen via `docker compose logs -f`
auf der Konsole; ohne `-f` kann man sie z. B. mit `journalctl -u docker`
oder einem Log-Collector (Promtail/Loki etc.) abholen.

## Volumes & Persistenz

| Host-Pfad             | Container-Pfad              | Modus | Zweck                                          |
|-----------------------|----------------------------|-------|------------------------------------------------|
| `./config.json`       | `/app/config.json`         | ro    | sim24-Zugangsdaten (JSON)                      |
| `./credentials.txt`   | `/app/credentials.txt`     | ro    | sim24-Zugangsdaten (Legacy-Format)             |
| `./models/`           | `/app/models/`             | rw    | Trainiertes Captcha-OCR-Modell – ueberschreibt ggf. das im Image gebackene Modell |
| `./captcha-runtime/`  | `/app/captcha-runtime/`    | rw    | Antwortdatei + Bild, falls OCR inaktiv         |

`/app/models/` wird beim `docker compose build` zusaetzlich mit dem
Modell aus dem Build-Kontext befuellt (sofern `models/captcha_net.pt`
im Repo liegt). Der `./models`-Volume-Mount ueberlagert das
Image-Modell zur Laufzeit, falls der User eigene Modelle testen will –
ohne Rebuild.

Der Container selbst hat `read_only: true` – die oben genannten rw-Mounts
sind die einzigen beschreibbaren Pfade (zusätzlich zwei `tmpfs` für
`/tmp` und `/app/.captcha`).

> Hinweis: Wenn du sowohl `config.json` *als auch* `credentials.txt`
> anlegst, gewinnt `config.json` (Reihenfolge steht in
> `sim24.py:load_credentials`). Bei beiden gleichzeitig lieber nur
> *eines* befüllen.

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
