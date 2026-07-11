#!/usr/bin/env bash
# ----------------------------------------------------------------------------
# ACHTUNG: Dieses Installationsskript ist DEPRECATED.
#
# Der empfohlene Deploymentweg ist jetzt docker compose (siehe
# docker/README.md). Dieses Skript bleibt nur als Fallback für
# Docker-lose Hosts (z. B. ältere Linuxe, restriktive Container-Runtimes)
# im Repo und funktioniert weiterhin, wird aber nicht mehr aktiv gepflegt.
#
# Für Neuinstallationen bitte `docker compose build && docker compose up -d`
# verwenden. Der `systemd/`-Pfad wird in einer späteren Version entfernt.
# ----------------------------------------------------------------------------
set -euo pipefail

usage() {
  cat <<'EOF'
Nutzung: bash systemd/install-user-service.sh [OPTIONEN]

(DEPRECATED – bitte docker compose aus docker/README.md verwenden.)

Installiert sim24.py + das Captcha-OCR-Solver-Modul + (falls vorhanden) das
trainierte Modell nach /opt/sim24bot/ und erstellt einen systemd --user
Service in ~/.config/systemd/user/ (oder --user-dir). Optional wird der
Service direkt aktiviert/gestartet.

Der Service startet die installierten Dateien in /opt/sim24bot/ – NICHT die
Dateien im dev-repo. Das stellt sicher, dass der Service stabil laeuft, unab-
haengig vom Git-Zustand des Checkouts.

Optionen:
  --service-name NAME     Service-Name (Standard: sim24-autobook)
  --config PFAD           Pfad zur sim24 config.json (Standard: ~/.config/sim24/config.json)
  --env-file PFAD         Optionales EnvironmentFile (Standard: ~/.config/sim24/autobook.env)
  --interval SEK          Speedtest-Intervall (Standard: 20)
  --threshold MBIT        Drosselungsschwelle in Mbit/s (Standard: 1.0)
  --count N               Buchungen pro Speedtest-Trigger (Standard: 0 = bis sim24 stoppt)
  --drain-on-throttle     Kompatibilitaetsoption; dieses Verhalten ist jetzt Standard
  --delay SEK             Pause zwischen Mehrfachbuchungen (Standard: 1)
  --cooldown SEK          Pause nach erfolgreicher Buchung (Standard: 180)
  --failure-delay SEK     Kompatibilitaetsoption; Netzwerkfehler retryt der Monitor sofort
  --activate-timeout SEK  Max. Warten auf aktiven "Buchen"-Button nach Drosselung (Standard: ohne Zeitlimit)
  --refresh-delay SEK     Pause zwischen Seiten-Refreshes beim Warten (Standard: 5)
  --speedtest-url URL      Mess-URL fuer Speedtest (Standard: Cloudflare)
  --speedtest-bytes N      Bytes pro Speedtest-Messung (Standard: 2097152)
  --speedtest-seconds SEK  Timeout fuer einzelnen Speedtest (Standard: 20)
  --captcha-model PFAD     Pfad zum trainierten Captcha-Modell (sonst Auto-Erkennung)
  --no-captcha-ocr         automatisches Captcha-Lesen abschalten (nur manuell)
  --user-dir PFAD         Zielverzeichnis fuer Unit-Datei (Standard: ~/.config/systemd/user)
  --print-only            Nur Unit auf stdout ausgeben, nichts schreiben/installieren
  --enable-now            Nach dem Schreiben direkt daemon-reload + enable --now
  -h, --help              Diese Hilfe
EOF
}

SERVICE_NAME=sim24-autobook
CONFIG_PATH="$HOME/.config/sim24/config.json"
ENV_FILE="$HOME/.config/sim24/autobook.env"
INTERVAL=20
THRESHOLD=1.0
COUNT=0
DELAY=1
COOLDOWN=180
FAILURE_DELAY=30
ACTIVATE_TIMEOUT_ARG=""
REFRESH_DELAY=5
DRAIN_ON_THROTTLE_ARG=""
SPEEDTEST_URL_ARG=""
SPEEDTEST_BYTES_ARG=""
SPEEDTEST_SECONDS_ARG=""
CAPTCHA_MODEL_ARG=""
NO_CAPTCHA_OCR_ARG=""
USER_DIR="$HOME/.config/systemd/user"
PRINT_ONLY=0
ENABLE_NOW=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --service-name) SERVICE_NAME="$2"; shift 2 ;;
    --config) CONFIG_PATH="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --interval) INTERVAL="$2"; shift 2 ;;
    --threshold) THRESHOLD="$2"; shift 2 ;;
    --count) COUNT="$2"; shift 2 ;;
    --delay) DELAY="$2"; shift 2 ;;
    --cooldown) COOLDOWN="$2"; shift 2 ;;
    --failure-delay) FAILURE_DELAY="$2"; shift 2 ;;
    --activate-timeout) ACTIVATE_TIMEOUT_ARG=" --activate-timeout $2"; shift 2 ;;
    --refresh-delay) REFRESH_DELAY="$2"; shift 2 ;;
    --drain-on-throttle)
      DRAIN_ON_THROTTLE_ARG=" --drain-on-throttle"
      shift
      ;;
    --speedtest-url) SPEEDTEST_URL_ARG=" --speedtest-url $2"; shift 2 ;;
    --speedtest-bytes) SPEEDTEST_BYTES_ARG=" --speedtest-bytes $2"; shift 2 ;;
    --speedtest-seconds) SPEEDTEST_SECONDS_ARG=" --speedtest-seconds $2"; shift 2 ;;
    --captcha-model) CAPTCHA_MODEL_ARG=" --captcha-model $2"; shift 2 ;;
    --no-captcha-ocr) NO_CAPTCHA_OCR_ARG=" --no-captcha-ocr"; shift ;;
    --user-dir) USER_DIR="$2"; shift 2 ;;
    --print-only) PRINT_ONLY=1; shift ;;
    --enable-now) ENABLE_NOW=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Unbekannte Option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || true)}"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "python3 nicht gefunden." >&2
  exit 1
fi

INSTALL_DIR="/opt/sim24bot"
SCRIPT_SRC="$REPO_DIR/sim24.py"
SCRIPT_DST="$INSTALL_DIR/sim24.py"
SOLVER_SRC="$REPO_DIR/captcha_solver"
SOLVER_DST="$INSTALL_DIR/captcha_solver"
MODELS_SRC="$REPO_DIR/models"
MODELS_DST="$INSTALL_DIR/models"

# ---- Captcha-OCR-Abhaengigkeiten erkennen (torch + Modell) -----------------
# Die OCR ist optional: fehlt etwas, faellt der Monitor auf die manuelle
# Captcha-Eingabe (Antwortdatei/Env) zurueck – kein harter Fehler.
if [[ -z "$NO_CAPTCHA_OCR_ARG" ]]; then
  if [[ -z "$CAPTCHA_MODEL_ARG" ]]; then
    # 1) Modell im dev-repo?
    if [[ -f "$MODELS_SRC/captcha_net.pt" ]]; then
      CAPTCHA_MODEL_ARG=" --captcha-model $INSTALL_DIR/models/captcha_net.pt"
      echo "Captcha-OCR: trainiertes Modell gefunden: $MODELS_SRC/captcha_net.pt"
    # 2) Schon im Installer-Ziel?
    elif [[ -f "$MODELS_DST/captcha_net.pt" ]]; then
      CAPTCHA_MODEL_ARG=" --captcha-model $MODELS_DST/captcha_net.pt"
      echo "Captcha-OCR: trainiertes Modell gefunden: $MODELS_DST/captcha_net.pt"
    else
      echo "Hinweis: kein trainiertes Captcha-Modell gefunden -> Captcha-OCR inaktiv" >&2
      echo "         (manuelle Eingabe noetig). Training: $PYTHON_BIN $REPO_DIR/captcha_solver_cli.py train" >&2
    fi
  fi
  if ! "$PYTHON_BIN" -c "import torch, numpy, PIL" >/dev/null 2>&1; then
    echo "Hinweis: torch/numpy/PIL fehlen fuer $PYTHON_BIN -> Captcha-OCR inaktiv." >&2
    echo "         Installieren: $PYTHON_BIN -m pip install torch numpy pillow" >&2
  fi
fi

UNIT_PATH="$USER_DIR/$SERVICE_NAME.service"

if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
if [[ -z "${DBUS_SESSION_BUS_ADDRESS:-}" && -S "$XDG_RUNTIME_DIR/bus" ]]; then
  export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
fi

can_systemctl_user() {
  systemctl --user show-environment >/dev/null 2>&1
}

render_unit() {
  cat <<EOF
[Unit]
Description=sim24 automatische Nachbuchung bei erkannter Drosselung
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-$ENV_FILE
ExecStart=$PYTHON_BIN $SCRIPT_DST monitor --config $CONFIG_PATH --interval $INTERVAL --speed-threshold $THRESHOLD$ACTIVATE_TIMEOUT_ARG --refresh-delay $REFRESH_DELAY --count $COUNT --delay $DELAY --cooldown $COOLDOWN --failure-delay $FAILURE_DELAY$DRAIN_ON_THROTTLE_ARG$SPEEDTEST_URL_ARG$SPEEDTEST_BYTES_ARG$SPEEDTEST_SECONDS_ARG$CAPTCHA_MODEL_ARG$NO_CAPTCHA_OCR_ARG
Restart=always
RestartSec=15
TimeoutStopSec=300
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=default.target
EOF
}

if [[ "$PRINT_ONLY" -eq 1 ]]; then
  render_unit
  exit 0
fi

# ---- 1) Installationsverzeichnis vorbereiten -------------------------------
if [[ ! -d "$INSTALL_DIR" ]]; then
  if [[ -w /opt ]]; then
    mkdir -p "$INSTALL_DIR"
    echo "Verzeichnis erstellt: $INSTALL_DIR"
  else
    echo "FEHLER: $INSTALL_DIR kann nicht angelegt werden (kein Schreibzugriff auf /opt)." >&2
    echo "Loesung: als root einmalig 'mkdir -p $INSTALL_DIR && chown $USER:$USER $INSTALL_DIR' ausfuehren." >&2
    exit 1
  fi
fi

# ---- 2) sim24.py nach /opt/sim24bot/ kopieren ------------------------------
cp "$SCRIPT_SRC" "$SCRIPT_DST"
echo "Script installiert: $SCRIPT_DST"

# ---- 3) captcha_solver/-Modul mitkopieren (fuer die PyTorch-OCR) ------------
if [[ -d "$SOLVER_SRC" ]]; then
  rm -rf "$SOLVER_DST"
  cp -R "$SOLVER_SRC" "$SOLVER_DST"
  echo "Captcha-Solver installiert: $SOLVER_DST"
else
  echo "FEHLER: captcha_solver/-Modul nicht gefunden ($SOLVER_SRC)." >&2
  echo "       sim24.py braucht es fuer die lokale Captcha-OCR." >&2
  exit 1
fi

# ---- 4) Trainiertes Modell mitkopieren, falls vorhanden --------------------
if [[ -d "$MODELS_SRC" ]]; then
  mkdir -p "$MODELS_DST"
  # Nur captcha_net.pt (nicht pretrained.pt / train.log) kopieren.
  if [[ -f "$MODELS_SRC/captcha_net.pt" ]]; then
    cp "$MODELS_SRC/captcha_net.pt" "$MODELS_DST/captcha_net.pt"
    echo "Captcha-Modell installiert: $MODELS_DST/captcha_net.pt"
  fi
fi

# ---- 5) systemd Unit schreiben ---------------------------------------------
mkdir -p "$USER_DIR"
render_unit > "$UNIT_PATH"
echo "Unit geschrieben: $UNIT_PATH"

if can_systemctl_user; then
  systemctl --user daemon-reload
  echo "systemd --user neu geladen."
else
  echo "Hinweis: systemctl --user ist in dieser Shell gerade nicht erreichbar;" >&2
  echo "         daemon-reload/start bitte in einer Login-Session oder mit gesetztem" >&2
  echo "         XDG_RUNTIME_DIR/DBUS_SESSION_BUS_ADDRESS ausfuehren." >&2
fi

if [[ "$ENABLE_NOW" -eq 1 ]]; then
  if can_systemctl_user; then
    systemctl --user enable --now "$SERVICE_NAME.service"
    echo "Service aktiviert und gestartet: $SERVICE_NAME.service"
  else
    echo "Service-Datei wurde geschrieben, aber enable --now war hier nicht moeglich." >&2
    echo "Bitte spaeter manuell ausfuehren:" >&2
    echo "  systemctl --user enable --now $SERVICE_NAME.service" >&2
    exit 1
  fi
else
  echo "Zum Aktivieren/Starten:"
  echo "  systemctl --user enable --now $SERVICE_NAME.service"
fi
