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

**Login-Erhalt:** Der Monitor meldet sich **nicht** bei jedem Poll-Tick neu
an — die sim24-Session (Cookies) wird über alle Ticks hinweg weiterverwendet
und zusätzlich auf Platte gesichert, sodass sie auch einen Container-/
Prozess-Neustart überlebt. Neu angemeldet wird nur, wenn sim24 die Session
tatsächlich verworfen hat. Details: „Login-Session dauerhaft halten".

## Letzter Durchlauf (2026-12-13, Teil 4): Login dauerhaft behalten

Auftrag: „Ein Login soll so lange wie möglich erhalten bleiben – Cookies
bewahren, und nur bei einem echten Abmelden (aus welchem Grund auch immer)
neu anmelden."

**Ausgangslage (im laufenden Container sichtbar):** der Poll-Monitor hat bei
**jedem** Tick (30 s) eine komplette Anmeldung gemacht — inklusive
Captcha- challenge und 2FA-Schritt:

```
[2026-12-13 16:42:32] Poll: 'Buchen' = nein ...
[1/?] Login-Seite laden ...
      Login-Captcha erkannt, lade Bild ...
      Captcha automatisch erkannt (OCR): 'yrjym'
      2FA-Schritt erkannt (Feld 'totpCode') – sende TOTP-Code ...
      Login OK.
```

Das ist nicht nur langsam, es triggert bei sim24 auch die Captcha-Logik —
genau das Fenster, das man vermeiden will. Der Speedtest-Monitor hatte
dasselbe Problem: im BOOKING-State wurde pro Trigger eine **neue** Session
aufgebaut und neu angemeldet.

**Umsetzung in `sim24.py`:**

1. **Eine Session für die gesamte Laufzeit.** Der Monitor hält jetzt einen
   `Session`-Objekt (mit Cookiejar) über alle Iterationen; `do_poll_monitor`
   und `do_monitor` legen pro Tick keine neue Session mehr an.
2. **Server statt Cookie ist die Wahrheit.** `session_is_valid(resp)` prüft
   die *gerenderte* Seite: zeigt sie das Login-Formular
   (`UserLoginType[alias]`/`[password]`) oder einen 2FA-Schritt, ist die
   Session weg. Ein Cookie im Cookiejar kann dagegen noch lange „gültig"
   aussehen, obwohl der Server die Session längst verworfen hat.
3. **`LoginKeeper`** kapselt das: `ensure_page()` holt die Nachbuchseite und
   meldet nur dann neu an, wenn die Session ungültig ist; `login()` sichert
   die Cookies; `save()` schreibt sie zurück.
4. **Cookie-Persistenz.** `save_session_cookies()`/`load_session_cookies()`
   schreiben den Cookiejar als JSON (inkl. Session-Cookies ohne Ablaufdatum
   — `MozillaCookieJar` würde genau die, z.B. `_SID`, verwerfen). Standardpfad:
   `<Verzeichnis von sim24.py>/captcha-runtime/cookies.json` (im Docker-Setup
   das gemountete Volume → überlebt `docker compose restart`), sonst
   `~/.config/sim24/cookies.json`. Datei wird mit `chmod 600` angelegt.
5. **`clear_auth_cookies()` vor jedem Relogin.** Sonst würde ein
   *gescheiterter* Login noch als Erfolg durchgehen, weil `is_logged_in()`
   auch die Reste der alten Session auswertet.
6. **`wait_for_booking()`** erkennt eine mitten im Warten abgelaufene Session
   (`logged_out`) und bricht ab, statt ewig auf einen Button zu warten, den
   es ohne Session gar nicht gibt.
7. **CLI:** `--cookie-file PFAD` (auch `SIM24_COOKIE_FILE`),
   `--no-persist-session`, `--force-login` (nur für `status`/`book`/`login`).

**Verifikation:**

* Offline-Test (Fake-sim24-Server, `/tmp/sim24test/`): 1 Login für 4+
  Poll-Ticks; Relogin genau einmal, wenn der Server die Session verwirft;
  Cookie-Datei mit `chmod 600`; Session über Prozess-Neustart erhalten;
  gescheiterter Relogin wird nicht als Erfolg gewertet; Speedtest-Monitor
  meldet sich ebenfalls nur einmal an. **Vorher (git HEAD): 3 Logins für
  3 Poll-Ticks.**
* **Live gegen sim24** (Container, `docker compose run --rm sim24 … status`):
  * 1. Lauf: Login mit Captcha (OCR) + 2FA → `Login OK.`,
    `captcha-runtime/cookies.json` mit 4 Cookies (`sw_LGN`, `_SID`, `DPX`,
    `Bestandskunde`).
  * 2. Lauf: „4 gespeicherte Session-Cookies geladen" → **ein** GET auf die
    Nachbuchseite, **kein** Login, **kein** Captcha.
  * Monitor neu gestartet (Container recreatet): lädt die Cookies,
    pollt weiter – im Log erscheint **kein** „Login OK." mehr.
  * Container ohne Cookie-Datei neu gestartet: genau **ein** Login
    (Captcha + 2FA), danach nur noch Polls.

## Letzter Durchlauf (2026-12-13, Teil 3): Login kaputt – drei Ursachen

Ausgangspunkt: der Nutzer meldete „Login fehlgeschlagen, 2FA-Secret ist
nicht gesetzt – obwohl er in der config.json steht". Bei der Analyse
stellten sich **drei** unabhaengige Fehler heraus:

### 1. Der Container konnte die 600er-Dateien nicht lesen (DAC, nicht SELinux!)

`config.json` stand auf `chmod 600` (Vorgabe: Host-Dateien mit Passwort
sollen nicht fuer alle lesbar sein). Der Container laeuft als root mit
`cap_drop: ALL` – **ohne `CAP_DAC_OVERRIDE` darf root die Datei des
Host-Benutzers (uid 1000) nicht lesen**, SELinux war hier bereits
korrekt (`container_file_t` nach `:z`).

Beweis:

```
docker run --rm                     -v ...:ro,z alpine:3 cat config.json  # liest
docker run --rm --cap-drop ALL      -v ...:ro,z alpine:3 cat config.json  # Permission denied
docker run --rm --user 1000:1000    -v ...:ro,z alpine:3 cat config.json  # liest
```

Fix: `cap_add: DAC_OVERRIDE` in `docker-compose.yml` (bewusst *statt*
`user: 1000:1000`, weil das Volume `./captcha-runtime` dann noch dem
Host-Benutzer gehoeren muss).

**Konsequenz:** Die Dateien sind ueber die Env-Variablen erreichbar
(`.env` → `SIM24_USER`/`SIM24_PASS`) – der Monitor lief deshalb trotz
kaputter Dateien. Am `totp`-Befehl fiel es aber auf, weil das Secret nur
in der Datei steht.

### 2. Der Login konnte grundsätzlich nie ein Captcha bestehen

sim24 vergibt **bei jedem Reload der Login-Seite ein neues Captcha**
(eigene `n`-ID im Bild-URL). Der alte Ablauf war aber:

1. Captcha-Bild holen und loesen
2. Seite neu laden (frischer `_token`)  ← **hier wird das Captcha ersetzt**
3. POST mit dem **alten** Captcha-Guess

Der Guess gehörte damit immer zu einem bereits ersetzten Captcha –
sim24 meldete konsequent „Der eingegebene Code stimmt mit dem
angezeigten Code nicht überein". Fix: **erst die Seite neu laden, dann
das Bild dieser Seite holen und loesen** (Reihenfolge wie im Browser).

Auswirkung: Das in AGENTS.md dokumentierte „~55–65 % Full-String-
Accuracy" der OCR war fuer den Login-Pfad nie erreichbar – der Guess
konnte nie stimmen.

### 3. Die 2FA-Erkennung hat die normale Login-Seite als Challenge gewertet

sim24 zeigt auf **jeder** Login-Seite den Reiter
„Zwei-Faktor-Authentifizierung aktivieren". Die Textsuche nach
2FA-Stichworten traf deshalb immer zu, und der Fallback („genau ein
leeres sichtbares Textfeld") wählte das **Benutzername-Feld** als
Code-Feld. Ergebnis: sim24 bekam einen TOTP-Code im Alias-Feld.

Fix:
- `"2-faktor"`, `"zwei-faktor"` aus `TOTP_TEXT_HINTS` entfernt (zu
  unspezifisch – der Aktivierungs-Reiter steht auf jeder Login-Seite).
- Der Fallback überspringt jetzt **Login-Formulare** (`_is_login_form()`)
  und Felder wie alias/password/logindata/msisdn/email/zipcode.
- Regressionstest gegen die echten, gedumpten sim24-Seiten: keine wird
  mehr als 2FA erkannt.

### 4. Stille Fehler wurden laut

`_read_totp_file()` und `_read_cred_file()` haben Lesefehler
verschluckt bzw. nur im Verbose-Modus gemeldet – im Container war
dadurch nicht erkennbar, dass die Datei unlesbar war. Neu: `warn()`
(immer sichtbar, ohne `--verbose`) meldet unlesbare Zugangsdaten-Dateien
mit Rechte-Hinweis.

### 5. Neue Trainingsdaten + neues Modell

sim24 liefert Captchas mit **5 *oder 6* Zeichen** (z.B. `lxf2a6`,
`v8wlp2`) – das Upstream-Modell ist aber auf genau 5 Zeichen trainiert
(`NUM_CHARS = 5`), 6-stellige Captchas sind damit grundsätzlich nicht
lösbar. Ausserdem ist die Trefferquote der OCR auf echten, aktuellen
Captchas niedrig.

Gesammelt: **162 aktuelle Captchas** direkt von sim24 (`GET /` →
Captcha-Bild-URL → Bild), per Sichtprüfung von Hand beschriftet und als
`examples/` (51) + `examples2/` (111) abgelegt. Modell damit
nachtrainiert (Startpunkt: `models/pretrained.pt`, im Container, weil
der Host kein torch hat).

**Ergebnis:** Full-String 4,2 % → **94,9 %** (Gesamtmenge) bzw.
**75,0 %** auf dem held-out-Split; Per-Char 44,0 % → **98,7 %** bzw.
**93,8 %**. Der Login klappt damit praktisch im ersten Versuch statt
nach 5 Captcha-Anläufen.

### 6. Das echte 2FA-Formular – und warum es initially nicht lief

Beim ersten echten 2FA-Login (nach Aktivierung im Portal) zeigte sich:
sim24 fragt den Code **nach** dem Passwort in einem eigenen Formular
ab (`POST /login/2fa_check`, PIN-Widget `totpCode_digit_1..6` +
verstecktes Sammelfeld `totpCode` + `_csrf_token`). Zwei Bugs blockierten
das:

- `is_logged_in()` erkannte die 2FA-Seite als „eingeloggt", weil sie im
  Logout-Timer-Div das Wort `logout` enthält → der 2FA-Schritt wurde nie
  ausgelöst.
- Die Felderkennung hätte das erste Ziffern-Feld (`totpCode_digit_1`)
  statt des Sammelfelds (`totpCode`) befüllt.

Fixes: `is_logged_in()` gibt bei vorhandenem 2FA-Formular `False`
zurück; `find_totp_field()` bevorzugt das Sammelfeld;
`submit_totp_step()` füllt zusätzlich die Ziffern-Felder; der 2FA-Schritt
wird jetzt **allein vom Vorhandensein des 2FA-Formulars** ausgelöst (bis
zu 3 Codes, falls sim24 einen ablehnt). Live verifiziert: `sw_LGN = 1`
und die GPRS-Seite zeigt wieder den echten Verbrauch.

## Letzter Durchlauf (2026-12-13, Teil 2): 2FA-Unterstützung (TOTP)

- Aufgabe: 2FA-Kompatibilität – sim24 soll zeitbasierte Codes selbst
  berechnen können, damit im Docker-Container (kein TTY) ein Login mit
  Authentifizierungs-App möglich ist.
- Umsetzung in `sim24.py` (ohne neue Abhängigkeit, reine Standardbibliothek):
  - `totp_code()` nach RFC 6238 (SHA1, 6 Stellen, 30 s) inkl.
    `_base32_decode()` (Leerzeichen/Bindestriche ignoriert, Padding ergänzt).
  - `resolve_totp_secret()`: `--totp-secret` → `SIM24_TOTP_SECRET` →
    `"totp_secret"`/`"totp": {"secret": …}` in `config.json` → Zeile
    `totp: <SECRET>` in `credentials.txt`.
  - `find_totp_field()`/`find_totp_form()`: 2FA-Feld über den Feldnamen
    oder (Fallback) über 2FA-Hinweise im Seitentext.
  - `submit_totp_step()`: 2FA-Formular absenden (Formularfelder +
    frischer `_token`, Alias/Passwort nachgetragen, Submit-Button
    mitgeschickt, optionales Captcha mitgelöst).
  - Integration in `_login_attempt()` in zwei Varianten: 2FA-Feld schon
    im Login-Formular (Code im ersten POST) und 2FA als zweiter Schritt
    nach dem Passwort-POST – auch im Captcha-Retry-Zweig.
  - `do_login()`/`_login_pair()` nehmen `totp_secret` durch; alle fünf
    Aufrufstellen reichen ihn weiter.
  - Neuer Befehl `sim24.py totp` (gibt Code + Restgültigkeit aus, nie
    das Secret) und Flag `--totp-secret`.
  - `docker-compose.yml`: `SIM24_TOTP_SECRET: "${SIM24_TOTP_SECRET:-}"`,
    `.env.example` um den 2FA-Abschnitt ergänzt.
- Verifikation: RFC-6238-Testvektoren (alle 6 SHA1-Vektoren korrekt,
  auch ohne Padding/mit Leerzeichen im Secret); Offline-Test des
  2FA-Formular-Erkennens (positiv `UserLoginType[otp]`, Fallback
  `UserLoginType[code]`, Negativtest normale Login-Seite → kein 2FA);
  Offline-Test des kompletten Login-Flows mit simulierter 2FA-Seite
  (2 POSTs: Passwort → Code → eingeloggt; ohne Secret genau 1 POST);
  `python3 sim24.py totp` im Container; Login **ohne** Secret weiterhin
  erfolgreich (Rückwärtskompatibilität).
- **Nicht verifiziert:** der Live-2FA-Login gegen sim24 – im Testkonto
  war 2FA nicht aktiv, der Login klappte ohne Code. Sobald das Secret
  gesetzt und 2FA im Portal aktiv ist, muss
  `docker compose run --rm sim24 python3 /app/sim24.py login -v` den
  2FA-Schritt zeigen ("2FA-Schritt erkannt …").

## Letzter Durchlauf (2026-12-13)

- Aufgabe: der Docker-Container startete nicht – im Log stand
  `FEHLER: Kein Benutzername angegeben.`, obwohl die Zugangsdaten in
  `config.json`, `credentials.txt` und `.env` gesetzt waren.
- Ursache 1 (der eigentliche Blocker): **SELinux**. Die vier
  Bind-Mounts trugen das Label der Host-Dateien (`user_home_t`), während
  der Container-Prozess in `container_t` läuft – SELinux verweigerte
  den Zugriff, sim24.py sah eine unlesbare Datei und meldete fehlende
  Zugangsdaten (kein TTY im Container → `input()` → EOFError).
  Bewiesen per `docker run --security-opt label=disable` (liest) vs.
  Default (Permission denied).
  Fix: `:z` auf allen vier Mounts in `docker-compose.yml`.
- Ursache 2: `.env` war wirkungslos – Compose injiziert `.env`-Werte
  **nicht** automatisch in den Container, sie speisen nur die
  `${...}`-Substitutionen der Compose-Datei. Fix: explizite
  `environment:`-Einträge (`SIM24_USER: "${SIM24_USER:-}"` usw.).
- Ursache 3: `config.json`/`.env` enthielten ein **veraltetes
  Passwort**, `credentials.txt` das gültige. Da `load_credentials()`
  `config.json` zuerst las und daraus ein vollständiges Paar bildete,
  wurde `credentials.txt` nie ausgewertet.
  Fix in `sim24.py`: `credential_candidates(args)` sammelt alle
  vollständigen (user, pw)-Paare aus allen Quellen; `do_login(...)`
  probiert sie der Reihe nach, bis eines funktioniert. Das erste Paar
  bleibt exakt das alte Verhalten (Reihenfolge: CLI > Env > Dateien).
  Zusätzlich das veraltete Passwort in `config.json` und `.env` auf den
  verifizierten Stand gebracht (Passwort-Dateien jetzt `chmod 600`).
- Verifikation: `docker compose config` (YAML), Image neu gebaut,
  `docker compose run --rm sim24 python3 /app/sim24.py status -v`
  → `Login OK.` + Statusausgabe; Monitor läuft und pollt
  (`Poll: 'Buchen' = nein …`) ohne Crash-Loop. Login- und
  Buchungslogik wurden **nicht** verändert (nur die Auswahl der
  Zugangsdaten-Paare davor).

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
- `examples/` (51) und `examples2/` (111) – **live von sim24 geholte und
  von Hand beschriftete** Captchas (162 insgesamt, Stand 2026-12-13)
  - Filename-Stem = 5-stellige alphanumerische Lösung in lower-case
  - `examples/` + `examples2/` sind der Trainingssatz für
    `models/captcha_net.pt` (94,9 % full-string auf diesem Satz,
    75 % auf dem held-out-Split)
  - **Die Beispieldaten des Upstream-Repos `lindenau-cedix/sim24_captcha`
    existieren nicht** (weder dort noch hier) – die früheren Aussagen in
    diesem Dokument waren falsch.
  - Weitere Beispiele verbessern die Trefferquote weiter; sammeln per
    `GET /` → Captcha-Bild-URL → Bild, beschriften, in `examples2/`
    legen, neu trainieren.
- `models/`
  - trainiertes Modell `captcha_net.pt` (**versioniert**, 2026-12-13 auf
    den 162 Live-Bildern nachtrainiert; siehe "Modell-Integration")
  - pretrained cache `pretrained.pt` (**versioniert**, synthetische
    Vortrainierung, Startpunkt für `train`)
- `tests/`
  - `test_session.py` — Regressionstests für den **Login-Erhalt** (nur
    Standardbibliothek, kein pytest nötig): 1 Login für viele Poll-Ticks,
    Relogin bei Session-Verfall, Cookie-Datei mit `chmod 600`, Session über
    Prozess-Neustart, gescheiterter Relogin ≠ Erfolg, Speedtest-Monitor
    mit einem Login.
  - `fake_sim24.py` — minimaler Fake-sim24-Server (Login-Seite, GPRS-Seite,
    Session-Verwaltung), gegen den die Tests laufen.
  - Aufruf: `python3 tests/test_session.py` (dauert ~1 min, netzunabhängig).
- `Dockerfile`
  - `python:3.11-slim` + `apt-get install curl ca-certificates tcl tk libgomp1`
    + `pip install -r requirements.txt` (torch CPU, numpy, pillow)
  - kopiert `sim24.py`, `captcha_solver/`, `captcha_solver_cli.py`,
    `config.example.json`, `requirements.txt` – **nicht** `examples/`/
    `examples2/` (die Trainingsdaten liegen nur im Repo, nicht im Image;
    fürs Training im Container per Volume einbinden, siehe oben)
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
  - bind-mounts: `./config.json → /app/config.json:ro,z`,
    `./credentials.txt → /app/credentials.txt:ro,z`, `./models → /app/models:z`,
    `./captcha-runtime → /app/captcha-runtime:z` (für `sim24_captcha.txt` +
    Captcha-Bild bei inaktiver OCR **und** die Session-Cookies
    `cookies.json` — damit überlebt der Login einen Container-Neustart).
    **Das `:z` ist auf SELinux-Systemen
    (Fedora/RHEL) Pflicht** – ohne ihn verweigert SELinux den Zugriff
    (`user_home_t` vs. `container_t`) und der Container meldet
    `Kein Benutzername angegeben`.
  - **Standard-`command` seit 2026-08-13:** `--mode button-poll
    --poll-interval 60 --cooldown 180` – überschreibt den `CMD` aus dem
    `Dockerfile`. Wer lieber den klassischen Speedtest-Monitor will,
    ersetzt den `command:`-Block durch den auskommentierten
    `ALT`-Block darunter (bzw. lässt ihn weg und übernimmt das `CMD`
    aus dem Dockerfile, das exakt dem Speedtest-Monitor entspricht).
  - Compose-Env-Datei (`.env`) wird automatisch geladen – nutzbar für
    `SIM24_USER`/`SIM24_PASS`, `SIM24_POLL_INTERVAL` und alle
    Captcha-Env-Variablen. **Wichtig:** Compose injiziert `.env`-Werte
    nicht von allein in den Container; sie speisen nur die `${...}`-
    Substitutionen der Compose-Datei. Deshalb stehen dort ausdrücklich
    `environment:`-Einträge wie `SIM24_USER: "${SIM24_USER:-}"`.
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
python3 sim24.py totp                       # 2FA-Code ausgeben (Diagnose)
python3 sim24.py status --force-login       # Diagnose: wirklich neu anmelden
python3 -m py_compile sim24.py
bash -n systemd/install-user-service.sh

# Regressionstests (nur Standardbibliothek, laufen gegen einen Fake-sim24)
python3 tests/test_session.py               # Login-Erhalt, Relogin, Persistenz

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
python3 captcha_solver_cli.py train --data examples examples2  # 162 Live-Bilder
python3 captcha_solver_cli.py eval --data examples examples2
python3 sim24.py book --no-captcha-ocr        # OCR fuer einen Lauf abschalten
python3 sim24.py book --captcha-min-conf 0.5  # strengerer Confidence-Threshold

# Im Container trainieren (bind-mount von ./models/ schreibt zurück auf den Host)
docker compose run --rm sim24 python3 captcha_solver_cli.py train
```

## Architektur / relevante Bausteine

### Zugangsdaten-Auflösung

`load_credentials(args)` bestimmt das **erste** (Benutzername, Passwort)-Paar
in dieser Reihenfolge:

1. `--user`/`--password`, sonst `SIM24_USER`/`SIM24_PASS` (Env)
2. `--config <pfad>` (falls gesetzt)
3. `./config.json`, `./credentials.txt`
4. `~/.config/sim24/config.json`, `~/.config/sim24/credentials.txt`

Fehlt in allen Quellen etwas, wird interaktiv nachgefragt (`input()` /
`getpass`); im Container gibt es kein TTY → `EOFError` → Abbruch mit
`Kein Benutzername angegeben.`.

**Fallback-Kette:** `credential_candidates(args)` sammelt *alle*
vollständigen Paare aus allen Quellen (Reihenfolge: gemischtes Legacy-Paar
zuerst, dann Env/CLI, dann je Datei). `do_login(sess, user, pw, verbose,
candidates=…)` probiert sie der Reihe nach, bis eines funktioniert.
Damit verdeckt ein veraltetes Passwort in `config.json` nicht mehr ein
gültiges in `credentials.txt`. Verwendet an allen Login-Aufrufstellen
(`do_book`, `do_status`, `do_login_only`, `do_monitor`, `do_poll_monitor`).
Bei genau *einer* Quelle ändert sich das Verhalten nicht (kein zusätzlicher
Login-Versuch).

### Login-Session dauerhaft halten

Ein sim24-Login ist „teuer": sim24 zeigt bei verdächtigen Logins ein
**Captcha**, bei aktivem 2FA zusätzlich einen Code. Deshalb wird die
Anmeldung nicht bei jedem Monitor-Tick erneuert, sondern so lange wie
möglich **am Leben gehalten**.

**Grundregel: der Server ist die Quelle der Wahrheit, nicht das Cookie.**
Ein Cookie im Cookiejar kann noch lange „gültig" aussehen, obwohl sim24
die Session längst verworfen hat (Timeout, Logout, Cookie-Rotation).
Deshalb wird die *gerenderte Seite* ausgewertet:

- `page_is_login_page(html, url)` — die Seite zeigt das Login-Formular
  (`UserLoginType[alias]` / `UserLoginType[password]`). sim24 leitet
  unauthentifizierte Zugriffe dorthin um.
- `session_is_valid(resp)` — `False`, wenn die Seite das Login-Formular
  **oder** einen 2FA-Schritt zeigt (`find_totp_form`), sonst `True`.

**Bausteine:**

- `LoginKeeper` — kapselt Anmeldung + Cookie-Persistenz:
  - `ensure_page()` — holt die Nachbuchseite (`fetch_gprs`) und meldet nur
    dann neu an, wenn `session_is_valid()` `False` ist. Wird von beiden
    Monitoren und von `status`/`book`/`login` benutzt.
  - `login()` — wirft vorher die alten Auth-Cookies weg
    (`clear_auth_cookies()`: `sw_TKN`, `sw_LGN`, `Bestandskunde`), ruft
    `do_login()` und sichert danach die Cookies. Ohne das Aufräumen würde
    ein **gescheiterter** Relogin noch als Erfolg durchgehen, weil
    `is_logged_in()` auch die Reste der alten Session auswertet.
  - `save()` — schreibt die Cookies auf Platte (schreibt nur, wenn sich
    etwas geändert hat).
- `session_cookie_file(args)` — Pfad der Cookie-Datei:
  `--cookie-file`/`SIM24_COOKIE_FILE` → sonst
  `<Verzeichnis von sim24.py>/captcha-runtime/cookies.json` (im Docker-Setup
  das gemountete Volume) → sonst `~/.config/sim24/cookies.json` → sonst
  `/tmp`. `--no-persist-session` schaltet die Persistenz ab.
- `save_session_cookies()` / `load_session_cookies()` — eigener JSON-Format
  (`{"cookies": [...]}`), **kein** `MozillaCookieJar`: der würde
  Session-Cookies ohne Ablaufdatum verwerfen — genau die (`_SID`) sind aber
  die eigentliche Anmeldung. Die Datei wird mit `chmod 600` angelegt.
- `wait_for_booking(..., first_resp=…)` — kann eine bereits geholte Seite
  wiederverwenden (spart einen Request) und liefert `logged_out`, wenn die
  Session mitten im Warten abgelaufen ist. Der Monitor meldet sich dann
  einmal neu an und wartet weiter, statt ewig auf einen Button zu warten,
  den es ohne Session gar nicht gibt.

**Verhalten der Monitore:**

- `do_monitor` (Speedtest) und `do_poll_monitor` (Button-Poll) halten **eine**
  `Session` über die gesamte Laufzeit. Pro Trigger/Tick wird die Nachbuchseite
  geholt; ist die Session gültig, passiert sonst nichts (kein Login, kein
  Captcha, kein 2FA).
- `do_status`/`do_book`/`do_login_only` nutzen ebenfalls den `LoginKeeper`:
  eine vorhandene Session-Datei genügt, es wird nicht angemeldet, solange
  sim24 die Session noch kennt. `--force-login` erzwingt einen echten Login
  (Diagnose).

**Grenzen:** sim24 hält eine Session-server-seitig nur begrenzt (in der
Praxis ~2 h, `_SID`-Cookie). Danach meldet sich das Tool automatisch wieder
an — **einmal**, mit Captcha und 2FA, nicht bei jedem Poll.

### 2FA / TOTP (RFC 6238)

sim24 sichert den Login mit einer Authentifizierungs-App ab: **nach dem
Passwort** kommt ein zweiter Schritt, in dem ein zeitbasierter Code
(6-stellig, 30-s-Takt, HMAC-SHA1 über Base32) abgefragt wird. sim24.py
rechnet den Code **selbst** – ohne externe Abhängigkeit (`pyotp` ist
bewusst nicht eingebunden; der Kern bleibt Standardbibliothek-only).

**Das echte 2FA-Formular von sim24** (verifiziert am 2026-12-13 an der
echten Seite, nicht geraten):

```html
<form method="post" action="/login/2fa_check" id="loginAction"
      data-ajax="false" autocomplete="off">
  <div class="p-site-login-user" id="totpSection">
    <span>Code aus der Authentifizierungs-App</span>
    <div class="pin-group" data-target="#totpCode" data-masked="false">
      <input type="text" name="totpCode_digit_1" maxlength="1" ...>
      ... bis totpCode_digit_6 ...
    </div>
    <input type="text" id="totpCode" name="totpCode"
           style="display:none;" maxlength="6">
    <input name="backupCode"> <input name="_csrf_token" value="...">
  </div>
</form>
```

Es ist also ein **PIN-Widget**: sechs sichtbare Einzelfelder
(`totpCode_digit_1`…`_6`) plus ein verstecktes Sammelfeld `totpCode`,
in das die App-Logik die Ziffern zusammenzieht. Der Server liest den
Code aus dem Sammelfeld; die Einzelfelder werden zur Sicherheit
mitgeschickt. `_csrf_token` muss mitgehen.

**Zwei Fallen, die den 2FA-Schritt initially komplett verhindert haben:**

1. `is_logged_in()` meldete die 2FA-Seite als „eingeloggt", weil sie im
   Logout-Timer-Div das Wort `logout` enthält (Text-Heuristik). Damit
   wurde der 2FA-Schritt nie ausgelöst. Fix: `is_logged_in()` gibt bei
   vorhandenem 2FA-Formular jetzt `False` zurück.
2. Die Erkennung lief nur, wenn `not is_logged_in(...)` galt. Richtig ist:
   **das Vorhandensein des 2FA-Formulars** entscheidet, nicht der
   Login-Status.

Zusätzlich bevorzugt `find_totp_field()` jetzt das Sammelfeld
(`totpCode`) gegenüber den Ziffern-Feldern – sonst wäre der Code in
`totpCode_digit_1` gelandet statt in `totpCode`.

**Bausteine:**

- `totp_code(secret, *, when=None, digits=6, period=30, algorithm="SHA1")`
  – RFC-6238-Implementierung (`_base32_decode()` + HMAC + dynamische
  Trunkierung). Verifiziert gegen die Testvektoren aus RFC 6238
  Anhang B (SHA1, 8 Stellen): T=59 → `94287082`, T=1111111109 →
  `07081804`, … – alle korrekt. Leerzeichen/Bindestriche im Secret
  werden ignoriert, fehlendes `=`-Padding wird ergänzt.
- `resolve_totp_secret(args)` – Secret auflösen:
  `--totp-secret` → `SIM24_TOTP_SECRET` → `"totp_secret"` (oder
  `"totp": {"secret": …}`) in `config.json` → Zeile `totp: <SECRET>`
  in `credentials.txt` (auch `totp_secret=`). Die Datei-Reihenfolge
  ist dieselbe wie bei den Zugangsdaten (`_cred_file_paths()`).
  `_read_cred_file()` überspringt `totp:`-Zeilen, damit sie nicht als
  `user:pass` gelesen werden.
- `find_totp_field(form)` / `find_totp_form(page, html)` – 2FA-Feld
  finden: primär über den Feldnamen (`TOTP_FIELD_HINTS`: `2fa`, `otp`,
  `totp`, `mfa`, `authcode`, `sicherheitscode`, …), Fallback über
  `TOTP_TEXT_HINTS` im Seitentext (für generische Namen wie
  `UserLoginType[code]`). **Negativtest:** eine normale Login-Seite
  wird nicht als 2FA erkannt.
- `submit_totp_step(sess, resp, secret, user, pw, verbose)` – Code
  berechnen und das 2FA-Formular absenden: übernimmt die Formularfelder
  (inkl. frischem `_token`), setzt den Code, trägt Alias/Passwort nach
  (das Formular wird ohne Passwortwert neu gerendert) und schickt einen
  vorhandenen Submit-Button mit. Optional: ein Captcha auf der
  2FA-Seite wird mitgelöst.
- `_totp_form_url()` – Ziel-URL: `action`-Attribut, sonst bei einem
  Login-Formular `LOGIN_CHECK`, sonst die aktuelle Seite.

**Integration in den Login-Flow** (`_login_attempt`), zwei Varianten:

- **Variante A** – das Login-Formular enthält das 2FA-Feld schon:
  der Code wird im ersten POST mitgeschickt. (Für sim24 NICHT der Fall:
  die Login-Seite hat kein 2FA-Feld – verifiziert.)
- **Variante B** – sim24 fragt den Code in einem zweiten Schritt: nach
  dem Passwort-POST (inkl. Redirect-Follow) wird die Antwort auf ein
  2FA-Formular geprüft und dieses abgeschickt (`POST
  /login/2fa_check`). Bis zu 3 Codes werden probiert: steht nach dem
  POST das 2FA-Formular immer noch da, wurde der Code abgelehnt.

`do_login(...)`/`_login_pair(...)` nehmen `totp_secret` durch und geben
ihn an `_login_attempt(...)` weiter; alle fünf Aufrufstellen lösen ihn
über `resolve_totp_secret(args)` auf (die Monitore einmalig vor der
Schleife). **Ohne Secret verhält sich der Login exakt wie vorher** –
es wird kein zusätzlicher POST abgesetzt.

**Diagnose:** `python3 sim24.py totp` gibt den aktuellen Code plus
Restgültigkeit aus (nie das Secret). `sim24.py totp` ist auch als
Container-Kommando verfügbar.

**Live verifiziert (2026-12-13):** mit gesetztem `totp_secret` in der
`config.json` meldet sich sim24 mit `2FA-Schritt erkannt (Feld
'totpCode')`, der Code wird akzeptiert, der Login liefert `sw_LGN = 1`
und die GPRS-Seite zeigt wieder den echten Verbrauch. Ohne Secret
bleibt es beim alten Verhalten (sim24 antwortet dann mit
`Die Angaben sind nicht korrekt` bzw. verlangt den Code nicht).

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

**Trainingsdaten (Stand 2026-12-13, korrigiert):** Die Beispieldaten
des Upstream-Repos `lindenau-cedix/sim24_captcha` (= `faultierGPT/
sim24_captcha`) existieren **nicht** – weder im Upstream-Repo selbst
(geprüft per `git clone`) noch in diesem Checkout. Das dortige `README`
verweist auf `examples/`, liefert sie aber nicht mit.

Stattdessen enthält dieses Repo jetzt **live gesammelte** Captchas:

- `examples/` – 51 aktuelle sim24-Captchas
- `examples2/` – 111 weitere aktuelle Captchas
- zusammen 162 Bilder, alle per Sichtprüfung von Hand beschriftet
  (Filename = Lösung, lower-case, 5 Zeichen – wie vom Solver-CLI
  erwartet). Gesammelt per `GET /` → Captcha-URL → Bild; die 9 mit
  `g`/`l`/`q` wurden verworfen, weil diese Zeichen nicht zum
  sim24-Zeichensatz gehören (siehe unten).

**Der Zeichensatz hat sich gegenüber dem Upstream verschoben:** die
Live-Captchas verwenden 29 Zeichen (`23456789abcdefhjkmnprstuvwxyz`) –
`i`, `l`, `o`, `0`, `1` kommen in 854 beobachteten Zeichen **kein
einziges** Mal vor. Das entspricht exakt dem Alphabet des
Upstream-Modells, dessen `config.py` diese Zeichen bewusst als
"ambiguous" ausschließt. Wichtig für das Training: `alphabet_from_labels()`
leitet das Alphabet **aus den Labels** ab – ein abweichendes Alphabet
macht den `pretrained.pt`-Cache unbrauchbar und löst eine komplette
synthetische Neu-Vortrainierung aus (Stunden auf CPU).

**Modellstand:** `models/captcha_net.pt` ist auf den 162 Live-Bildern
nachtrainiert (Startpunkt: der synthetisch vortrainierte Cache
`models/pretrained.pt`):

| Modell | Full-String | Per-Char |
|---|---|---|
| Upstream (vorher) | 4,2 % | 44,0 % |
| neu (162 Live-Bilder) | **94,9 %** (Gesamtmenge) | **98,7 %** |
| neu, ehrlich (held-out 32) | **75,0 %** | **93,8 %** |

Trainingskommando (im Container, weil der Host kein torch hat):

```bash
docker compose run --rm \
  -v "$PWD/examples:/app/examples:ro,z" \
  -v "$PWD/examples2:/app/examples2:ro,z" \
  sim24 python3 /app/captcha_solver_cli.py train \
    --data examples examples2 --synthetic 5000 --pretrain-epochs 30 \
    --mix-synth 100 --repeat 2 --epochs 30 --out /app/models/captcha_new.pt
```

`--mix-synth 100 --repeat 2 --epochs 30` statt der Defaults: die
On-the-fly-Erzeugung synthetischer Captchas (PIL-Warping) kostet auf
CPU ~2 min pro Epoch – mit den Defaults (2000 Mix, repeat 12, 150
Epochs) wären das ~7 Stunden. Der synthetische Pretraining-Cache wird
trotzdem wiederverwendet (Alphabet stimmt überein), es läuft also **keine**
Neu-Vortrainierung der synthetischen Daten.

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

`.gitignore` schließt `.captcha/` sowie `config.json`, `.env` und
`credentials.txt` aus: personenbezogene Captchas und die Zugangsdaten
gehören nicht ins Repo. **Die Modelle `models/captcha_net.pt` und
`models/pretrained.pt` sind dagegen versioniert** (verifiziert am
2026-12-13: `git ls-files models/` zeigt beide; das Repo ist dadurch
~30 MB groß). Das ist Absicht: das trainierte Modell soll mit dem Repo
ausgeliefert werden, damit die Captcha-OCR ohne Training funktioniert.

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
  - `./config.json` → `/app/config.json:ro,z` (Zugangsdaten)
  - `./credentials.txt` → `/app/credentials.txt:ro,z` (Alternative)
  - `./models/` → `/app/models/:z` (trainiertes Captcha-Modell; im
    Container schreibbar, weil der Solver-Cache `pretrained.pt` hier
    ablegt)
  - `./captcha-runtime/` → `/app/captcha-runtime/:z` (Antwortdatei +
    Captcha-Bild bei inaktiver OCR)
  - `:z` relabelt die Host-Dateien auf `container_file_t`; ohne die Option
    verweigert SELinux auf Fedora/RHEL den Zugriff (Symptom: `Kein
    Benutzername angegeben`). Nach dem *Ersetzen* einer Datei auf dem Host
    (neue inode → neues Label) braucht es `docker compose up -d
    --force-recreate`.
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
  automatisch. **Die Werte landen aber nur dann als Env-Vars im Container,
  wenn sie in `docker-compose.yml` per `${VAR}` referenziert werden** –
  Compose injiziert `.env` nicht von allein in den Container. Im
  Compose-File steht dafür je Variable ein `environment:`-Eintrag
  (`SIM24_USER: "${SIM24_USER:-}"` usw.). Env-Werte überschreiben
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
- **Ein Login pro Monitor-Tick ist der Normalfall – und der Fehler.** Wenn im
  Log nach jedem Poll eine Zeile „Login OK." steht, läuft der Monitor mit
  einer *alten* Logik (pro Tick neue Session + Login). Das kostet nicht nur
  Zeit, sondern triggert bei sim24 jedes Mal Captcha (+ 2FA). Wer die
  Session-Datei (`captcha-runtime/cookies.json`) sieht, hat die alte Version.
- **Die Cookie-Datei gehört nobody außer dem Container.** Im Docker-Setup
  schreibt der Container als root mit `chmod 600` nach
  `./captcha-runtime/cookies.json`; der Host-User darf sie weder lesen noch
  löschen (das Verzeichnis gehört root). Zum Zurücksetzen:
  `docker compose run --rm --entrypoint sh sim24 -c 'rm -f /app/captcha-runtime/cookies.json'`
  und dann `docker compose restart`.
- **Eine Session-Datei ist kein Ersatz für einen Login.** sim24 verwirft die
  Session server-seitig nach ~2 h. Danach meldet sich sim24.py automatisch
  neu an (mit Captcha + 2FA) — das ist das erwartete Verhalten, kein Fehler.
- **Nicht aus `is_logged_in()` auf Session-Gültigkeit schließen.** Das Cookie
  im Cookiejar kann stale sein; für den Relogin-Pfad zählt die Seite
  (`session_is_valid()`).
- **„Kein Benutzername angegeben" im Container heißt fast immer SELinux,
  nicht "Zugangsdaten fehlen".** Die Bind-Mounts tragen ohne `:z` das
  Host-Label (`user_home_t`), der Container läuft in `container_t` → der
  Zugriff wird verweigert, sim24.py sieht eine unlesbare Datei und meldet
  fehlende Zugangsdaten (kein TTY → `input()` → EOFError). Diagnose:
  `docker compose run --rm --entrypoint sh sim24 -c 'cat /app/config.json'`
  → "Permission denied" = SELinux. Fix: `:z` in `docker-compose.yml` +
  `docker compose up -d --force-recreate`. Nach dem Ersetzen einer Datei
  auf dem Host (neue inode → neues Label) muss der Container neu erstellt
  werden.
- **Eine `.env` neben `docker-compose.yml` wirkt nicht von allein.** Compose
  benutzt sie nur für `${...}`-Substitutionen in der Compose-Datei; ohne
  passenden `environment:`-Eintrag landet kein Wert im Container.
- **Zwei Quellen mit verschiedenen Passwörtern sind kein Widerspruch mehr**,
  aber ein Hinweis: sim24.py probiert alle Paare durch, das funktionierende
  gewinnt. Wer ein veraltetes Passwort nicht mehr loswird, sollte es
  trotzdem in allen Quellen angleichen (sonst wird bei jedem Login erst
  das falsche probiert).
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

### Neu (2026-12-13, Teil 4): Login bleibt erhalten (Session statt Logon-Pflicht)

- **Vorher:** jeder Monitor-Tick (Poll-Modus: alle 30 s) bzw. jeder
  Speedtest-Trigger hat eine komplette Anmeldung gemacht – inklusive
  Captcha-Challenge und 2FA-Schritt. Live im Container-Log nachgewiesen.
- **Jetzt:** eine `Session` (Cookiejar) für die gesamte Laufzeit. Neu
  angemeldet wird nur, wenn sim24 die Session wirklich verworfen hat
  (`session_is_valid()` prüft die gerenderte Seite, nicht das Cookie).
- **Zusätzlich persistent:** die Cookies werden nach
  `<sim24.py>/captcha-runtime/cookies.json` (Docker: gemountetes Volume)
  bzw. `~/.config/sim24/cookies.json` geschrieben (`chmod 600`) und beim
  nächsten Start wieder eingelesen — der Login überlebt damit auch
  `docker compose restart`.
- **Bausteine:** `LoginKeeper` (`ensure_page()`/`login()`/`save()`),
  `session_is_valid()`, `page_is_login_page()`, `save_session_cookies()` /
  `load_session_cookies()` (eigenes JSON-Format, weil `MozillaCookieJar`
  Session-Cookies verwirft), `clear_auth_cookies()` (verhindert, dass ein
  gescheiterter Relogin als Erfolg durchgeht), `wait_for_booking(...,
  first_resp=…)` mit `logged_out`-Erkennung.
- **CLI:** `--cookie-file PFAD` / `SIM24_COOKIE_FILE`, `--no-persist-session`,
  `--force-login` (nur `status`/`book`/`login`).
- **Verifikation:** Offline-Tests gegen einen Fake-sim24 (7 Fälle: 1 Login
  für 4+ Ticks, Relogin bei Session-Verfall, Datei mit `chmod 600`, Session
  über Prozess-Neustart, gescheiterter Relogin ≠ Erfolg, Speedtest-Monitor
  mit einem Login; vorher 3 Logins für 3 Ticks) + **live** gegen sim24:
  1. Lauf mit Login (Captcha+2FA), 2. Lauf nur mit Cookie-Datei und **einem**
  GET, Container-Neustart ohne neuen Login, Neustart ohne Cookie-Datei mit
  genau einem Login.

### Neu (2026-12-13): Docker-Zugangsdaten – SELinux + `.env` + Fallback-Kette

- **Fehlerbild:** der Container startete nicht, im Log stand
  `FEHLER: Kein Benutzername angegeben.` – obwohl die Zugangsdaten in
  `config.json`, `credentials.txt` und `.env` gesetzt waren. Es waren
  drei verschiedene Ursachen.
- **SELinux (Hauptblocker):** die Bind-Mounts trugen das Host-Label
  (`user_home_t`), der Container-Prozess läuft in `container_t` → der
  Zugriff auf `config.json`/`credentials.txt`/`models/`/`captcha-runtime/`
  wurde verweigert. sim24.py meldete das als fehlende Zugangsdaten.
  Bewiesen per `docker run --security-opt label=disable` (liest) vs.
  Default (Permission denied). Fix: `:z` auf allen vier Mounts.
- **`.env` war wirkungslos:** Compose injiziert `.env`-Werte nicht
  automatisch in den Container, sie speisen nur die `${...}`-Platzhalter
  der Compose-Datei. Fix: `environment:`-Einträge für `SIM24_USER`,
  `SIM24_PASS`, `SIM24_CAPTCHA*`, `SIM24_POLL_INTERVAL`. Der bisherige
  Kommentar im Compose-File (und in `.env.example`) behauptete das
  Gegenteil – korrigiert.
- **Veraltetes Passwort:** `config.json`/`.env` enthielten ein altes
  Passwort, `credentials.txt` das gültige. Weil `load_credentials()`
  `config.json` zuerst las und daraus ein vollständiges Paar bildete,
  wurde `credentials.txt` nie ausgewertet.
- **Neue Fallback-Kette in `sim24.py`:** `credential_candidates(args)`
  sammelt alle vollständigen (user, pw)-Paare aus allen Quellen;
  `do_login(...)` probiert sie nacheinander. Das erste Paar ist exakt
  das alte Verhalten – bei einer einzigen Quelle gibt es keinen
  zusätzlichen Login-Versuch. Alle fünf Login-Aufrufstellen wurden
  umgestellt.
- **Zugangsdaten-Dateien entschärft:** das veraltete Passwort wurde in
  `config.json` und `.env` auf den verifizierten Stand gebracht,
  `config.json`/`.env`/`credentials.txt` auf `chmod 600`.
- **Doku:** neuer Abschnitt „Zugangsdaten-Auflösung" unter „Architektur /
  relevante Bausteine", neue Fallstricke-Einträge, `docker/README.md`
  um „Zugangsdaten: drei Quellen, eine Wahrheit" und einen
  Troubleshooting-Teil („Kein Benutzername angegeben", „Login
  fehlgeschlagen", „Der Monitor bucht nicht") ergänzt.
- **Verifikation:** `docker compose config` ok, Image neu gebaut,
  `docker compose run --rm sim24 python3 /app/sim24.py status -v` →
  `Login OK.` + Verbrauchs-/Buttonstatus; Monitor läuft stabil und
  pollt (`Poll: 'Buchen' = nein …`). **Keine Buchung ausgelöst** – im
  Testkonto war noch Datenvolumen vorhanden, der Button blieb inaktiv.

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

- ~~**`examples/` und `examples1/`** sind jetzt im Repo: 45 + 30 = 75 echte
  sim24-Captcha-Bilder aus dem Upstream-Repo `faultierGPT/sim24_captcha`~~
  **Korrigiert 2026-12-13:** Diese Beispieldaten gibt es weder im
  Upstream-Repo noch in diesem Checkout. Das Repo enthält stattdessen
  jetzt 162 **live gesammelte** Captchas in `examples/` + `examples2/`.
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
