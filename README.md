# sim24 – Datenvolumen automatisch nachbuchen

Schlankes Kommandozeilen-Tool, das bei **sim24-Unlimited-Tarifen** das kostenlose
Nachbuchen von 2-GB-Highspeed-Paketen per HTTP erledigt – **ohne Browser**.
Statt sich durch langsam ladende Seiten zu klicken (Login → „Datenvolumen
nachbuchen" → „Buchen" → „Aktivieren"), feuert das Tool genau die HTTP-Requests
ab, die der Browser im Hintergrund sendet. Ein eventuelles **Captcha wird –
wenn das trainierte PyTorch-Modell vorhanden ist – automatisch gelesen** (lokal,
ohne Cloud-Dienst); falls nicht, fragt das Tool wie bisher manuell nach.

Funktioniert auf **Linux** und **Android (Termux)**. Der Kern braucht **keine
Pip-Pakete** – nur Python 3 (Standardbibliothek). Das automatische Captcha-Lesen
nutzt zusätzlich `torch` + `numpy` + `pillow` und ein lokal trainiertes Modell
(siehe „Captcha").

---

## Schnellstart

```bash
# 1. Zugangsdaten hinterlegen (eine der Varianten, siehe unten)
echo 'DEIN_BENUTZERNAME:DEIN_PASSWORT' > credentials.txt
chmod 600 credentials.txt

# 2. Stand ansehen
python3 sim24.py status

# 3. 2 GB nachbuchen
python3 sim24.py book
```

Beispielausgabe `status`:

```
Datenstatus: 54,21 GB von 56,00 GB ...
Nachbuchen moeglich: JA
```

---

## Befehle

| Befehl                     | Wirkung                                            |
|----------------------------|----------------------------------------------------|
| `python3 sim24.py status`  | Datenverbrauch zeigen + ob Nachbuchen möglich ist  |
| `python3 sim24.py book`    | 2 GB nachbuchen (kompletter Flow)                  |
| `python3 sim24.py login`   | Nur den Login testen                               |
| `python3 sim24.py monitor` | Datengeschwindigkeit messen und bei Drosselung automatisch nachbuchen |
| `python3 sim24.py totp`   | Aktuellen 2FA-Code ausgeben (prüft, ob das Secret stimmt) |

Optionen:

| Option                | Bedeutung                                              |
|-----------------------|-------------------------------------------------------|
| `-v`, `--verbose`     | Ausführliche Ausgabe (jeder Request)                  |
| `-u`, `--user`        | Benutzername direkt angeben                           |
| `-p`, `--password`    | Passwort direkt angeben                               |
| `-c`, `--config PFAD` | Eigene Zugangsdaten-Datei                             |
| `--totp-secret BASE32` | 2FA-Secret für die Authentifizierungs-App             |
| `--cookie-file PFAD` | Datei für die gespeicherte Session (siehe „Login behalten") |
| `--no-persist-session` | Session nicht auf Platte speichern (nur im laufenden Prozess) |
| `--force-login` | `status`/`book`/`login`: immer neu anmelden statt eine gespeicherte Session zu verwenden |
| `--dump VERZ`         | Alle Server-Antworten in `VERZ/` speichern (Diagnose) |
| `--insecure`          | TLS-Prüfung abschalten (nur Notfall)                  |
| `--retries N`         | Wiederholungen bei Netzfehlern (Standard 2)           |
| `-n`, `--count N`     | Buchungen pro Durchlauf/Trigger. `book`: Standard 1. `monitor`: Standard 0 = nach Drosselung buchen, bis sim24 stoppt. Positive Werte begrenzen pro Speedtest-Trigger (Limit 200)|
| `--drain-on-throttle` | `monitor`: Kompatibilitätsoption; mehrfaches Buchen nach einer Drosselungsmessung ist jetzt Standard. Für nur ein Paket `--count 1` setzen |
| `--delay S`           | Pause zwischen Mehrfachbuchungen in Sek. (Standard 1.0)|
| `--interval S`        | Speedtest-Intervall für `monitor` in Sek. (Standard 20)|
| `--speed-threshold M` | Drosselungsschwelle in Mbit/s; gemessene Rate darunter = gedrosselt (Standard 1.0)|
| `--speedtest-url U`   | Mess-Endpunkt für den Speedtest (Standard: Cloudflare) |
| `--speedtest-bytes N` | Bytes pro Messung (Standard 2097152)|
| `--speedtest-seconds S`| max. Dauer einer einzelnen Messung in Sek. (Standard 20)|
| `--activate-timeout S`| `monitor`: max. Sek., die nach Drosselung auf den aktiven „Buchen"-Button gewartet wird (Standard ohne Zeitlimit, 0 = nicht warten)|
| `--refresh-delay S`   | `monitor`: Pause zwischen den Seiten-Refreshes beim Warten auf „Buchen" (Standard 5)|
| `--failure-delay S`   | Pause nach Fehlern/Verbindungsproblemen im `monitor` (30)|
| `--cooldown S`        | Pause nach erfolgreicher Auto-Buchung im `monitor` (180)|

### Mehrfachbuchung

Mehrere 2-GB-Pakete in einem Durchlauf buchen (Login erfolgt nur einmal, pro
Buchung wird ein frisches Token geholt):

```bash
python3 sim24.py book -n 3          # bucht 3× hintereinander (= 6 GB)
python3 sim24.py book -n 3 --delay 0   # ohne Pause dazwischen
python3 sim24.py book -n 0          # bucht, bis sim24 kein Nachbuchen mehr zulässt
python3 sim24.py monitor               # bei Drosselung warten, dann buchen bis Schluss
python3 sim24.py monitor --count 1     # nur 1 Paket pro Speedtest-Trigger
```

Sobald sim24 kein weiteres Nachbuchen mehr zulässt, stoppt die Schleife und gibt
aus, wie viele Buchungen erfolgreich waren (z. B. `==> 2/3 Buchung(en)
erfolgreich.`). Verlangt ein Durchlauf ein Captcha, wird es – falls das
PyTorch-Solver-Modell verfügbar ist – automatisch gelesen, sonst manuell
abgefragt (siehe „Captcha").

**Wann ist Nachbuchen möglich?** Der „Buchen"-Button ist nur aktiv, solange Du
gedrosselt bist (Verbrauch ≥ verfügbares Volumen). Hast Du nach einer Buchung
wieder freies Volumen, ist der Button deaktiviert – `status` zeigt dann
*„Nachbuchen möglich: nein (Button deaktiviert)"* und `book` bricht ohne Buchung
ab. Mehrere Buchungen am Stück lohnen daher vor allem, wenn Du deutlich über dem
Limit liegst (dann bleibt der Button nach jedem 2-GB-Paket aktiv, bis das
Volumen wieder reicht).

---

## Zugangsdaten

Das Tool sucht in dieser Reihenfolge:

1. `--user` / `--password`
2. Umgebungsvariablen `SIM24_USER` / `SIM24_PASS`
3. Datei (zuerst gefunden gewinnt):
   - `./config.json`       → `{"user": "...", "password": "..."}`
   - `./credentials.txt`   → Format `benutzer:passwort` (eine Zeile)
   - `~/.config/sim24/config.json`
   - `~/.config/sim24/credentials.txt`
4. Interaktive Abfrage (Passwort wird verdeckt eingegeben)

> **Mehrere Quellen:** Liegen die Zugangsdaten in mehreren Dateien vor und
> widersprechen sich (z.B. altes Passwort in `config.json`, neues in
> `credentials.txt`), probiert das Tool **alle** vollständigen Paare
> nacheinander durch – das erste funktionierende gewinnt. Bei genau einer
> Quelle ändert sich nichts (kein zusätzlicher Login-Versuch).

> **Sicherheit:** Die Datei liegt im Klartext auf dem Gerät. Schütze sie mit
> `chmod 600 credentials.txt` und lege sie nicht in eine Cloud/ein Git-Repo.
> Das Passwort wird vom Tool **nie** ausgegeben oder geloggt.

`credentials.txt` (Passwort darf Doppelpunkte enthalten – getrennt wird nur am
ersten `:`):

```
maxmustermann:meinGeheimesPasswort
```

---

## Login behalten (Session)

Ein Login bei sim24 ist „teuer": sim24 zeigt bei jedem Anmeldeversuch
zusätzlich ein **Captcha** und (wenn 2FA aktiv ist) einen zeitbasierten Code.
Deshalb meldet sich das Tool **nicht** bei jedem Lauf erneut an:

* **Im laufenden Monitor** bleibt die Anmeldung (Cookie-Sitzung) über alle
  Poll-Ticks und Speedtest-Trigger hinweg bestehen. Neu angemeldet wird nur,
  wenn sim24 die Sitzung tatsächlich verworfen hat – erkennbar daran, dass
  die Seite wieder das Login-Formular zeigt. Ein abgelaufener Login kostet
  also **einen** Login, nicht einen pro Tick.
* **Über einen Neustart hinweg** (Container/Prozess neu starten) bleibt die
  Sitzung ebenfalls erhalten: die Cookies werden in einer Datei abgelegt und
  beim nächsten Start wieder eingelesen. Standardpfad:
  * im Docker-Setup `./captcha-runtime/cookies.json` (auf dem Host, im
    gemounteten Volume – überlebt `docker compose restart`),
  * sonst `~/.config/sim24/cookies.json`.

Die Datei enthält gültige Sitzungs-Token und wird mit `chmod 600` angelegt –
sie gehört **nicht** ins Git-Repo (im Docker-Setup ist `captcha-runtime/`
bereit ausgeschlossen).

Die Sitzung ist nur so lange gültig, wie sim24 sie auf dem Server vorhält
(ca. 2 Stunden). Danach meldet sich das Tool automatisch wieder an – mit
Captcha und 2FA, aber **einmal**, nicht bei jedem Poll.

```bash
# Session-Datei explizit woanders ablegen
python3 sim24.py monitor --cookie-file /pfad/cookies.json

# Session nur im laufenden Prozess halten (nichts auf Platte)
python3 sim24.py monitor --no-persist-session

# Diagnose: wirklich neu anmelden (Captcha + 2FA), statt die Session zu verwenden
python3 sim24.py status --force-login
```

---

## 2FA (Authentifizierungs-App)

Hat sim24 bei dir den zweiten Faktor aktiv, fragt der Login zusätzlich einen
zeitbasierten Code (6 Stellen, 30-Sekunden-Takt) ab. Das Tool rechnet ihn
selbst – im Docker-Container gibt es ja kein TTY zum Handeingeben.

**Das Secret bekommst du bei der 2FA-Aktivierung im sim24-Portal** (dort
steht ein „Schlüssel"/„Secret", das du in deine Auth-App einträgst). Es ist
ein Base32-String, z.B. `JBSWY3DPEHPK3PXP`.

**Wo du es einträgst** (Reihenfolge der Auflösung):

1. `config.json` – praktischste Variante, wirkt für Host **und** Container:

   ```json
   {
     "user": "maxmustermann",
     "password": "meinGeheimesPasswort",
     "totp_secret": "JBSWY3DPEHPK3PXP"
   }
   ```

   Alternativ als Objekt mit Zusatz-Optionen:
   `"totp": {"secret": "JBSWY3DPEHPK3PXP", "digits": 6, "period": 30}`

2. Umgebungsvariable `SIM24_TOTP_SECRET=JBSWY3DPEHPK3PXP`
   (im Docker-Setup: in die `.env` neben `docker-compose.yml` – dort wird es
   per `${SIM24_TOTP_SECRET}` in den Container durchgereicht)

3. `credentials.txt` – als eigene Zeile:

   ```
   maxmustermann:meinGeheimesPasswort
   totp: JBSWY3DPEHPK3PXP
   ```

4. Beim Aufruf: `--totp-secret JBSWY3DPEHPK3PXP`

**Prüfen, ob das Secret passt:**

```bash
python3 sim24.py totp
# -> 2FA-Code: 123456   (noch 18s gueltig)
```

Vergleich das mit dem Code in deiner Auth-App: gleicher Code = Secret stimmt.
(Innerhalb von 1–2 Sekunden kann der Code schon der nächste sein.)

Das Secret wird **nie** ausgegeben oder geloggt – der `totp`-Befehl gibt nur
den errechneten Code aus.

**Wie sim24 den Code abfragt:** sim24 zeigt nach dem Passwort ein
zweites Formular („Code aus der Authentifizierungs-App") mit sechs
Eingabefeldern. Das Tool trägt den errechneten Code dort ein und
schickt ihn ab. Im Log steht:

```
2FA-Schritt erkannt (Feld 'totpCode') – sende TOTP-Code ...
Login OK.
```

Sollte sim24 den Code einmal ablehnen, holt das Tool automatisch einen
neuen (bis zu 3× pro Login).

> **Falls der Login trotzdem scheitert:** Die Uhrzeit muss stimmen. Im
> Container prüfen mit `docker compose run --rm sim24 date`. Läuft die
> Rechneruhr daneben, ist der errechnete Code falsch.

---

## Captcha

Manchmal verlangt sim24 ein Captcha (Buchstaben/Zahlen) – beim Login und/oder im
„Aktivieren"-Dialog. Das Tool erkennt das automatisch, lädt das Bild und löst es
in dieser Reihenfolge:

0. **Automatisch per PyTorch-CRNN (Standard, lokal):** Das Tool nutzt ein
   CRNN+CTC-Modell (200×50 px, 5-stellig alphanumerisch). Das Bild wird vom
   Solver in einer Temp-Datei vorverarbeitet (farbinvariante Foreground-Map,
   Standardisierung) und mit Greedy-CTC-Decoding gelesen; das Ergebnis kommt
   mit einer **Confidence** (Produkt der Per-Char-Softmax-Wahrscheinlichkeiten).
   Liegt die Confidence unter `SIM24_CAPTCHA_MIN_CONF` (Standard 0.30), wird der
   Guess verworfen und der Buchungs-/Login-/Monitor-Loop holt ein **frisches
   Captcha und versucht es erneut** (bis zu 5×). Kein Cloud-Dienst, keine
   API-Kosten, das Bild verlässt den Rechner nicht.

   > **Wichtig (2026-12-13):** sim24 liefert heute Captchas in einem
   > **anderen Stil** als das Upstream-Modell erwartet (mehrfarbige Zeichen,
   > andere Schrift) – mit dem Originalmodell lag die Trefferquote nur bei
   > ~4 % (ganzer Code) bzw. ~44 % (einzelne Zeichen). `examples/` und
   > `examples2/` enthalten deshalb **162 aktuelle Captchas** (live von
   > sim24 geholt und von Hand beschriftet); das mitgelieferte
   > `models/captcha_net.pt` ist genau darauf trainiert und kommt auf
   > **~95 %** (Gesamtmenge) bzw. **~75 %** (held-out). Weitere Beispiele
   > verbessern die Trefferquote weiter.
1. **Interaktiv (Terminal):** Findet der Solver nichts (oder ist die OCR aus),
   wird das Bild als `sim24_captcha.png` gespeichert und – falls möglich –
   automatisch geöffnet (tkinter-Dialog bei Display, sonst `xdg-open`/
   `termux-open`). Du tippst den Code ein.
2. **Ohne Terminal / automatisiert:** Lösung per `SIM24_CAPTCHA=ABC123` vorgeben,
   oder den Code in die Datei `sim24_captcha.txt` schreiben (das Tool wartet bis
   zu 300 s darauf, die Session bleibt offen).

**Captcha-OCR einrichten** (einmalig, dauert ca. 10–30 min Pretraining auf CPU,
auf GPU Sekunden):

```bash
# 1. Dependencies (CPU-Build reicht; fuer GPU siehe captcha_solver_cli.py -h)
python3 -m pip install torch numpy pillow

# 2. Modell trainieren (legt models/captcha_net.pt an)
python3 captcha_solver_cli.py train
# Mit den mitgelieferten Live-Beispielen (examples/ + examples2/):
python3 captcha_solver_cli.py train --data examples examples2
# Mehr Beispiele verbessern die Genauigkeit: Bilder nach examples/ oder
# examples2/ kopieren, Filename = Loesung, dann erneut trainieren.
```

> Der Trainingslauf braucht torch – im Docker-Image ist das vorhanden:
> `docker compose run --rm sim24 python3 /app/captcha_solver_cli.py train --data examples examples2`

**Modell-Pfade (Suchreihenfolge):**

1. `SIM24_CAPTCHA_MODEL` / `--captcha-model PFAD` (immer explizit)
2. `models/captcha_net.pt` neben `sim24.py` (dev-repo)
3. `/opt/sim24bot/models/captcha_net.pt` (Installer-Ziel)
4. `~/.config/sim24/models/captcha_net.pt`

Fehlt torch/numpy oder das Modell, meldet das Tool das einmal und fällt
automatisch auf die manuelle Eingabe zurück – es bricht **nicht** ab.

**OCR-Optionen:**

| Schalter / Env                          | Wirkung                                              |
|-----------------------------------------|------------------------------------------------------|
| `--no-captcha-ocr` / `SIM24_CAPTCHA_OCR=0` | OCR aus, direkt manuelle Eingabe                |
| `--captcha-model PFAD` / `SIM24_CAPTCHA_MODEL` | expliziter Pfad zum trainierten Modell       |
| `--captcha-min-conf F` / `SIM24_CAPTCHA_MIN_CONF` | minimale Modell-Confidence (Standard 0.30) |
| `SIM24_CAPTCHA_OCR_ATTEMPTS`            | Captcha-Versuche pro Aktion (Standard 5)             |

---

## Android / Termux

```bash
pkg update && pkg install python -y
# optional, damit das Captcha-Bild automatisch aufgeht:
pkg install termux-api -y      # + Termux:API-App aus F-Droid

# Tool + Zugangsdaten in ein Verzeichnis legen, dann:
python3 sim24.py book
```

Das Tool kommt mit der reinen Standardbibliothek aus – kein `pip install` nötig.

---

## Automatisierung (optional)

### Dauerhaft im Hintergrund mit systemd überwachen

Der Daemon-Modus `monitor` **misst alle 20 Sekunden die echte
Download-Geschwindigkeit** (kleiner Download von einem Cloudflare-Mess-Endpunkt).
Liegt die gemessene Rate unter der Schwelle (`--speed-threshold`, Standard
1,0 Mbit/s), gilt die Leitung als gedrosselt: Der Monitor meldet sich dann bei
sim24 an, wartet bei Bedarf auf den aktiven „Buchen"-Button und bucht
standardmäßig so lange 2-GB-Pakete, bis sim24 kein Nachbuchen mehr anbietet.
Danach wartet er `--cooldown` Sekunden und misst weiter. Erst wenn ein späterer
Speedtest wieder Drosselung erkennt, startet der nächste Nachbuch-Trigger.

Wenn Du bewusst nur ein Paket pro erkannter Drosselung buchen willst, setze
`--count 1`. `--drain-on-throttle` bleibt als Kompatibilitätsoption für ältere
Aufrufe erhalten, ist für das Standardverhalten aber nicht mehr nötig.

**„Buchen" noch nicht aktiv?** sim24 schaltet den Button nach der Drosselung
manchmal erst verzögert frei (der Server aktualisiert das Volumen langsamer, als
die Datenbremse greift). Statt sofort aufzugeben **lädt der Monitor die Seite
wiederholt neu, bis „Buchen" aktiv ist** – standardmäßig ohne Zeitlimit und alle
`--refresh-delay` Sekunden. Mit `--activate-timeout S` kannst Du ein festes
Zeitbudget setzen; wird der Button in dieser Zeit nicht aktiv, geht es zur
nächsten Messung.

Solange die Leitung schnell ist, wird **nur gemessen** – es erfolgt also kein
Login pro Zyklus. Jede abgeschlossene Speedtest-Runde schreibt einen Eintrag ins
Journal; `--verbose` ist nur für zusätzliche HTTP-Details nötig.

> **Doppelte Absicherung:** Auch wenn die Messung mal danebenliegt, bucht der
> Monitor nur, wenn sim24 den „Buchen"-Button tatsächlich aktiv anbietet – ein
> Messausreißer löst also keine Fehlbuchung aus.

Beispiel direkt im Terminal:

```bash
python3 sim24.py monitor                          # Standard: alle 20 s, Schwelle 1,0 Mbit/s
python3 sim24.py monitor --interval 20 --speed-threshold 2.0
```

Für den Dauerbetrieb wird **docker compose** empfohlen (Linux-Server, NAS,
Synology, Raspberry Pi …). Der alte **systemd --user**-Installer im Repo
bleibt als Fallback für Docker-lose Hosts, ist aber nicht mehr der
primäre Pfad.

**Schnellstart mit docker compose:**

```bash
# 1. Repo klonen
git clone <repo-url> sim24 && cd sim24

# 2. Zugangsdaten vorbereiten (eine der drei Varianten)
echo 'maxmustermann:meinGeheimesPasswort' > credentials.txt
chmod 600 credentials.txt
# oder: cp .env.example .env und SIM24_USER/SIM24_PASS setzen
# oder: cp config.example.json config.json und ausfüllen

# 3. (Optional) Captcha-OCR-Modell trainieren
docker compose run --rm sim24 python3 captcha_solver_cli.py train
# -> landet in ./models/captcha_net.pt und wird gemountet.

# 4. Bauen + starten
docker compose build
docker compose up -d
docker compose logs -f
```

Mehr Details, Volume-Belegung, häufige Befehle und Migration vom alten
systemd-Setup stehen in [`docker/README.md`](docker/README.md).

**Fallback: systemd --user (DEPRECATED).** Wer den alten Installer noch
nutzen will (z. B. auf einem Docker-losen Linux):

```bash
# 1. Optional: Umgebungsdatei für Captcha/Overrides anlegen
mkdir -p ~/.config/sim24
cp systemd/sim24-autobook.env.example ~/.config/sim24/autobook.env
chmod 600 ~/.config/sim24/autobook.env

# 2. Service-Datei für dieses Checkout erzeugen
bash systemd/install-user-service.sh --interval 20 --threshold 1.0

# 3. Starten und beim Login automatisch aktivieren
systemctl --user enable --now sim24-autobook.service

# 4. Logs ansehen
journalctl --user -u sim24-autobook.service -f
```

Der Installer schreibt die Unit standardmäßig nach
`~/.config/systemd/user/sim24-autobook.service` und setzt `ExecStart` auf dieses
Checkout. Mit `--print-only` kannst Du sie erst nur anzeigen lassen, mit
`--enable-now` direkt schreiben, reloaden und starten.

Wenn Du den Service noch mit einer älteren Version installiert hast, in der die
Unit `--count 1` oder ein festes `--activate-timeout 120` enthielt, schreibe die
Unit einmal neu und starte sie neu:

```bash
bash systemd/install-user-service.sh --interval 20 --threshold 1.0 --enable-now
```

Wichtige Hinweise (gelten für beide Deployments):

- Ohne gespeicherte Zugangsdaten (`config.json`, `credentials.txt` oder Env) ist
  `monitor` nicht sinnvoll, weil ein Service nicht interaktiv nachfragen kann.
- Bei aktivem Captcha liest der Hintergrundlauf den Code automatisch per OCR,
  sofern `torch`+`numpy`+`pillow` und ein trainiertes Modell vorhanden sind.
  Der Installer erkennt das und trägt ggf. `--captcha-model <Pfad>` in die Unit
  ein. Fehlt die OCR, braucht der Service weiterhin eine manuelle Quelle wie
  `SIM24_CAPTCHA` oder `sim24_captcha.txt`; sonst protokolliert der Monitor
  den Fehlschlag und versucht es später erneut.
- Jede Messung verbraucht etwas Highspeed-Volumen (auf schneller Leitung grob
  0,2–1,5 MB, je nach Tempo; gedrosselt nur wenige KB). Wer sparen will, erhöht
  `--interval` oder senkt `--speedtest-bytes`.
- Der Mess-Endpunkt (Cloudflare) muss erreichbar sein. Bei Drosselung ist er nur
  langsam, aber erreichbar. Wenn die Messung **komplett scheitert** (0 Byte,
  DNS/Connect-Fehler, hängender curl), behandelt der Monitor das wie eine
  Drosselung und versucht zu buchen – auf einer gedrosselten Leitung kann der
  CDN-Endpoint unerreichbar werden, und genau dann ist Nachbuchen der richtige
  Move. Wenn der Login/die Buchung scheitert, geht es regulär in den
  `--failure-delay` und der Monitor misst beim nächsten Zyklus neu. Eigenen
  Endpunkt notfalls via `--speedtest-url` setzen.
- Wenn Du lieber zeitgesteuert statt dauerhaft prüfen willst, bleibt Cron/Tasker
  weiter möglich; `monitor` ist nur die zuverlässigere „immer-an"-Variante.

Auf Android lässt sich das weiterhin mit **Termux:Boot** oder der
Tasker-Integration zeitgesteuert starten.

---

## Wie es funktioniert

sim24 betreibt eine Symfony-Servicewelt unter `https://service.sim24.de`. Der
Browser macht beim Nachbuchen Folgendes, das dieses Tool 1:1 nachbildet:

1. `GET /` → CSRF-Token + Session-Cookie (`_SID`), Login per
   `POST /public/login_check` (Felder `UserLoginType[alias|password|_token]`).
   Erfolg = Cookie `sw_TKN` wird gesetzt.
2. `GET /mytariff/invoice/showGprsDataUsage` → enthält das Formular
   `ChangeServiceType` (Felder `serviceCode`, `footNote`, `_token`).
3. **„Buchen"** = AJAX `POST /mytariff/invoice/getChangeServiceInfo`
   (Formulardaten + `currentSitePathname`) → liefert den Bestätigungsdialog
   (mit frischem Token, ggf. Captcha).
4. **„Aktivieren"** = AJAX `POST /mytariff/invoice/changeService` → bucht.
   Antwort z. B. *„Dein Auftrag ist in Bearbeitung"*; die 2 GB erscheinen kurz
   darauf im Kontingent.

Das Tool parst die Formulare/Buttons **zur Laufzeit** aus dem HTML, hängt also
nicht an fest verdrahteten Tokens und übersteht kleinere Seitenänderungen.

---

## Exit-Codes

| Code | Bedeutung                                   |
|------|---------------------------------------------|
| 0    | Erfolg                                       |
| 1    | Allgemeiner Fehler (z. B. Login, Netzwerk)  |
| 2    | „Buchen" nicht gefunden (Nachbuchen nicht möglich?) |
| 3    | „Aktivieren"-Dialog nicht gefunden          |
| 4    | „Aktivieren" fehlgeschlagen                 |

Bei unerwarteten Seitenänderungen hilft `--dump out/` – damit werden alle
Antworten gespeichert und lassen sich analysieren.
