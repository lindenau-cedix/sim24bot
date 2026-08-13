# CLAUDE.md / AGENTS.md

> `CLAUDE.md` ist im Repo ein Symlink auf diese Datei (`AGENTS.md`). Bearbeite
> immer `AGENTS.md`; der Inhalt gilt über beide Namen.

This file provides guidance to Claude Code (claude.ai/code) when working with
code in this repository.

## Was das ist

Ein einzelnes CLI-Tool (`sim24.py`), das bei sim24-Unlimited-Tarifen das kostenlose
Nachbuchen von 2-GB-Datenpaketen per HTTP nachbildet — ohne Browser. Der Kern
braucht **keine externen Python-Abhängigkeiten**, nur die Standardbibliothek.
Einzige Ausnahme ist das **optionale** automatische Captcha-Lesen per
**PyTorch-CRNN** (Modell aus `lindenau-cedix/sim24_captcha` — der eigene Fork,
md5-identisch zum Upstream `faultierGPT/sim24_captcha`): ist `torch` + `numpy`
+ `pillow` vorhanden und ein trainiertes Modell da, löst das Tool Captchas
lokal selbst (kein Cloud-Dienst); fehlt etwas, fällt es nahtlos auf die manuelle
Eingabe zurück.

Dazugekommen ist ein Dauerlauf-Modus `monitor`, der alle 20 Sekunden die echte
Download-Geschwindigkeit misst und bei erkannter Drosselung automatisch
nachbucht. Standardmäßig wartet der Monitor nach einer Drosselungsmessung ohne
Zeitlimit auf den aktiven „Buchen"-Button und bucht dann so lange 2-GB-Pakete,
bis sim24 kein Nachbuchen mehr anbietet (`--count 0`, abgesichert durch
`BOOKING_HARD_CAP`). Netzwerkfehler während Login/Warten/Buchung führen im
Monitor nicht in `COOLDOWN`, sondern direkt zurück in den BOOKING-Versuch, bis
der Flow wieder durchkommt.

**Deployment:** Der empfohlene Weg ist `docker compose` (Linux-Server, NAS,
Raspberry Pi). Das Repo enthält außerdem ein **DEPRECATED** `systemd/`
Installer-Skript als Fallback für Docker-lose Hosts.

## Letzter Durchlauf (2026-08-13)

- Aufgabe: zusätzlicher Monitor-Modus, der ohne Speedtest jede Minute den
  `Buchen`-Button prüft und sofort bucht, sobald er aktiv ist.
- Umsetzung:
  - Neue CLI-Flags `--mode {speedtest,button-poll}` (Default weiterhin
    `speedtest`) und `--poll-interval` (Default 60 s, auch via
    `SIM24_POLL_INTERVAL`) in `build_parser()`.
  - Neue Funktion `do_poll_monitor(args)` neben `do_monitor()` – pollt
    alle `--poll-interval` s die GPRS-Seite, übergibt bei aktivem Button
    an `run_booking_loop(..., raise_on_network_error=True)` und wartet
    anschließend `--cooldown` s. Kein `wait_for_booking()`, kein
    Speedtest, kein CDN-Endpoint.
  - `main(...)` dispatcht bei `args.mode == "button-poll"` an die neue
    Funktion.
  - Doku in `AGENTS.md`, `.env.example` und `docker/README.md` ergänzt.
- Verhalten: bestehende `monitor`-Aufrufe ohne `--mode` arbeiten weiter
  im klassischen Speedtest-Modus (Backwards-Compat). **Standard-Container
  seit diesem Lauf:** `docker-compose.yml` hat einen `command:`-Block
  bekommen, der den `CMD` aus dem `Dockerfile` mit
  `--mode button-poll --poll-interval 60 --cooldown 180` überschreibt.
  Der alte Speedtest-Aufruf ist als auskommentierter `ALT`-Block direkt
  darunter dokumentiert (Weglassen von `command:` fällt auf den
  `Dockerfile`-CMD = klassischer Speedtest-Monitor zurück).
- Verifikation: Syntaxcheck per `python3 -m py_compile sim24.py`,
  Argparser-Smoke-Test, YAML-Parse von `docker-compose.yml`. Kein
  Live-Test gegen sim24 (echte Buchungen sind irreversibel).

## Projektstruktur

- `sim24.py`
  - kompletter Login-/Status-/Buchungs-Flow in reiner Standardbibliothek
  - HTML-Parsing via `html.parser`
  - Commands: `status`, `book`, `login`, `monitor`
  - Captcha-Lösung delegiert an das eingebettete `captcha_solver`-Modul
- `captcha_solver/`
  - das Solver-Modul aus `lindenau-cedix/sim24_captcha` (vendored, unverändert;
    Stand identisch zu `faultierGPT/sim24_captcha`):
    `preprocess.py`, `model.py`, `infer.py`, `augment.py`, `dataset.py`,
    `synth.py`, `train.py`, `config.py`
  - `Solver(model_path).solve(image_path)` → `(text, confidence)`
- `captcha_solver_cli.py`
  - CLI-Wrapper des Solver-Repos: `train`, `solve`, `eval`, `add`
  - erzeugt und aktualisiert `models/captcha_net.pt`
- `examples/` (45 echte sim24-Captcha-Bilder) und `examples1/` (30 weitere)
  - aus dem Upstream-Repo `lindenau-cedix/sim24_captcha` (=
    `faultierGPT/sim24_captcha`) 1:1 übernommen
  - Filename-Stem = 5-stellige alphanumerische Lösung in lower-case
  - werden per `captcha_solver_cli.py train` mit `--data examples examples1`
    (75 Bilder) zum Modelltraining genutzt; ohne Argumente nimmt der CLI
    standardmäßig nur `examples/` (45 Bilder) – beides ist unterstützt
  - siehe `examples/README.md` für Herkunft, Format und Hinzufügen eigener
    Captchas
- `models/`
  - trainiertes Modell `captcha_net.pt` (git-ignored, lokal erzeugt
    ODER ins Image gebaut; siehe "Modell-Integration" weiter unten)
  - pretrained cache `pretrained.pt` (git-ignored, nur für `train`)
- `Dockerfile`
  - `python:3.11-slim` + `apt-get install curl ca-certificates tcl tk libgomp1`
    + `pip install -r requirements.txt` (torch CPU, numpy, pillow)
  - kopiert `sim24.py`, `captcha_solver/`, `captcha_solver_cli.py`,
    `examples/`, `examples1/`, `config.example.json`, `requirements.txt`
  - `COPY models/ /app/models/` uebernimmt ein im Build-Kontext
    vorhandenes `models/captcha_net.pt` ins Image; fehlt die Datei,
    laeuft der Build trotzdem durch und meldet einen klaren Hinweis
    (OCR dann inaktiv, bis Modell per Volume gemountet oder im
    Container trainiert wird). `pretrained.pt` wird bewusst nicht
    ins Image gebaut (nur Train-Cache, nicht fuer Inferenz noetig).
  - `CMD ["python3", "/app/sim24.py", "monitor", "--config", "/app/config.json"]`
  - `/app` ersetzt das alte `/opt/sim24bot/`-Layout des systemd-Installers
    – die Captcha-/Config-/Modell-Suchpfade in `sim24.py` decken beide
    Pfade ab, ohne dass Code geändert werden muss
- `docker-compose.yml`
  - ein Service `sim24`, `restart: unless-stopped`, `read_only: true`,
    `tmpfs` für `/tmp` und `/app/.captcha`, `cap_drop: ALL` + `no-new-privileges`
  - bind-mounts: `./config.json → /app/config.json:ro`,
    `./credentials.txt → /app/credentials.txt:ro`, `./models → /app/models`,
    `./captcha-runtime → /app/captcha-runtime` (für `sim24_captcha.txt` +
    Captcha-Bild bei inaktiver OCR)
  - **Standard-`command` seit 2026-08-13:** `--mode button-poll
    --poll-interval 60 --cooldown 180` – überschreibt den `CMD` aus dem
    `Dockerfile`. Wer lieber den klassischen Speedtest-Monitor will,
    ersetzt den `command:`-Block durch den auskommentierten
    `ALT`-Block darunter (bzw. lässt ihn weg und übernimmt das `CMD`
    aus dem Dockerfile, das exakt dem Speedtest-Monitor entspricht).
  - Compose-Env-Datei (`.env`) wird automatisch geladen – nutzbar für
    `SIM24_USER`/`SIM24_PASS`, `SIM24_POLL_INTERVAL` und alle
    Captcha-Env-Variablen
- `.env.example` – Vorlage für `SIM24_USER`, `SIM24_PASS`,
  `SIM24_CAPTCHA_OCR`/`SIM24_CAPTCHA_MIN_CONF`/`SIM24_CAPTCHA_MODEL` etc.
- `docker/README.md` – komplette Deployment-Anleitung (Schnellstart, Volumes,
  häufige Befehle, Anpassung der Monitor-Parameter, Migration von systemd)
- `systemd/install-user-service.sh` (**DEPRECATED**, funktional aber
  ungepflegt) – kopiert `sim24.py` + `captcha_solver/` + (falls vorhanden)
  `models/captcha_net.pt` nach `/opt/sim24bot/` und richtet den
  systemd-`--user`-Service darauf ein
- `systemd/sim24-autobook.env.example` — optionale Env-Datei für Service-Overrides
- `config.example.json` — Minimalbeispiel für Zugangsdaten
- `requirements.txt` — torch + numpy + pillow (für die optionale Captcha-OCR;
  von `sim24.py` selbst *nicht* importiert, nur von `captcha_solver/`)
- `.captcha/` — Laufzeit-Archiv: jedes vom Script berührte Captcha-Bild +
  `.conf` mit `{"guess", "correct"}` (git-ignored, personenbezogen)

## Wichtige Befehle

```bash
# Direktnutzung (Standardbibliothek reicht für status/book/login/monitor,
# torch wird nur für die Captcha-OCR gebraucht)
python3 sim24.py status
python3 sim24.py book
python3 sim24.py book -n 3 --delay 0
python3 sim24.py monitor --interval 20 --speed-threshold 1.0
python3 sim24.py monitor --mode button-poll --poll-interval 60
python3 sim24.py login
python3 -m py_compile sim24.py
bash -n systemd/install-user-service.sh

# Docker-Deployment (empfohlen)
docker compose build
docker compose up -d
docker compose logs -f
docker compose down
docker compose run --rm sim24 status          # einmaliger Aufruf
docker compose run --rm sim24 book -n 3

# Captcha-OCR (optional): einmalig einrichten
python3 -m pip install -r requirements.txt   # torch + numpy + pillow
python3 captcha_solver_cli.py train           # erzeugt models/captcha_net.pt
python3 captcha_solver_cli.py train --data examples examples1  # 75 Bilder
python3 captcha_solver_cli.py eval --data examples examples1
python3 sim24.py book --no-captcha-ocr        # OCR fuer einen Lauf abschalten
python3 sim24.py book --captcha-min-conf 0.5  # strengerer Confidence-Threshold

# Im Container trainieren (bind-mount von ./models/ schreibt zurück auf den Host)
docker compose run --rm sim24 python3 captcha_solver_cli.py train
```

## Architektur / relevante Bausteine

### HTTP-/Buchungs-Flow

1. `GET /` holt CSRF-Token + Session.
2. `POST /public/login_check` meldet an. **Erfolgssignal ist mehrdeutig
   geworden**, weil sim24 die Cookie-Namen rotiert: aktuell gesetzt werden
   `sw_LGN=1`, `Bestandskunde=true`, `DPX`, `_SID` — `sw_TKN`, das im Original-
   Code geprüft wurde, fehlt. `is_logged_in()` akzeptiert deshalb entweder
   `sw_LGN == "1"` ODER `Bestandskunde + _SID` ODER die bestehende
   Text-Heuristik (`"abmelden"/"logout"` im Body). Login wird so robust gegen
   die nächsten Cookie-Renamings, solange mindestens eines der Signale
   erhalten bleibt. Bei einem 302-Login-Response folgt die Schleife
   zusätzlich dem Redirect, bevor sie `is_logged_in` auswertet (Auth-Cookies
   werden teils erst nach dem Hop gesetzt).
3. `GET /mytariff/invoice/showGprsDataUsage` lädt die GPRS-/Nachbuch-Seite.
4. `resolve_click(...)` erkennt die sim24-JS-Aktionen für `Buchen` und
   `Aktivieren`.
5. `ajax_post(...)` repliziert die Seite-JS inklusive `currentSitePathname`.
6. `book_once(...)` macht genau einen kompletten Nachbuch-Durchlauf.
   **Returncodes:** `0` = Erfolg, `2` = kein „Buchen" (nicht möglich),
   `3` = kein „Aktivieren"-Dialog, `4` = Aktivieren fehlgeschlagen mit
   Captcha-Reject (Antwort enthält ein frisches Captcha-Bild → OCR-Retry),
   `5` = Aktivieren ohne eindeutiges Ergebnis, **ohne** Captcha-Hinweis
   (z. B. ungewöhnlicher HTTP-Status). Die Unterscheidung `4` vs `5` ist
   wichtig: nur `4` triggert den OCR-Retry-Loop; `5` beendet ihn sauber,
   damit ein nicht-klassifizierbarer Server-Text nicht endlos neue
   Captchas verschluckt.
7. `run_booking_loop(...)` wiederholt `book_once(...)` bis `--count` erreicht
   ist oder sim24 das weitere Nachbuchen stoppt. `--count <= 0` heißt innerhalb
   dieser Schleife „bis Schluss" (harte Obergrenze `BOOKING_HARD_CAP`).

### Status-/Drosselungserkennung

- **Monitor-Trigger = echter Speedtest.** `measure_speed_mbps(...)` nutzt
  `curl` (gleiche Flags/Messstrecke wie `wlan-failback.sh`) statt Python urllib:
  liefert direkt `%{size_download}` und `%{time_total}`, kein Chunk-Summieren.
  Cache-Bust per Timestamp verhindert CDN-Proxy-Verfälschung. Default: 2 MB
  Testlänge, 20 s curl-`--max-time`, Cloudflare `/__down`. Liegt die Rate unter
  `--speed-threshold`, gilt die Leitung als gedrosselt.
- **Nicht auswertbare Messung wird wie Drosselung behandelt.** `mbps is None`
  (0 Byte, DNS-/Connect-Fehler, hängender curl, curl fehlt) wechselt direkt in
  den BOOKING-State statt nur `--failure-delay` zu warten — auf einer
  gedrosselten sim24-Leitung kann der CDN-Endpoint unerreichbar werden, und
  genau dann ist Nachbuchen der richtige Move. Worst case: ein Fehlalarm löst
  genau eine BOOKING-Runde aus; `book_once` kommt mit `rc=2` (Button inaktiv)
  zurück, danach regulärer COOLDOWN. Netzwerkfehler während Login,
  `wait_for_booking` oder Buchung bleiben dagegen ohne COOLDOWN im BOOKING-Retry.
  Nicht-netzwerkbedingte Login-/Buchungsabbrüche (`SystemExit`, unerwartete
  Exceptions, rc 3/4 nach ausgeschöpften Captcha-Versuchen) gehen weiter in
  COOLDOWN.
- **Speedtest-Robustheit** (zwei bewusste Abweichungen vom Bash-Original):
  - **Teil-Download bei Timeout wird ausgewertet.** curl bricht per `--max-time`
    mit Exit 28 ab, schreibt aber `size_download`/`time_total` weiterhin nach
    stdout. Diese Teilmessung (z.B. 163840 B / 20 s = 0,065 Mbit/s) IST der
    Drosselungsbeweis. `measure_speed_mbps` nutzt darum `subprocess.run` (kein
    `check_output`) und parst stdout unabhängig vom Exit-Code.
  - **Harter Python-Timeout als Backstop** (`max_seconds + 10 s`,
    `SPEEDTEST_HARD_TIMEOUT_MARGIN`). Falls curl trotz `--max-time` hängt
    (kaputte/flaky Mobilfunk-Leitung, TLS-Handshake), wird der Subprozess
    sicher gekillt; der Monitor-Loop friert nicht mehr ein.
  - stderr wird separat per PIPE gehalten (nicht `2>&1`), damit curls
    Fehlermeldung die Zahlen-Auswertung nicht verschmutzt.
- `booking_state(page)` liefert `active`, `disabled` oder `unknown` und dient
  als Absicherung beim Buchen sowie als Anzeige für `status`.
- `book_once(...)` gibt Code 2 zurück, wenn `Buchen` nicht aktiv ist – ein
  Speedtest-Fehlalarm löst dadurch nie eine echte Buchung aus.

### Monitor-Modus (State Machine)

`do_monitor(...)` ist eine State Machine mit drei Zuständen:

- **MEASING**: Speedtest alle `--interval` Sekunden. Gedrosselt **oder nicht
  auswertbar** → BOOKING.
- **BOOKING**: Einloggen → `wait_for_booking` auf aktiven Button →
  `run_booking_loop` (mit `count=0` = bis sim24 stoppt). Nach jeder Buchung
  wird geprüft: Button noch aktiv → sofort weiterbuchen. Button inaktiv →
  COOLDOWN. Netzwerkfehler in diesem State führen sofort zu einem neuen
  BOOKING-Versuch, ohne `--cooldown` oder `--failure-delay`.
- **COOLDOWN**: `--cooldown` Sekunden warten, dann zurück zu MEASING. Der
  Speedtest stellt dann fest, ob die Drosselung noch anliegt – wenn ja,
  sofort wieder buchen. COOLDOWN ist damit nur noch für erfolgreiche Buchungen,
  inaktive Buttons oder nicht-netzwerkbedingte Fehler relevant.

`--count` wird auf 0 normalisiert (unbegrenzt buchen), positive Werte
begrenzen die Buchungen pro BOOKING-Trigger.

**Alternativer Modus `--mode button-poll`** (Standard `--mode speedtest`):
`do_poll_monitor(args)` ersetzt den Speedtest durch einen reinen
Button-Poll. Pro Tick: `do_login` → `fetch_gprs` → `booking_state(...)`.
Bei `active` ruft er `run_booking_loop(..., raise_on_network_error=True)`
auf (gleiche Schleife wie im Speedtest-Monitor, also identisches OCR-,
Captcha-Retry- und `--count`-Verhalten), danach `--cooldown` s warten.
Bei nicht-aktivem Button **kein** `wait_for_booking` – einfach
`time.sleep(poll_interval)` und nächste Prüfung. Spart den curl-Aufruf
gegen `speed.cloudflare.com` (~0,2–1,5 MB Highspeed-Volumen pro Messung
entfällt) und funktioniert auch, wenn der CDN-Endpoint unerreichbar ist
(z. B. hinter restriktiven Firewalls). Voraussetzung: sim24 muss den
`Buchen`-Button bei Drosselung oder Bereitschaft zuverlässig aktivieren
– wer darauf nicht vertraut, bleibt beim `--mode speedtest` (Default).
Intervall konfigurierbar über `--poll-interval` (Default 60 s) oder
`SIM24_POLL_INTERVAL`.

### Captcha-Lösung (PyTorch-CRNN, eingebettet)

- **Backend:** `captcha_solver.infer.Solver` (CRNN + CTC, 200×50 px, 5 Zeichen
  case-insensitiv alphanumerisch in Trebuchet MS Bold mit Squiggly-Noise).
  Eingebettet als Library — kein Subprocess-Overhead pro Captcha.
- **Aufruf aus `show_captcha`:** Schritt 0 (vor tkinter/Env/TTY/Datei) ruft
  `solver.solve(tempfile)` auf, bekommt `(text, confidence)` zurück.
  `solve_captcha_ocr(...)` validiert:
  - 5 Zeichen lang
  - nur `[a-z0-9]` (Großschreibung wird gefoldet)
  - Confidence ≥ `SIM24_CAPTCHA_MIN_CONF` (Default 0.30)

  Sonst → `None` und der Aufrufer fällt auf die manuelle Kette zurück.
- **Lazy-Init:** `Solver` wird erst beim ersten Captcha geladen (`_get_solver`),
  damit `sim24 status` ohne torch funktioniert. Der Import
  `from captcha_solver.infer import Solver` schlägt ohne torch fehl → klare
  Install-Hinweise, einmal pro Lauf.
- **Konfiguration:** `configure_captcha_ocr(args)` setzt Modul-Globals aus
  `--no-captcha-ocr` / `--captcha-model` / `--captcha-min-conf` bzw.
  `SIM24_CAPTCHA_OCR` / `SIM24_CAPTCHA_MODEL` / `SIM24_CAPTCHA_MIN_CONF`.
  `captcha_ocr_active()` / `captcha_ocr_attempts()` (Default 5) steuern die
  Wiederholungen.
- **Wiederholung bei Fehllesung:** `_book_once_with_captcha_retry` (Buchung,
  `rc==4`), `do_login`-Schleife (nur wenn Captcha im Spiel war), und `do_monitor`
  fängt zusätzlich `SystemExit` aus `do_login`-`fail()` ab → COOLDOWN statt
  Monitor-Ende. Reine Netzwerkfehler in diesem Bereich gehen im Monitor sofort
  zurück in BOOKING.

### Captcha-Setup & Modell-Pfade

Suchreihenfolge für `models/captcha_net.pt` (in `_resolve_model_path`):

1. `SIM24_CAPTCHA_MODEL` / `--captcha-model PFAD` (immer explizit)
2. `models/captcha_net.pt` neben `sim24.py` (dev-repo)
3. `/opt/sim24bot/models/captcha_net.pt` (systemd-Installer-Ziel, **legacy**)
4. `~/.config/sim24/models/captcha_net.pt`

Im **Docker-Setup** ist das `models/`-Verzeichnis per bind-mount nach
`/app/models/` eingebunden; das trainierte Modell liegt also typischerweise
unter `/app/models/captcha_net.pt`. Dieser Pfad wird – wie im dev-Repo –
direkt neben `sim24.py` gefunden (Schritt 2 der Suchreihenfolge).

**Build-Time-Integration:** Das Dockerfile macht jetzt `COPY models/ /app/models/`.
Liegt im Build-Kontext (also im Repo) eine `models/captcha_net.pt` vor,
wird sie automatisch ins Image gebaut. Frische Klone ohne die Datei
bauen trotzdem erfolgreich (Docker legt ein leeres Zielverzeichnis an);
der Build-Log meldet dann einen klaren Hinweis und die OCR ist im
Container so lange inaktiv, bis das Modell per Volume oder via
`docker compose run --rm sim24 python3 captcha_solver_cli.py train`
nachgereicht wird. Der `./models`-Volume-Mount ueberlagert das
Image-Modell zur Laufzeit, sodass der User ohne Rebuild eigene Modelle
testen kann.

**Mitgelieferte Trainingsdaten:** `examples/` (45 Bilder) und `examples1/`
(30 Bilder) liegen schon im Repo. Beide zusammen ergeben 75 valide
sim24-Captchas und werden vom Solver-CLI direkt erkannt (Filenames sind
bereits lower-case 5-stellige Labels). Ein `python3 captcha_solver_cli.py
train --data examples examples1` reicht für ein erstes Modell. Weitere
Beispiele verbessern die Trefferquote: Bilder nach `examples/` (oder einen
neuen Ordner) kopieren, Filename = Lösung, `train` erneut laufen lassen.
Eine externe Beschreibung der Architektur und der Daten-Pipeline liegt im
CLAUDE.md des `faultierGPT/sim24_captcha`-Repos.

### Captcha im Service-Betrieb

`show_captcha()` speichert das Captcha-Bild und die Antwortdatei in einem
stabilen Verzeichnis statt im CWD:

- **Docker-Setup:** `/app/captcha-runtime/` (per bind-mount nach
  `./captcha-runtime/` auf dem Host gespiegelt; die Datei
  `sim24_captcha.txt` kann also vom Host aus befüllt werden).
- Bevorzugt `/opt/sim24bot/` (vom alten systemd-Installer dort abgelegt –
  **legacy**)
- Fallback `~/.config/sim24/`
- Letzter Fallback `/tmp/`

**Eingabe-Reihenfolge (automatisches Fallback):**

0. **Automatische PyTorch-CRNN-OCR** – Standard an. `solver.solve(tempfile)` →
   `(text, confidence)`. Ergebnis sofort verwenden, wenn Validität +
   Confidence passen. Fehlt torch/Modell/Confidence: `None` und nächster
   Schritt. Abschaltbar via `--no-captcha-ocr` / `SIM24_CAPTCHA_OCR=0`.
1. **tkinter-Dialog** – poppt automatisch auf, auch wenn das Script per
   systemd-Service oder im Container läuft und ein Display verfügbar ist
   (DISPLAY/WAYLAND_DISPLAY gesetzt, z.B. WSLg, VNC, X11-Forwarding).
   **Im Docker-Container praktisch nie genutzt** – dort gibt es keinen
   Display; Fallback 2/4 greift.
2. **Env `SIM24_CAPTCHA=<code>`** – wenn gesetzt, wird der Dialog übersprungen.
3. **xdg-open/termux-open + TTY-Eingabe** – interaktiver Terminal-Betrieb.
4. **Antwortdatei** – Headless-Fallback (Docker, systemd): Lösung in
   `<captcha-dir>/sim24_captcha.txt` schreiben. Im Docker-Setup ist das
   `./captcha-runtime/sim24_captcha.txt` auf dem Host.

OCR-relevante Schalter/Env: `--captcha-model`/`SIM24_CAPTCHA_MODEL` (Modellpfad),
`--captcha-min-conf`/`SIM24_CAPTCHA_MIN_CONF` (Confidence-Schwelle, Default 0.30),
`SIM24_CAPTCHA_OCR_ATTEMPTS` (Default 5).

**Captcha möglich bei:**

- **Login** (`do_login`): vor dem Login-Formular (sim24 zeigt es bei
  verdächtigen Login-Versuchen) und nach dem ersten Login-Fehler.
- **Aktivieren** (`book_once`): im Bestätigungsdialog vor dem Klick auf
  „Aktivieren".

**Captcha-Archiv unter `~/.captcha/`** (`_archive_captcha`,
`_write_captcha_conf`, `_mark_last_captcha_correct`): Jedes Captcha-Bild, mit
dem das Script in Kontakt kommt, wird zusätzlich unter `~/.captcha/`
gespiegelt – mit einem gleichnamigen `.conf`-Pendant (gleicher Stem, andere
Endung), das den gesendeten Guess und das spätere Ergebnis enthält.
Format: JSON-Objekt mit genau zwei Schlüsseln:

- `guess` (String): der tatsächlich gesendete Captcha-Code
  (OCR/Dialog/Env/TTY/Antwortdatei).
- `correct` (True/False/null): ob der Guess laut Server-Antwort akzeptiert
  wurde. `null`/`None` = noch nicht bekannt oder nicht zuzuordnen
  (z.B. Login ohne Captcha, oder Buchungs-RC 2/3 ohne Aussage).

Beispiel: `sim24_captcha_20260615-224530_123456_Aktivieren_Captcha.jpg`
plus `sim24_captcha_20260615-224530_123456_Aktivieren_Captcha.conf` mit
`{"correct":true,"guess":"a7b2c"}`. Dateinamen sind eindeutig durch
Zeitstempel + Mikrosekunden-Suffix. Schreibfehler im Archiv blockieren nie
die eigentliche Captcha-Lösung; ohne Schreibrechte auf `~/.captcha/` fällt
die Funktion still auf `/tmp/` zurück.

Bewertung: `_book_once_with_captcha_retry` markiert nach jedem
`book_once()` (rc==0 → True, rc==4 → False, sonst keine Aussage);
`do_login` markiert nach jedem `_login_attempt` anhand `is_logged_in()` +
`captcha_seen` (True bei Erfolg, False bei Misserfolg mit Captcha, None bei
Misserfolg ohne Captcha). Das `.conf` wird jeweils aktualisiert; ein
Abbruch mitten im Prozess hinterlässt also höchstens ein
`{"guess":"...", "correct": null}`-Pendent.

`.gitignore` schließt `.captcha/`, `models/*.pt` und `models/pretrained.pt`
aus: personenbezogene Captchas und reproduzierbar trainierte Modelle
gehören nicht ins Repo.

### Deployment-Integration

#### Docker (empfohlen, primärer Pfad)

- `Dockerfile` baut ein `python:3.11-slim`-Image mit `curl` (Speedtest),
  `ca-certificates` (HTTPS), `tcl`/`tk` (tkinter-Fallback, praktisch nie
  genutzt im Container) und `libgomp1` (für torch). Anschließend
  `pip install -r requirements.txt` (torch CPU, numpy, pillow) und COPY
  der App-Files nach `/app/`. Optional: `COPY models/ /app/models/`
  uebernimmt ein im Repo vorhandenes `captcha_net.pt` ins Image –
  fehlt die Datei, laeuft der Build trotzdem durch und meldet einen
  klaren Hinweis (OCR im Container dann inaktiv, bis Modell per
  Volume oder via Training nachgereicht wird). Der `./models`-Volume
  ueberlagert das Image-Modell zur Laufzeit fuer Tests ohne Rebuild.
- `docker-compose.yml` startet **einen** Service `sim24` mit
  `restart: unless-stopped`, `read_only: true` und `tmpfs` für `/tmp`
  und `/app/.captcha` (Captcha-Archiv; flüchtig). Sicherheit:
  `cap_drop: ALL` + `no-new-privileges`. Die persistierten
  bind-mounts sind:
  - `./config.json` → `/app/config.json:ro` (Zugangsdaten)
  - `./credentials.txt` → `/app/credentials.txt:ro` (Alternative)
  - `./models/` → `/app/models/` (trainiertes Captcha-Modell; im
    Container schreibbar, weil der Solver-Cache `pretrained.pt` hier
    ablegt)
  - `./captcha-runtime/` → `/app/captcha-runtime/` (Antwortdatei +
    Captcha-Bild bei inaktiver OCR)
- Standard-CMD ist `python3 /app/sim24.py monitor --config /app/config.json`.
  Für andere Aufrufe (status, book, login, train) wird `docker compose run
  --rm sim24 …` genutzt. Override per `command:` in `docker-compose.yml`
  möglich, ohne das Image neu zu bauen.
- `docker compose config` validiert die Compose-YAML.
- Healthcheck prüft `python3 -c "import sim24"` (greift ohne Netzwerk
  und ohne gültige Credentials) – echte Funktionsprüfung würde sonst bei
  fehlender Config oder kurzzeitigem Netzausfall fälschlich „unhealthy"
  melden. Wer einen strengeren Check will: das `HEALTHCHECK` im Dockerfile
  auf `python3 /app/sim24.py status --config /app/config.json` umstellen
  (erfordert gültige Credentials).
- Env: docker compose lädt eine `.env`-Datei neben `docker-compose.yml`
  automatisch. Werte landen als Env-Vars im Container und überschreiben
  ggf. Werte aus den gemounteten Dateien. Vorlage in `.env.example`.

#### systemd (DEPRECATED, Fallback für Docker-lose Hosts)

- `systemd/install-user-service.sh` installiert `sim24.py` +
  `captcha_solver/` + (falls vorhanden) `models/captcha_net.pt` nach
  `/opt/sim24bot/` und erzeugt eine `Type=simple`-Unit mit
  `ExecStart=<python3> /opt/sim24bot/sim24.py monitor ...`. Default ist
  `--count 0` und kein explizites `--activate-timeout`, also unbegrenztes
  Warten auf den aktiven Button.
- **Der Service startet die Kopien in `/opt/sim24bot/`, nicht die Dateien im
  dev-repo.** Das stellt sicher, dass der Service stabil läuft, unabhängig
  von Änderungen im Git-Arbeitsverzeichnis.
- Standardziel ist `~/.config/systemd/user/sim24-autobook.service`.
- Der Installer macht `daemon-reload`, wenn `systemctl --user` in der aktuellen
  Shell erreichbar ist; sonst wird nur die Unit geschrieben und ein klarer
  Hinweis ausgegeben.
- `EnvironmentFile=-~/.config/sim24/autobook.env` ist optional; Credentials
  können genauso aus `config.json` / `credentials.txt` kommen.
- `TimeoutStopSec=300` in der Unit verhindert, dass systemd den Monitor-Prozess
  beim Stoppen killt, wenn er gerade im `wait_for_booking` hängt.
- **Captcha-Setup-Erkennung:** der Installer prüft, ob `models/captcha_net.pt`
  im dev-repo oder schon in `/opt/sim24bot/` liegt, und trägt den passenden
  `--captcha-model`-Pfad in die Unit ein. Zusätzlich prüft er
  `python3 -c "import torch, numpy, PIL"` und gibt klare Install-Hinweise,
  wenn etwas fehlt.
- **Migration zu Docker:** Service stoppen
  (`systemctl --user disable --now sim24-autobook.service`),
  `/opt/sim24bot/models/captcha_net.pt` nach `./models/` kopieren,
  dann `docker compose up -d`. Siehe `docker/README.md`.

## Fallstricke

- `book` und `monitor` können echte, irreversible Nachbuchungen auslösen.
  Änderungen an der Buchungslogik daher möglichst erst offline gegen Dumps
  prüfen.
- Im Service-Betrieb dürfen Credentials/Captcha-Quellen nicht interaktiv
  benötigt werden. Ohne gespeicherte Zugangsdaten oder Captcha-Quelle ist
  `monitor` nur eingeschränkt brauchbar.
- Alles Relevante (Tokens, `serviceCode`, Formular-IDs, AJAX-Ziele) wird zur
  Laufzeit aus dem HTML geparst. Nichts davon hart codieren.
- Dump-Dateien aus `--dump` enthalten personenbezogene Daten eingeloggter
  Seiten und dürfen nicht versioniert/geteilt werden.
- Der normale Monitor bucht nach einer einzelnen Drosselungsmessung mehrfach,
  bis sim24 kein Nachbuchen mehr anbietet. Das ist irreversibel;
  `BOOKING_HARD_CAP` bleibt die harte Notbremse gegen Endlos-Buchen, falls
  die Erfolgserkennung mal danebenliegt.
- Bei einem Speedtest-Fehlalarm kann der Monitor standardmäßig ohne Zeitlimit
  auf den aktiven Button warten. Wer lieber regelmäßig zum Speedtest-Außenloop
  zurückkehren will, setzt beim Service-Installer oder beim direkten Aufruf
  ein endliches `--activate-timeout`.
- **Nicht auswertbarer Speedtest triggert jetzt eine Buchungs-Runde.** Auf
  einer wirklich defekten Verbindung (kein DNS, curl fehlt, TLS-Handshake
  hängt) kann das zu wiederholten BOOKING-Versuchen führen. Netzwerkfehler
  während Login/Warten/Buchung retryt der Monitor sofort wieder im BOOKING-State;
  ein bewusstes `COOLDOWN` gibt es dort nicht mehr.
- Der Speedtest kostet je Messung etwas Highspeed-Volumen (schnell grob
  0,2–1,5 MB, gedrosselt nur wenige KB); `--interval`/`--speedtest-bytes`
  steuern den Verbrauch. `--speed-threshold` muss klar über der Drosselrate
  (sim24 typ. 64 kbit/s) und unter der Normalrate liegen.
- Captcha-Fehler oder nicht-netzwerkbedingte Login-Probleme beenden den Monitor
  nicht dauerhaft; sie gehen weiter über COOLDOWN zurück in den Speedtest.
  Netzwerkprobleme werden aggressiver behandelt und ohne Wartezeit erneut
  gebucht.
- **`--mode button-poll` setzt voraus, dass sim24 den Buchen-Button bei
  Drosselung oder Bereitschaft zuverlässig aktiviert.** Tut es das nicht
  (z. B. weil sim24 die Drosselung nur über reduzierte Datenrate
  signalisiert), wird der Poll-Monitor nie buchen. In dem Fall auf
  `--mode speedtest` (Default) bleiben.
- Die automatische Captcha-OCR ist **best effort**, nicht perfekt: das
  CRNN-Modell wurde auf ~75 echten sim24-Beispielen trainiert
  (`faultierGPT/sim24_captcha` claimt ~55–65% Full-String-Accuracy auf
  held-out Daten, ~76–88% per-char). Bei niedriger Confidence wird der
  Guess verworfen und der Loop holt ein frisches Captcha (bis
  `SIM24_CAPTCHA_OCR_ATTEMPTS`, Default 5). Hängt der „Aktivieren"-Schritt
  dauerhaft an Fehllesungen, steigt der Verbrauch an Versuchen (aber keine
  Doppelbuchung, da `rc==4` zuverlässig „nicht gebucht" heißt).
- Die OCR braucht `torch` + `numpy` + `pillow` im genutzten `python3` und
  ein trainiertes Modell (per `python3 captcha_solver_cli.py train`
  erzeugbar; CPU dauert ~10–30 min Pretraining, auf GPU Sekunden). Fehlt
  etwas, ist die OCR still inaktiv (einmalige Warnung) und es greift wieder
  die manuelle Kette — im Service heißt das faktisch `SIM24_CAPTCHA`/
  `sim24_captcha.txt`.
- Auf gedrosselter Leitung dauert **jede** Messung die vollen
  `--speedtest-seconds` (curl `--max-time`), weil der 2-MB-Test bis zum
  Timeout läuft und erst dann die niedrige Teil-Rate liefert. Das ist
  gewollt (so wird die Drosselung erkannt), erhöht aber die Zyklusdauer im
  Drosselfall um die Timeout-Zeit. Wer schneller messen will, kann
  `--speedtest-seconds`/`--speedtest-bytes` senken — Untergrenze beachten,
  sonst wird eine langsame Normal-Leitung fälschlich als Drosselung gewertet.

## Aktueller Stand

### Neu (2026-08-13): Button-Polling-Modus ohne Speedtest

- Neuer CLI-Flag `--mode {speedtest,button-poll}` (Default weiterhin
  `speedtest` für Backwards-Compat) plus `--poll-interval` (Default 60 s,
  auch via `SIM24_POLL_INTERVAL`).
- Neue Funktion `do_poll_monitor(args)` in `sim24.py` ersetzt den
  Speedtest durch einen reinen Button-Poll: alle `--poll-interval` s
  Login + `fetch_gprs` + `booking_state(...)`. Bei `active` ruft sie
  `run_booking_loop(..., raise_on_network_error=True)` (gleiche Schleife
  wie im Speedtest-Monitor → identisches OCR-, Captcha-Retry- und
  `--count`-Verhalten), danach `--cooldown` s. Bei nicht-aktivem Button
  **kein** `wait_for_booking` – einfach `time.sleep(poll_interval)` und
  nächste Prüfung. Netzfehler und `SystemExit` aus `do_login` werden im
  Loop abgefangen und führen zu `time.sleep(poll_interval)` + Retry statt
  zum Monitor-Ende.
- Vorteile: kein curl, kein CDN-Endpoint, kein messbedingter
  Highspeed-Volumenverbrauch; funktioniert auch, wenn
  `speed.cloudflare.com` unerreichbar ist (z. B. hinter restriktiven
  Firewalls). Nachteil: setzt voraus, dass sim24 den `Buchen`-Button bei
  Drosselung/Bereitschaft zuverlässig aktiviert – sonst wird nie gebucht.
  Wer darauf nicht vertraut, bleibt beim klassischen `--mode speedtest`.
- `main(...)` dispatcht bei `args.mode == "button-poll"` an die neue
  Funktion. `docker compose` ist nicht betroffen (CMD bleibt unverändert);
  wer im Container auf den Poll-Modus umstellen will, überschreibt
  `command:` in `docker-compose.yml`. Doku in `AGENTS.md`, `.env.example`
  und `docker/README.md` ergänzt.
- Verifikation: Syntaxcheck per `python3 -m py_compile sim24.py`,
  Argparser-Smoke-Test (`--mode button-poll --poll-interval 30`),
  `docker compose config`. Kein Live-Test gegen sim24 (echte Buchungen
  sind irreversibel).

### Neu (2026-07-11): sim24-Auth-Cookie rotiert + `booking_success`-False-Positive

- **sim24 setzt `sw_TKN` nicht mehr.** Login-302 setzt jetzt nur noch
  `sw_LGN=1`, `Bestandskunde=true`, `_SID`, `DPX`. `is_logged_in` ist auf
  Multi-Signal umgestellt: `sw_LGN == "1"` *oder* `Bestandskunde + _SID`
  *oder* die bestehende `"abmelden"/"logout"`-Text-Heuristik. Ohne
  diesen Fix schlug jeder Login mit `fail("Login fehlgeschlagen…")` fehl,
  bevor überhaupt eine Buchung starten konnte. Login-302 → /start
  folgt der Code jetzt aktiv nach, falls Auth-Cookies erst nach dem
  Redirect gesetzt werden.
- **`booking_success` erkennt Captcha-Reject explizit.** Vorher matchte
  die Heuristik Marketing-Text wie „2 GB-Highspeed-Datenpaket" auch
  im Reject-Fall und loggte „Nachbuchung ausgelöst", obwohl sim24 in
  Wirklichkeit nur den Dialog mit „Der eingegebene Code ist nicht
  korrekt" zurückspielt. Die Reject-Phrasen werden jetzt explizit
  abgefangen, bevor die Positivliste greift.
- **Neuer Returncode `rc=5`** in `book_once`: `Aktivieren` ohne
  eindeutiges Ergebnis und **ohne** Captcha-Hinweis (z. B. ungewöhnlicher
  HTTP-Status). Der OCR-Retry-Loop feuert nur noch auf `rc=4`
  (echter Captcha-Reject) und nicht mehr sinnlos auf jedes unklare
  Server-Antwortformat.
- **Upstream-URL auf `lindenau-cedix/sim24_captcha` umgestellt**
  (`CAPTCHA_MODEL_DOWNLOAD_URL` und Help-Text). MD5 vom lokalen
  `models/captcha_net.pt` (8 MB) ist mit dem remote-File identisch.
- **`.venv/` zu `.gitignore` hinzugefügt.** Lokale
  Python-Virtualenv für `torch`+`numpy`+`pillow` (~3 GB inkl. CUDA-
  Toolchain; PEP 668 verhindert sonst globale Installation auf modernen
  Debian-Python). Default-Toolchain bleibt der Docker-Pfad.
- **Erforderliche Aktion für lokale Entwicklung außerhalb Docker:**
  `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`;
  danach `sim24.py book` mit `.venv/bin/python sim24.py book …`
  ausführen (wenn die globale Python-Umgebung kein `torch` hat).
### Neu (2026-06-24): Kein COOLDOWN mehr bei Netzwerkfehlern im Monitor

- `do_monitor(...)` behandelt Speedtest-Exceptions und `mbps is None` weiterhin
  wie Drosselung und wechselt in BOOKING.
- Netzwerkfehler in Login, `wait_for_booking`, `run_booking_loop` oder beim
  Status-Refresh nach einer Buchung setzen jetzt sofort wieder `state = BOOKING`.
  Der Monitor probiert also direkt erneut zu buchen, statt erst `--cooldown`
  oder `--failure-delay` abzuwarten.
- Dafür bekam `run_booking_loop(...)` den Parameter
  `raise_on_network_error=True`; der normale `book`-Command behält sein
  bisheriges Verhalten und bricht Mehrfachbuchungen bei Netzfehlern weiter ab,
  um unbeabsichtigte Doppelbuchungen im manuellen Einzellauf zu vermeiden.
- `--failure-delay` bleibt in CLI/systemd nur als Kompatibilitätsoption, damit
  bestehende Service-Aufrufe nicht brechen. Für Monitor-Netzwerkfehler hat die
  Option keine Wirkung mehr.

### Neu (2026-06-17): Vortrainierte Modelle ins Dockerimage integriert

- **Dockerfile macht jetzt `COPY models/ /app/models/`.** Liegt im
  Build-Kontext (Repo) ein `models/captcha_net.pt`, wird es automatisch
  ins Image gebaut und von `sim24.py:_resolve_model_path()` unter
  Pfad 2 der Suchreihenfolge gefunden – ohne weitere Konfiguration.
- **Optional, nicht hart erforderlich.** Fehlt die Datei im
  Build-Kontext (frischer Klon ohne selbst gebautes Modell), laeuft
  der Build trotzdem sauber durch; Docker legt ein leeres
  `/app/models/` an und der Build-Log meldet einen klaren Hinweis.
  OCR ist im Container dann inaktiv, bis das Modell per
  `./models`-Volume gemountet oder im Container via
  `python3 captcha_solver_cli.py train` erzeugt wird.
- **`pretrained.pt` wird bewusst nicht ins Image gebaut.** Es ist nur
  Trainings-Cache, nicht fuer die Inferenz noetig, und wuerde das
  Image ohne Mehrwert ~16 MB vergroessern. Wer es fuer Retrainings
  braucht, kopiert es per bind-mount nach `/app/models/pretrained.pt`.
- **`docker/README.md` Schnellstart** umstrukturiert: jetzt drei
  Modell-Optionen (ins Image backen / per Volume einspielen / frisch
  im Container trainieren), klarer Hinweis-Block zur
  Build-Time-Integration.
- **Vorteil:** wer ein trainiertes Modell hat, kann das Image einmal
  bauen und auf beliebige Hosts ausrollen – ohne dass der
  Ziel-Host Zugang zum Repo oder zur Trainings-Pipeline braucht.
  Der `./models`-Volume-Mount bleibt erhalten, damit der User das
  Modell zur Laufzeit austauschen kann, ohne Rebuild.
- **Image-Groessen-Auswirkung:** nur wenn `models/captcha_net.pt`
  im Build-Kontext liegt, wird das Image ~16 MB groesser. Frische
  Klone ohne die Datei erzeugen weiterhin ein ~1.5 GB grosses
  Image (vom torch-CPU-Build dominiert).

### Vorheriger Stand (2026-06-17): Trainingsdaten + Docker-Deployment

- **`examples/` und `examples1/`** sind jetzt im Repo: 45 + 30 = 75 echte
  sim24-Captcha-Bilder aus dem Upstream-Repo `faultierGPT/sim24_captcha`,
  mit Filename = lower-case 5-stellige Lösung. `python3 captcha_solver_cli.py
  train --data examples examples1` reicht für ein erstes Modell; wer das
  CLI ohne Argumente aufruft, bekommt automatisch die 45 Bilder aus
  `examples/`. Format und Konventionen siehe `examples/README.md`.
- **Die zwei handgepflegten Beispielbilder** (`_captcha_captcha.jpeg`,
  `sim24_captcha_Aktivieren_Captcha.jpg`) wurden entfernt – ihre Filenames
  sind keine 5-stelligen Labels, also wurden sie vom Solver ohnehin
  ignoriert; das mitgelieferte Set ist die bessere Grundlage.
- **`Dockerfile` + `docker-compose.yml`** sind neu und der empfohlene
  Deployment-Weg. Der Container bringt `curl`, `tk` und torch-CPU
  mit, mounted `config.json`/`credentials.txt` read-only, `models/` für
  das trainierte Modell und `captcha-runtime/` für die manuelle
  Captcha-Eingabe. `read_only: true`, `cap_drop: ALL`, `no-new-privileges`,
  `tmpfs` für flüchtige Captcha-Archive. Vollständige Doku in
  `docker/README.md` (Schnellstart, Volume-Belegung, häufige Befehle,
  Anpassung der Monitor-Parameter, Migration von systemd).
- **`requirements.txt`** neu – listet `torch`, `numpy`, `pillow` für die
  optionale Captcha-OCR; `sim24.py` selbst hat weiterhin keine Pip-Abhängigkeit.
- **`.env.example`** neu – Vorlage für `SIM24_USER`/`SIM24_PASS` und
  Captcha-Env-Vars, die docker compose automatisch in den Container
  reicht.
- **`systemd/install-user-service.sh`** ist als **DEPRECATED** markiert
  und bleibt nur als Fallback für Docker-lose Hosts. Funktioniert
  weiterhin (kein Code-Bruch), wird aber nicht mehr aktiv gepflegt.
- **Pfad-Kompatibilität:** `/app` im Container ersetzt `/opt/sim24bot/`
  des alten systemd-Setups. Die Captcha-/Config-/Modell-Suchpfade in
  `sim24.py` decken beide Layouts ab, ohne dass Code geändert werden
  musste.

### Vorheriger Stand (2026-06-17): Captcha-OCR auf PyTorch-CRNN umgestellt

- Die bisherige `tesseract`-Pipeline ist raus. Stattdessen löst sim24.py
  Captchas lokal mit dem vortrainierten CRNN+CTC-Modell aus
  `faultierGPT/sim24_captcha` (Trebuchet MS Bold, 200×50, 5 Zeichen
  case-insensitiv alphanumerisch, mit Squiggly-Noise).
- Das Solver-Modul liegt als Library unter `captcha_solver/` (`Solver.solve`
  gibt `(text, confidence)` zurück). `sim24.py` ruft es im Schritt 0 von
  `show_captcha()` direkt auf — kein Subprocess-Overhead pro Captcha.
- Konfigurierbar über `--captcha-model`/`SIM24_CAPTCHA_MODEL`,
  `--captcha-min-conf`/`SIM24_CAPTCHA_MIN_CONF` (Default 0.30), und
  `--no-captcha-ocr`/`SIM24_CAPTCHA_OCR=0`.
- Lazy-Init: torch wird erst beim ersten Captcha importiert, damit
  `sim24 status` ohne torch funktioniert. Fehlt torch oder das Modell,
  meldet das Tool das einmal und fällt auf die manuelle Kette zurück.
- Der systemd-Installer kopiert `captcha_solver/` (immer) und
  `models/captcha_net.pt` (falls vorhanden) mit nach `/opt/sim24bot/` und
  trägt `--captcha-model <Pfad>` in die Unit ein. Das trainierte Modell
  wird lokal per `python3 captcha_solver_cli.py train` erzeugt; mehr
  Beispielbilder verbessern die Trefferquote.
- Alte Flags/Env entfernt: `--tesseract`, `SIM24_TESSERACT`,
  `SIM24_TESSDATA`, `SIM24_CAPTCHA_CHARSET`, `SIM24_CAPTCHA_LEN`. Die
  einzigen verbliebenen OCR-Env-Variablen sind `SIM24_CAPTCHA_OCR`,
  `SIM24_CAPTCHA_MODEL`, `SIM24_CAPTCHA_MIN_CONF`,
  `SIM24_CAPTCHA_OCR_ATTEMPTS`.

### Vorheriger Stand (2026-06-17): Speedtest „nicht auswertbar" triggert Buchung

- Vorher: `mbps is None` → `--failure-delay` warten, dann neu messen. Auf
  einer gedrosselten sim24-Leitung, auf der der CDN-Endpoint komplett
  unerreichbar wird, hat der Monitor dann nie gebucht.
- Jetzt: `mbps is None` wechselt direkt in den BOOKING-State. Auf einer
  defekten Verbindung kann das zu mehreren BOOKING-Versuchen führen; das
  pendelt sich über `wait_for_booking`/`book_once rc=2` → COOLDOWN →
  erneuter Speedtest von selbst ein, statt in einer Warteschleife zu
  hängen. **Seit 2026-06-24 zusätzlich:** echte Netzwerkfehler während
  Login/Warten/Buchung gehen nicht mehr über COOLDOWN, sondern sofort wieder
  in BOOKING.

### Vorheriger Stand (verifiziert 2026-06-15)

- **Captcha im systemd-Service funktioniert** (`/opt/sim24bot/` als
  stabiler Pfad, tkinter-Dialog, Env, Antwortdatei).
- **Login-Captcha** vor dem Formular und nach erstem Fehler.
- **Monitor State Machine** MEASING → BOOKING → COOLDOWN, mit
  `wait_for_booking` (standardmäßig ohne Zeitlimit auf den aktiven
  Button), `run_booking_loop` (mit `count=0` = bis sim24 stoppt).
- **Speedtest-Fix** in `measure_speed_mbps`: Teil-Download bei
  curl-Timeout wird ausgewertet (Drosselungsbeweis auf ~64 kbit/s),
  harter Python-Timeout als Backstop gegen hängende curl-Prozesse,
  stderr getrennt von stdout.
- **Captcha-Archiv** unter `~/.captcha/` (Bild + `.conf` mit `guess` und
  `correct`, Mikrosekunden-Suffix für Eindeutigkeit), Bewertung durch
  `_book_once_with_captcha_retry` und `do_login`. `.gitignore`
  schließt `.captcha/` aus.
- **systemd-Unit-Defaults**: `--count 0`, kein `--activate-timeout`,
  `TimeoutStopSec=300`.

## Offene Punkte / Next Steps

- Kein Live-End-to-End-Test gegen sim24 (echte Buchungen sind irreversibel)
  und keine Live-Trefferquote der PyTorch-CRNN-OCR auf echten
  sim24-Captchas gemessen. Die vom Upstream-Repo berichtete
  Genauigkeit (~55–65% Full-String, ~76–88% per-char) wurde nicht selbst
  reproduziert. Für reale Verifikation: einige Buchungen mit Debug-Logging
  fahren und das `~/.captcha/`-Archiv nachträglich auswerten. Mit den
  jetzt mitgelieferten 75 Trainingsbildern sollte das baseline-Modell
  deutlich besser abschneiden als das vorherige 0-Bilder-Default-Setup
  (nur synthetisches Pretraining), aber das ist nicht gemessen.
- **Image-Selbsttest mit echtem Modell+Inferenz steht noch aus.** Der
  Dockerfile-Schritt ist nur syntaktisch validiert (Build mit und ohne
  `models/captcha_net.pt` läuft sauber durch); ein echter End-to-End-Test,
  der das ins Image gebackene Modell im Container via
  `python3 -c "from captcha_solver.infer import Solver; ..."` läd
  und ein Captcha loest, wurde nicht gefahren. Lokal war der
  Build durch fehlende Disk fuer den vollstaendigen torch-Install
  blockiert – im CI oder auf einer Maschine mit genug freier
  Disk sollte das mit `docker compose build && docker compose run
  --rm sim24 python3 -c "from captcha_solver.infer import Solver;
  Solver('/app/models/captcha_net.pt')"` nachgeholt werden.
- ~~Die `faultierGPT/sim24_captcha`-Beispieldaten sind nicht im Repo
  enthalten.~~ **Erledigt** (2026-06-17): `examples/` (45) + `examples1/`
  (30) sind jetzt versioniert; `train` funktioniert ohne weitere
  Downloads.
- Speedtest nutzt curl (Flags/Messstrecke wie wlan-failback.sh) statt
  Python urllib – stabiler gegen CDN-Proxy-Verfälschungen. Die zwei
  Abweichungen vom Bash-Original (Teilmessung bei Timeout + harter
  Python-Backstop) sind dokumentiert und nötig. Im **Docker-Container**
  ist `curl` über `apt-get install` fest eingebaut, also kein PATH-Problem
  wie im alten `--user`-systemd-Setup.
- `curl` muss im PATH des Service vorhanden sein. Im Docker-Image ist
  `curl` installiert; im alten `--user`-systemd-Setup fehlte es
  gelegentlich. Bei Bedarf in der Unit `Environment=PATH=...` setzen oder
  curl absolut referenzieren.
- Bei gleichzeitig manuell gestarteten Läufen und aktivem Service gibt es
  derzeit keinen zusätzlichen Dateilock. systemd verhindert Doppelstarts
  der Unit, docker compose verhindert Doppelstarts des Containers – aber
  nicht parallele Handstarts neben dem Service/Container.
- Bestehende systemd-Units sollten nach dem PyTorch-Switch neu generiert
  oder manuell angepasst und per
  `systemctl --user daemon-reload && systemctl --user restart
  sim24-autobook.service` neu gestartet werden, damit die Unit-Datei die
  neuen Flags (`--captcha-model`, ggf. `--captcha-min-conf`) nutzt. Wer
  direkt auf Docker umsteigt: Service deaktivieren, Modell nach
  `./models/` kopieren, `docker compose up -d`.
- `out/`-Dumps sind weiterhin nicht per `.gitignore` ausgeschlossen.
- Die Erfolgsmeldung direkt nach einer Buchung kann wegen Provider-Latenz
  noch alten Verbrauch anzeigen; maßgeblich ist der deaktivierte
  `Buchen`-Button bzw. die spätere Gutschrift.
- Captcha-OCR ist **best effort**: bei langfristig zu niedriger
  Confidence kann der Loop Captchas dauerhaft verschlucken (5 Versuche pro
  Aktion, dann fällt es auf manuell zurück). Wer das im Service
  absichern will: zusätzlich `SIM24_CAPTCHA=...` als Fallback setzen oder
  die OCR-Schwelle per `--captcha-min-conf 0.0` deaktivieren. Im
  Docker-Setup: in `.env` `SIM24_CAPTCHA=...` setzen oder die Datei
  `./captcha-runtime/sim24_captcha.txt` befüllen.
- **Docker-Image-Größe:** das CPU-torch-Image ist ~1,5 GB groß. Für
  wirklich minimale Setups könnte man `torch` durch `onnxruntime`
  ersetzen und das trainierte Modell nach ONNX exportieren – ist aber
  Aufwand für später. Die `requirements.txt` pinnt torch bereits
  explizit auf den CPU-Index (`--extra-index-url
  https://download.pytorch.org/whl/cpu`); ohne diese Pin-Angabe würde
  pip aktuell den ~2 GB schweren GPU-Stack mit cuda-toolkit, nvidia-
  cudnn/cublas/cu* und triton aufloesen, der fuer die CRNN-Inferenz
  auf einer Handvoll 200×50-Bilder pro Stunde voellig uebertrieben ist
  und bei schlechter Netzverbindung zu `ReadTimeoutError` fuehren kann.
  Wer einen GPU-Build braucht, ersetzt die `--extra-index-url` auf
  `https://download.pytorch.org/whl/cu121` (oder eine zur CUDA-Treiber-
  Version passende Variante wie `cu118`, `cu124`). Der Rest der
  `requirements.txt` (numpy, pillow) bleibt unveraendert auf PyPI.
- **Kein Multi-Arch-Build:** `Dockerfile` zielt auf `linux/amd64`. Auf
  ARM (Raspberry Pi etc.) funktioniert das `python:3.11-slim` auch, aber
  die CPU-torch-Index-URL liefert ohnehin pro Plattform das passende
  Rad; wer mit `buildx --platform linux/arm64` baut, bekommt die ARM-
  Variante ohne Aenderung. Für einen GPU-Multi-Arch-Build muss
  zusätzlich `--extra-index-url https://download.pytorch.org/whl/cu121`
  mit dem zur ARM-CUDA passenden Tag (z. B. `cu121` nicht für `arm64`)
  verwendet werden; siehe PyTorch-Build-Matrix.
- **`docker compose run` vs. `docker compose exec`:** für interaktive
  Aufrufe (`book`, `login`, `train`) ist `run --rm` der richtige Weg –
  `exec` setzt voraus, dass der Monitor-Container schon läuft, und teilt
  sich dessen Python-Interpreter/Logs.
