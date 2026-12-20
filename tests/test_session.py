#!/usr/bin/env python3
"""Regressionstests fuer den Login-Erhalt (sim24.py).

Getestet wird gegen einen kleinen Fake-sim24-Server (`fake_sim24.py`), der
Captcha/2FA nicht braucht. Der Monitor wird als **Subprozess** gestartet
(damit wirklich ein Prozess-Neustart simuliert werden kann) und per
`terminate()` beendet.

Aufruf (kein pytest noetig – nur Standardbibliothek):

    python3 tests/test_session.py

Voraussetzung: `sim24.py` liegt eine Ebene ueber diesem Verzeichnis.
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from fake_sim24 import FakeSim24                      # noqa: E402

# Der Monitor laeuft im Subprozess gegen den Fake-Server.
RUNNER = """
import sys
sys.path.insert(0, {root!r})
import sim24
base = sys.argv[1]
sim24.BASE = base
sim24.LOGIN_PAGE = base + "/"
sim24.LOGIN_CHECK = base + "/public/login_check"
sim24.GPRS_PAGE = base + "/mytariff/invoice/showGprsDataUsage"
sys.exit(sim24.main({argv!r}))
"""


def write_runner(folder, argv):
    """Schreibt ein kleines Startskript fuer den Monitor-Subprozess."""
    path = os.path.join(folder, "runner.py")
    with open(path, "w") as fh:
        fh.write(textwrap.dedent(RUNNER).format(root=ROOT, argv=argv))
    return path


def start_monitor(sim, cookie_file, folder, mode="button-poll", extra=()):
    argv = ["monitor", "--mode", mode, "--poll-interval", "0.5",
            "--user", "alice", "--password", "s3cret",
            "--cookie-file", cookie_file]
    argv += list(extra)
    runner = write_runner(folder, argv)
    log = open(os.path.join(folder, "monitor.log"), "w")
    return subprocess.Popen([sys.executable, runner, sim.base],
                            stdout=log, stderr=subprocess.STDOUT)


def stop_monitor(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


# --------------------------------------------------------------------------- #
#  Tests
# --------------------------------------------------------------------------- #
def test_session_is_reused():
    """Ein Login fuer viele Poll-Ticks (nicht einer pro Tick)."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        p = start_monitor(sim, os.path.join(td, "cookies.json"), td)
        time.sleep(2.5)
        stop_monitor(p)
        assert sim.login_attempts == 1, f"Logins: {sim.login_attempts}"
        assert sim.gprs_calls >= 3, f"GPRS-Aufrufe: {sim.gprs_calls}"
        print(f"  OK: 1 Login fuer {sim.gprs_calls} Poll-Ticks")
    sim.stop()


def test_relogin_after_server_drops_session():
    """Server verwirft die Session -> genau ein Relogin."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        p = start_monitor(sim, os.path.join(td, "cookies.json"), td)
        time.sleep(1.5)
        assert sim.login_attempts == 1, sim.login_attempts
        sim.invalidate()
        time.sleep(2.0)
        stop_monitor(p)
        assert sim.login_attempts == 2, f"Logins: {sim.login_attempts}"
        print(f"  OK: Relogin nach Session-Verfall (Logins={sim.login_attempts})")
    sim.stop()


def test_cookie_file_written():
    """Die Session-Cookies landen auf Platte (Modus 600)."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        cf = os.path.join(td, "cookies.json")
        p = start_monitor(sim, cf, td)
        time.sleep(1.5)
        stop_monitor(p)
        assert os.path.exists(cf), "Cookie-Datei fehlt"
        with open(cf) as fh:
            data = json.load(fh)
        names = sorted(c["name"] for c in data["cookies"])
        assert "sw_LGN" in names, names
        assert "_SID" in names, names
        assert oct(os.stat(cf).st_mode)[-3:] == "600", oct(os.stat(cf).st_mode)
        print(f"  OK: Cookie-Datei geschrieben ({names}, mode 600)")
    sim.stop()


def test_session_survives_process_restart():
    """Neuer Prozess mit Cookie-Datei -> kein neuer Login noetig."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        cf = os.path.join(td, "cookies.json")
        p = start_monitor(sim, cf, td)
        time.sleep(1.5)
        stop_monitor(p)
        assert sim.login_attempts == 1, sim.login_attempts
        # "Neustart": neuer Prozess, gleiche Cookie-Datei
        p = start_monitor(sim, cf, td)
        time.sleep(1.5)
        stop_monitor(p)
        assert sim.login_attempts == 1, \
            f"erwartet 1 Login, {sim.login_attempts} -> Session nicht erhalten"
        print("  OK: Session ueber Prozess-Neustart hinweg erhalten")
    sim.stop()


def test_stale_cookies_force_relogin():
    """Server-Session weg + Cookie-Datei veraltet -> echter Relogin."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        cf = os.path.join(td, "cookies.json")
        p = start_monitor(sim, cf, td)
        time.sleep(1.5)
        stop_monitor(p)
        assert sim.login_attempts == 1, sim.login_attempts
        sim.invalidate()               # Server kennt die Session nicht mehr
        p = start_monitor(sim, cf, td)
        time.sleep(2.0)
        stop_monitor(p)
        assert sim.login_attempts == 2, \
            f"erwartet 2 Logins, {sim.login_attempts}"
        print("  OK: veraltete Cookies fuehren zu einem echten Relogin")
    sim.stop()


def test_failed_relogin_is_not_mistaken_for_success():
    """Server-Session weg + falsches Passwort -> Login schlaegt fehl."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        cf = os.path.join(td, "cookies.json")
        p = start_monitor(sim, cf, td)
        time.sleep(1.5)
        stop_monitor(p)
        assert sim.login_attempts == 1, sim.login_attempts
        sim.invalidate()
        sim.password = "falsch"        # Passwort stimmt nicht mehr
        p = start_monitor(sim, cf, td)
        time.sleep(2.0)
        stop_monitor(p)
        assert sim.login_attempts >= 2, "kein Relogin-Versuch"
        assert sim.logins == 1, \
            f"Login hat trotz falschem Passwort 'erfolgreich' gemeldet: {sim.logins}"
        print("  OK: gescheiterter Relogin wird nicht als Erfolg gewertet")
    sim.stop()


def test_speedtest_monitor_reuses_session():
    """Auch der Speedtest-Monitor loggt nur einmal ein."""
    sim = FakeSim24().start()
    with tempfile.TemporaryDirectory() as td:
        cf = os.path.join(td, "cookies.json")
        p = start_monitor(sim, cf, td, mode="speedtest", extra=[
            "--interval", "1",
            "--speedtest-url", sim.base + "/speed",
            "--speedtest-bytes", "65536",
            "--speedtest-seconds", "5",
            "--speed-threshold", "100000",   # immer "gedrosselt"
            "--activate-timeout", "1",
            "--cooldown", "0",
        ])
        time.sleep(6.0)
        stop_monitor(p)
        assert sim.login_attempts == 1, \
            f"erwartet 1 Login, {sim.login_attempts} (alte Logik: Login pro Trigger)"
        print("  OK: Speedtest-Monitor meldet sich nur einmal an")
    sim.stop()


TESTS = [
    test_session_is_reused,
    test_relogin_after_server_drops_session,
    test_cookie_file_written,
    test_session_survives_process_restart,
    test_stale_cookies_force_relogin,
    test_failed_relogin_is_not_mistaken_for_success,
    test_speedtest_monitor_reuses_session,
]


def main() -> int:
    failed = 0
    for t in TESTS:
        print(f"* {t.__name__}")
        try:
            t()
        except AssertionError as e:
            print(f"  FEHLER: {e}")
            failed += 1
        except Exception:
            import traceback
            traceback.print_exc()
            failed += 1
    if failed:
        print(f"FEHLGESCHLAGEN: {failed}")
        return 1
    print("ALLE TESTS OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
