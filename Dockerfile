# Dockerfile für sim24 – CLI-Tool + Dauerlauf-Monitor
#
# Bauen + starten via docker compose:
#   docker compose build
#   docker compose up -d
#
# Was rein muss:
# - Python 3.11+ (Standardbibliothek für sim24.py, also reicht das Base-Image)
# - curl + ca-certificates (Speedtest gegen Cloudflare /__down)
# - tk + tcl (optional, nur für den Captcha-tkinter-Dialog nützlich, der
#   nur bei vorhandenem $DISPLAY aufgeht – im Container also praktisch nie,
#   aber schadet nicht)
# - torch + numpy + pillow (für die lokale Captcha-OCR; CPU-Build reicht
#   und ist deutlich kleiner als der GPU-Build)
#
# Was *nicht* ins Image gehört (per Volume gemountet, siehe docker-compose.yml):
# - config.json / credentials.txt (Geheimnisse)
# - Captcha-Archiv unter /app/.captcha/ (personenbezogen, persistiert)

# Vortrainiertes Captcha-OCR-Modell (optional):
# Die Datei `models/captcha_net.pt` ist in `.gitignore` und liegt daher in
# frischen Klons nicht vor. Wir kopieren das gesamte `models/`-Verzeichnis
# ins Image: ist die Datei da, landet sie unter
# /app/models/captcha_net.pt und wird von sim24.py:_resolve_model_path()
# automatisch gefunden (Pfad 2 der Suchreihenfolge). Ist sie nicht da,
# legt Docker trotzdem ein (leeres) Zielverzeichnis an und der Build
# laeuft weiter – die OCR ist im Container dann inaktiv, bis das Modell
# per `./models`-Volume gemountet oder im Container via
# `python3 captcha_solver_cli.py train` erzeugt wird.
# pretrained.pt (Trainings-Cache) wird bewusst NICHT ins Image kopiert:
# es ist nur fuer `train` noetig, nicht fuer die Inferenz, und wuerde
# das Image ohne Mehrwert ~16 MB vergroessern.

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# System-Tools + tkinter-Support.
# - curl: Pflicht – measure_speed_mbps() ruft curl mit --max-time etc. auf.
# - ca-certificates: für HTTPS gegen service.sim24.de / speedtest-Endpunkt.
# - tcl/tk + X libs: für tkinter, falls das Captcha-Dialogfenster doch mal
#   mit X-Forwarding im Container genutzt wird.
# - libgomp1: von torch (CPU-Build) zur Laufzeit erwartet.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        tcl \
        tk \
        libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Erst die Python-Dependencies – so bleibt der Docker-Layer-Cache nutzbar,
# wenn nur sim24.py / captcha_solver/ geändert werden.
#
# Was pip hier zieht: torch (+cpu) ~192 MB, numpy, pillow, plus torch-CPU-
# Indirects (mpmath, sympy, jinja2, fsspec, …) im niedrigen einstelligen MB-
# Bereich. Insgesamt ~220 MB pro sauberem Build. Mit dem PyTorch-CPU-
# Extra-Index aus requirements.txt landet hier niemals der ~2 GB schwere
# GPU-Stack mit cuda-toolkit / nvidia-cudnn / triton – diese Datei muss
# also vor jedem `docker compose build` den unveränderten CPU-Index
# enthalten.
#
# Hinweis: ein `PIP_TIMEOUT`/`PIP_RETRIES`-ENV-Var wird von aktuellen
# pip-Versionen nicht mehr ausgewertet; wer den Build gegen eine langsame
# Leitung absichern will, kann den pip-CLI um `--timeout 120 --retries 5`
# ergaenzen (nicht voreingestellt, weil ein reiner Layer-Cache-Build diese
# Kommandozeile gar nicht erreicht).
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Dann der ganze App-Code.
COPY sim24.py /app/sim24.py
COPY captcha_solver /app/captcha_solver
COPY captcha_solver_cli.py /app/captcha_solver_cli.py
COPY config.example.json /app/config.example.json

# Vortrainiertes Captcha-OCR-Modell (optional).
# Die Datei `models/captcha_net.pt` ist in `.gitignore` und liegt daher in
# frischen Klons nicht vor. Wir kopieren das gesamte `models/`-Verzeichnis
# ins Image: ist die Datei da, landet sie unter
# /app/models/captcha_net.pt und wird von sim24.py:_resolve_model_path()
# automatisch gefunden. Ist sie nicht da, legt Docker trotzdem ein
# (leeres) Zielverzeichnis an und der Build laeuft weiter – die OCR ist
# im Container dann inaktiv, bis das Modell per `./models`-Volume
# gemountet oder im Container via
# `python3 captcha_solver_cli.py train` erzeugt wird.
COPY models/ /app/models/
# pretrained.pt (Trainings-Cache) braucht es nur fuer `train`, nicht fuer
# die Inferenz, und wuerde das Image ohne Mehrwert ~16 MB vergroessern.
# Wer es fuer Retrainings braucht, kopiert es per bind-mount nach
# /app/models/pretrained.pt.
RUN if [ -f /app/models/captcha_net.pt ]; then \
        echo "Vortrainiertes Captcha-Modell ins Image uebernommen ($(stat -c%s /app/models/captcha_net.pt) B)."; \
    else \
        echo "Hinweis: models/captcha_net.pt nicht im Build-Kontext gefunden -"; \
        echo "        Image wird OHNE vortrainiertes Modell gebaut. OCR im"; \
        echo "        Container ist dann inaktiv, bis das Modell per Volume"; \
        echo "        gemountet oder im Container trainiert wird."; \
    fi

# Token-Sanity-Check beim Build: hilft, "vergessene" Sourcedateien früh zu
# fangen. Läuft nur, wenn captcha_solver vollständig importierbar ist.
RUN python3 -c "import captcha_solver.config; print('captcha_solver ok, alphabet size =', captcha_solver.config.NUM_CLASSES)"

# Working directory: /app ist gleichzeitig das, was der systemd-Installer
# unter /opt/sim24bot/ hatte. Die Captcha-/Config-/Modell-Suchpfade in
# sim24.py sind so aufgebaut, dass beide Layouts ohne Code-Änderung
# funktionieren (siehe AGENTS.md, Abschnitt "Captcha im Service-Betrieb").

# Empfohlener Healthcheck: ein einzelner status-Run, der HTTP-Fehler als
# unhealthy meldet. Setzt gültige credentials.json voraus; falls nicht
# vorhanden, schlägt der Healthcheck fehl – das ist Absicht, sonst läuft
# der Monitor mit falschen Daten. In docker-compose.yml steht ein
# robuster Fallback, der bei fehlender Config einfach den Python-Import
# prüft.
HEALTHCHECK --interval=5m --timeout=30s --start-period=2m --retries=3 \
    CMD python3 -c "import sim24" || exit 1

# Default-Entrypoint: der Monitor (Dauerlauf). Wer ein einmaliges book /
# status haben will, überschreibt das mit
#   docker compose run --rm sim24 book --config /app/config.json
CMD ["python3", "/app/sim24.py", "monitor", "--config", "/app/config.json"]
