#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sim24 – Datenvolumen automatisch nachbuchen
===========================================

Schlankes, abhaengigkeitsfreies Tool (nur Python-Standardbibliothek), das den
Nachbuch-Vorgang fuer sim24-Unlimited-Tarife per HTTP nachbildet:

    Login  ->  /mytariff/invoice/showGprsDataUsage  ->  "Buchen"  ->  "Aktivieren"

Das ewige Seitenladen im Browser entfaellt; ein evtl. Captcha gibst Du weiterhin
selbst ein. Laeuft auf Linux und Android (Termux), weil es keine Pip-Pakete
braucht.

Nutzung:
    python3 sim24.py status        # zeigt Datenverbrauch / ob Nachbuchen moeglich ist
    python3 sim24.py book          # bucht 2 GB nach (kompletter Flow)
    python3 sim24.py login         # testet nur den Login
    python3 sim24.py monitor       # misst die Datengeschwindigkeit und bucht bei Drosselung
    python3 sim24.py book --dump out/   # speichert alle Antworten zur Diagnose

Zugangsdaten (Reihenfolge der Aufloesung):
    1. --user / --password Argumente
    2. Umgebungsvariablen SIM24_USER / SIM24_PASS
    3. Konfigdatei (--config, sonst ./config.json oder ~/.config/sim24/config.json)
    4. Interaktive Abfrage
"""

from __future__ import annotations

import argparse
import base64
import binascii
import getpass
import gzip
import hashlib
import hmac
import http.cookiejar
import io
import json
import os
import re
import ssl
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser

BASE = "https://service.sim24.de"
LOGIN_PAGE = BASE + "/"
LOGIN_CHECK = BASE + "/public/login_check"
GPRS_PAGE = BASE + "/mytariff/invoice/showGprsDataUsage"

# Ein moeglichst echter Browser-User-Agent. Manche Telco-Portale sind waehlerisch.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
)

DEFAULT_TIMEOUT = 30


# --------------------------------------------------------------------------- #
#  Kleine Hilfen
# --------------------------------------------------------------------------- #
def log(msg: str, *, verbose: bool = True) -> None:
    if verbose:
        print(msg, file=sys.stderr, flush=True)


def warn(msg: str) -> None:
    """Warnung – immer sichtbar, auch ohne --verbose.

    Fuer Probleme, die den Betrieb blockieren (z.B. eine unlesbare
    Zugangsdaten-Datei im Container): als "log" mit verbose=True waere
    die Ursache im Normalbetrieb unsichtbar.
    """
    print("WARNUNG: " + msg, file=sys.stderr, flush=True)


def fail(msg: str, code: int = 1):
    print("FEHLER: " + msg, file=sys.stderr, flush=True)
    sys.exit(code)


# --------------------------------------------------------------------------- #
#  HTTP-Session (urllib + Cookiejar, gzip/deflate, Redirect-Mitschnitt)
# --------------------------------------------------------------------------- #
class Response:
    def __init__(self, url: str, status: int, headers, body: bytes):
        self.url = url
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def text(self) -> str:
        charset = "utf-8"
        ctype = self.headers.get("Content-Type", "") if self.headers else ""
        m = re.search(r"charset=([\w\-]+)", ctype, re.I)
        if m:
            charset = m.group(1)
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Wir folgen Redirects selbst, um sw_TKN & Co. zu beobachten."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Session:
    def __init__(self, verbose: bool = False, dump_dir: str | None = None,
                 insecure: bool = False):
        self.jar = http.cookiejar.CookieJar()
        self.verbose = verbose
        self.dump_dir = dump_dir
        self._dump_n = 0
        ctx = ssl.create_default_context()
        if insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        self.opener = urllib.request.build_opener(
            _NoRedirect(),
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPSHandler(context=ctx),
        )
        if dump_dir:
            os.makedirs(dump_dir, exist_ok=True)

    # -- intern -----------------------------------------------------------
    def _headers(self, referer: str | None, extra: dict | None) -> dict:
        h = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                      "image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.6",
            "Accept-Encoding": "gzip, deflate",
        }
        if referer:
            h["Referer"] = referer
        if extra:
            h.update(extra)
        return h

    @staticmethod
    def _decode_body(resp) -> bytes:
        raw = resp.read()
        enc = (resp.headers.get("Content-Encoding") or "").lower()
        try:
            if "gzip" in enc:
                return gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            if "deflate" in enc:
                try:
                    return zlib.decompress(raw)
                except zlib.error:
                    return zlib.decompress(raw, -zlib.MAX_WBITS)
        except Exception:
            return raw
        return raw

    def _dump(self, tag: str, resp: Response) -> None:
        if not self.dump_dir:
            return
        self._dump_n += 1
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", tag)[:60]
        path = os.path.join(self.dump_dir, f"{self._dump_n:02d}_{safe}.html")
        try:
            with open(path, "wb") as fh:
                fh.write(resp.body)
            log(f"   [dump] {path} ({len(resp.body)} bytes, HTTP {resp.status})",
                verbose=self.verbose)
        except OSError as e:
            log(f"   [dump-fehler] {e}", verbose=self.verbose)

    def _once(self, method: str, url: str, data: bytes | None,
              headers: dict, timeout: int) -> Response:
        req = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
        try:
            resp = self.opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:  # 4xx/5xx haben trotzdem einen Body
            body = self._decode_body(e)
            return Response(url, e.code, e.headers, body)
        body = self._decode_body(resp)
        return Response(resp.geturl(), resp.status, resp.headers, body)

    # -- oeffentlich ------------------------------------------------------
    def request(self, method: str, url: str, *, data=None, referer=None,
                extra_headers=None, timeout=DEFAULT_TIMEOUT,
                follow=True, tag="") -> Response:
        body = None
        if data is not None:
            if isinstance(data, (dict, list)):
                body = urllib.parse.urlencode(data, doseq=True).encode()
            elif isinstance(data, str):
                body = data.encode()
            else:
                body = data
        headers = self._headers(referer, extra_headers)
        if body is not None and "Content-Type" not in headers:
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        hops = 0
        cur_url, cur_method, cur_body = url, method, body
        while True:
            log(f"-> {cur_method} {cur_url}", verbose=self.verbose)
            resp = self._once(cur_method, cur_url, cur_body, headers, timeout)
            log(f"<- HTTP {resp.status} ({len(resp.body)} bytes)",
                verbose=self.verbose)
            self._dump(tag or cur_method, resp)
            if follow and resp.status in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location")
                if not loc:
                    return resp
                cur_url = urllib.parse.urljoin(cur_url, loc)
                if resp.status in (301, 302, 303):
                    cur_method, cur_body = "GET", None
                    headers.pop("Content-Type", None)
                hops += 1
                if hops > 8:
                    return resp
                headers["Referer"] = resp.url
                continue
            return resp

    def get(self, url, **kw) -> Response:
        return self.request("GET", url, **kw)

    def post(self, url, data, **kw) -> Response:
        return self.request("POST", url, data=data, **kw)

    def cookie(self, name: str) -> str | None:
        for c in self.jar:
            if c.name == name:
                return c.value
        return None


# --------------------------------------------------------------------------- #
#  HTML-Parsing: Formulare, Buttons, Links, Captcha-Bild
# --------------------------------------------------------------------------- #
class HtmlForm:
    def __init__(self):
        self.action = ""
        self.method = "get"
        self.id = ""
        self.name = ""
        self.fields: dict[str, str] = {}      # name -> value (auch hidden/_token)
        self.buttons: list[dict] = []          # submit/button: {name,value,label}
        self.field_meta: dict[str, dict] = {}  # name -> {type,id,...}

    def label_blob(self) -> str:
        parts = [b.get("label", "") for b in self.buttons]
        parts += [b.get("value", "") for b in self.buttons]
        parts.append(self.id)
        parts.append(self.name)
        return " ".join(p for p in parts if p).lower()

    def __repr__(self):
        return (f"<Form id={self.id!r} action={self.action!r} "
                f"method={self.method} fields={list(self.fields)} "
                f"buttons={[b.get('label') or b.get('value') for b in self.buttons]}>")


class PageParser(HTMLParser):
    """Sammelt Formulare, Links, Bilder. Tolerant gegenueber kaputtem HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: list[HtmlForm] = []
        self.links: list[dict] = []         # {href,text,onclick,data}
        self.buttons_all: list[dict] = []   # jedes <button> (auch ausserhalb Form)
        self.images: list[dict] = []        # {src,id,class,alt}
        self._form: HtmlForm | None = None
        self._btn: dict | None = None     # offenes <button>
        self._a: dict | None = None       # offener <a>
        self._select_name: str | None = None
        self._select_first: str | None = None
        self._select_selected: str | None = None

    @staticmethod
    def _attr(attrs, key, default=""):
        for k, v in attrs:
            if k == key:
                return v if v is not None else ""
        return default

    def handle_starttag(self, tag, attrs):
        if tag == "form":
            f = HtmlForm()
            f.action = self._attr(attrs, "action")
            f.method = (self._attr(attrs, "method", "get") or "get").lower()
            f.id = self._attr(attrs, "id")
            f.name = self._attr(attrs, "name")
            self._form = f
            self.forms.append(f)
        elif tag == "input":
            name = self._attr(attrs, "name")
            itype = (self._attr(attrs, "type", "text") or "text").lower()
            value = self._attr(attrs, "value")
            if self._form is not None and name:
                if itype in ("submit", "button", "image"):
                    self._form.buttons.append(
                        {"name": name, "value": value, "label": value})
                elif itype in ("checkbox", "radio"):
                    # nur uebernehmen, wenn vorausgewaehlt
                    if self._attr(attrs, "checked", None) is not None or \
                       any(k == "checked" for k, _ in attrs):
                        self._form.fields[name] = value or "on"
                    self._form.field_meta[name] = {"type": itype}
                else:
                    self._form.fields[name] = value
                    self._form.field_meta[name] = {
                        "type": itype, "id": self._attr(attrs, "id")}
            elif self._form is not None and not name and \
                    itype in ("submit", "button"):
                self._form.buttons.append(
                    {"name": "", "value": value, "label": value})
        elif tag in ("select", "textarea") and self._form is not None:
            name = self._attr(attrs, "name")
            if tag == "select":
                self._select_name = name
                self._select_first = None
                self._select_selected = None
                if name:
                    self._form.field_meta[name] = {"type": "select"}
            else:  # textarea
                if name:
                    self._form.fields.setdefault(name, "")
                    self._form.field_meta[name] = {"type": "textarea"}
        elif tag == "option" and self._select_name is not None:
            val = self._attr(attrs, "value")
            if self._select_first is None:
                self._select_first = val
            if any(k == "selected" for k, _ in attrs):
                self._select_selected = val
        elif tag == "button":
            self._btn = {
                "name": self._attr(attrs, "name"),
                "value": self._attr(attrs, "value"),
                "onclick": self._attr(attrs, "onclick"),
                "label": "",
                "in_form": self._form is not None,
                "disabled": any(k == "disabled" for k, _ in attrs),
            }
        elif tag == "a":
            self._a = {
                "href": self._attr(attrs, "href"),
                "onclick": self._attr(attrs, "onclick"),
                "text": "",
                "data": {k: v for k, v in attrs if k.startswith("data-")},
                "disabled": any(k == "disabled" for k, _ in attrs),
            }
        elif tag == "img":
            self.images.append({
                "src": self._attr(attrs, "src"),
                "id": self._attr(attrs, "id"),
                "class": self._attr(attrs, "class"),
                "alt": self._attr(attrs, "alt"),
            })

    def handle_data(self, data):
        if self._btn is not None:
            self._btn["label"] += data
        if self._a is not None:
            self._a["text"] += data

    def handle_endtag(self, tag):
        if tag == "form" and self._form is not None:
            self._form = None
        elif tag == "button" and self._btn is not None:
            self._btn["label"] = self._btn["label"].strip()
            self.buttons_all.append(self._btn)
            if self._btn.get("in_form") and self._form is not None:
                self._form.buttons.append(self._btn)
            self._btn = None
        elif tag == "select" and self._select_name is not None:
            if self._form is not None and self._select_name:
                val = self._select_selected
                if val is None:
                    val = self._select_first or ""
                self._form.fields[self._select_name] = val
            self._select_name = None
        elif tag == "a" and self._a is not None:
            self._a["text"] = self._a["text"].strip()
            self.links.append(self._a)
            self._a = None


def parse_page(html: str) -> PageParser:
    p = PageParser()
    try:
        p.feed(html)
    except Exception:
        pass
    return p


def find_form_by_text(forms: list[HtmlForm], *needles: str) -> HtmlForm | None:
    nl = [n.lower() for n in needles]
    for f in forms:
        blob = f.label_blob()
        if any(n in blob for n in nl):
            return f
    return None


def find_link_by_text(links: list[dict], *needles: str) -> dict | None:
    nl = [n.lower() for n in needles]
    for a in links:
        t = (a.get("text") or "").lower()
        if any(n in t for n in nl):
            return a
    return None


SUBMITFORM_RE = re.compile(r"submitForm\(\s*['\"]([^'\"]+)['\"]")


def form_by_id(forms: list[HtmlForm], fid: str) -> HtmlForm | None:
    for f in forms:
        if f.id == fid:
            return f
    return None


def find_action(page: PageParser, *needles: str):
    """Findet das anklickbare Element fuer einen Text (z.B. 'Buchen').

    Beruecksichtigt das sim24-Muster <a onclick="submitForm('formId')">.
    Rueckgabe: (kind, obj, button_label) mit kind in {'form','link'} oder None.
    """
    nl = [n.lower() for n in needles]

    # 1) Anker und Buttons anhand des sichtbaren Texts (deaktivierte ignorieren)
    for text, onclick, href, disabled in _clickables(page):
        if disabled or not any(n in (text or "").lower() for n in nl):
            continue
        m = SUBMITFORM_RE.search(onclick or "")
        if m:
            f = form_by_id(page.forms, m.group(1))
            if f:
                return ("form", f, None)   # via JS .submit(): kein Button-Wert
        if href and href not in ("#", ""):
            return ("link", href, None)

    # 2) echte Submit-Buttons innerhalb eines Formulars
    for f in page.forms:
        for b in f.buttons:
            lab = (b.get("label") or b.get("value") or "").lower()
            if any(n in lab for n in nl):
                return ("form", f, b.get("label") or b.get("value"))

    # 3) Formular anhand id/name
    f = find_form_by_text(page.forms, *needles)
    if f:
        return ("form", f, None)
    return None


# sim24 verschickt Formulare per AJAX ueber zwei JS-Helfer:
#   sendPostAndReplaceContent(routePath, formId, ...)        -> "Aktivieren"
#   sendPostAndReplaceContentQrCode(routePath, formId, ...)  -> "Buchen"
# Beide senden  $(form).serialize() + "&currentSitePathname=" + location.pathname
AJAX_RE = re.compile(
    r"sendPostAndReplaceContent(?:QrCode)?\(\s*['\"]([^'\"]+)['\"]\s*,\s*"
    r"['\"]([^'\"]+)['\"]")


def _clickables(page: PageParser):
    out = []
    for a in page.links:
        out.append((a.get("text", ""), a.get("onclick", ""), a.get("href", ""),
                    bool(a.get("disabled"))))
    for b in page.buttons_all:
        out.append((b.get("label", ""), b.get("onclick", ""), "",
                    bool(b.get("disabled"))))
    return out


def has_disabled_button(page: PageParser, *needles: str) -> bool:
    """True, wenn ein passender Button existiert, aber deaktiviert ist."""
    nl = [n.lower() for n in needles]
    for text, _onclick, _href, disabled in _clickables(page):
        if disabled and any(n in (text or "").lower() for n in nl):
            return True
    return False


def resolve_click(page: PageParser, *needles: str):
    """Loest einen sichtbaren Button-Text in eine konkrete Aktion auf.

    Rueckgabe: (kind, url, form) mit kind in {'ajax','submit','link'} oder None.
    """
    nl = [n.lower() for n in needles]
    for text, onclick, href, disabled in _clickables(page):
        if disabled or not any(n in (text or "").lower() for n in nl):
            continue
        m = AJAX_RE.search(onclick or "")
        if m:
            return ("ajax", m.group(1), form_by_id(page.forms, m.group(2)))
        m = SUBMITFORM_RE.search(onclick or "")
        if m:
            return ("submit", None, form_by_id(page.forms, m.group(1)))
        if href and href not in ("#", ""):
            return ("link", href, None)
    fa = find_action(page, *needles)   # Fallback: echte Submit-Buttons/Form-id
    if fa:
        kind, obj, _label = fa
        if kind == "form":
            return ("submit", None, obj)
        if kind == "link":
            return ("link", obj, None)
    return None


def ajax_post(sess: Session, url: str, fields: dict, current_path: str,
              referer: str, tag: str, overrides: dict | None = None) -> Response:
    data = dict(fields)
    if overrides:
        data.update(overrides)
    data["currentSitePathname"] = current_path
    hdr = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    return sess.post(url, data, referer=referer, extra_headers=hdr, tag=tag,
                     follow=False)


def ajax_body(resp: Response):
    """Antwort zerlegen: (html, redirect). JSON {redirect:..} oder HTML-Fragment."""
    txt = resp.text
    t = txt.lstrip()
    if t[:1] in "{[":
        try:
            j = json.loads(txt)
        except ValueError:
            return (txt, None)
        if isinstance(j, dict):
            red = j.get("redirect")
            html = ""
            for k in ("content", "html", "view", "data", "body", "modal"):
                if isinstance(j.get(k), str):
                    html = j[k]
                    break
            return (html, red)
    return (txt, None)


def extract_fragment_message(html: str) -> str:
    """Sichtbaren Bestaetigungstext aus einem Dialog-Fragment ziehen."""
    cut = html
    for marker in ("<script", "$(document"):
        i = cut.find(marker)
        if i != -1:
            cut = cut[:i]
    txt = re.sub(r"<[^>]+>", " ", cut)
    txt = re.sub(r"&nbsp;?", " ", txt)
    for junk in ("Information", "isConfirmedPrepaidServiceVZ", "Schließen",
                 "Schliessen"):
        txt = txt.replace(junk, " ")
    txt = re.sub(r"\s+", " ", txt).strip(" .|-")
    return txt[:300]


def _ok(sess: Session, msg: str | None = None, gegencheck: bool = True) -> int:
    log("\n✔ Nachbuchung ausgeloest.", verbose=True)
    if msg:
        log("  Anbieter meldet: » " + msg + " «", verbose=True)
    if gegencheck:
        try:   # Gutschrift erfolgt ggf. mit kurzer Verzoegerung
            r = sess.get(GPRS_PAGE, referer=BASE + "/")
            log("  Aktueller Stand: " + describe_status(r.text), verbose=True)
        except Exception:
            pass
    return 0


def find_captcha_image(parser: PageParser) -> dict | None:
    for img in parser.images:
        hay = " ".join([img.get("src", ""), img.get("id", ""),
                        img.get("class", ""), img.get("alt", "")]).lower()
        if "captcha" in hay or "kaptcha" in hay or "securimage" in hay:
            return img
    return None


def guess_captcha_field(form: HtmlForm) -> str | None:
    # Bevorzugt ein Feld, dessen Name/ID auf Captcha hindeutet.
    for name, meta in form.field_meta.items():
        hay = (name + " " + meta.get("id", "")).lower()
        if any(k in hay for k in ("captcha", "kaptcha", "code", "sicherheit",
                                  "security")):
            if meta.get("type") in ("text", "tel", None, ""):
                return name
    # Sonst: das einzige sichtbare, leere Textfeld (kein Token).
    cands = [n for n, m in form.field_meta.items()
             if m.get("type") in ("text", "tel") and not form.fields.get(n)
             and "token" not in n.lower()]
    if len(cands) == 1:
        return cands[0]
    return None


# --------------------------------------------------------------------------- #
#  Captcha-Verzeichnis (stabil fuer systemd + interaktiv)
# --------------------------------------------------------------------------- #
def _captcha_dir() -> str:
    """Stabiles Verzeichnis fuer Captcha-Bild und Antwortdatei.

    systemd-Services haben kein definiertes CWD; das dev-repo ist beim
    Installieren die falsche Stelle.  Reihenfolge:
      1. /opt/sim24bot/   (vom Installer dort abgelegt)
      2. ~/.config/sim24/  (Fallback – existiert bereits fuer Config)
      3. /tmp/             (letzter Fallback)
    """
    candidates = [
        "/opt/sim24bot",
        os.path.expanduser("~/.config/sim24"),
    ]
    for d in candidates:
        try:
            os.makedirs(d, exist_ok=True)
            test = os.path.join(d, ".write_test")
            with open(test, "w") as f:
                f.write("")
            os.remove(test)
            return d
        except OSError:
            pass
    return "/tmp"


# --------------------------------------------------------------------------- #
#  Captcha-Archiv (~/.captcha/) – Spiegelung + Lese-/Schreib-Helfer
# --------------------------------------------------------------------------- #
# Jedes Captcha-Bild, mit dem das Script in Kontakt kommt, wird zusaetzlich
# unter ~/.captcha/ abgelegt – mit einem gleichnamigen .conf-Pendant, das den
# gesendeten Guess und das spaetere Ergebnis (correct=True/False/None) enthaelt.
# Format: JSON-Objekt mit genau zwei Schluesseln ("guess", "correct") – so
# bleibt die Datei mit jedem JSON-Parser lesbar, ohne ein eigenes Schema
# erfinden zu muessen.
CAPTCHA_ARCHIVE_DIRNAME = ".captcha"


def _captcha_archive_dir() -> str:
    """Stabiles Archivverzeichnis ~/.captcha/, mit /tmp-Fallback.

    Wird von show_captcha() immer beschrieben (Bild + .conf); ein Schreib-
    fehler hier ist nie blockierend – das eigentliche Captcha-Loesen
    funktioniert ohne Archiv.
    """
    candidates = [os.path.expanduser("~/" + CAPTCHA_ARCHIVE_DIRNAME), "/tmp"]
    for d in candidates:
        try:
            os.makedirs(d, exist_ok=True)
            test = os.path.join(d, ".write_test")
            with open(test, "w") as f:
                f.write("")
            os.remove(test)
            return d
        except OSError:
            continue
    return "/tmp"


# Modul-Global: merkt sich das zuletzt in show_captcha() archivierte Captcha,
# damit der Aufrufer nach der Server-Antwort nachtraeglich das .conf-File
# aktualisieren kann (correct=True/False). Wird in show_captcha() gesetzt und
# in _book_once_with_captcha_retry / do_login gelesen.
_LAST_CAPTCHA: dict = {"stem": None, "answer": None}


def _captcha_archive_stem(label: str) -> str:
    """Eindeutiger Datei-Stem fuer das Archiv: Zeitstempel + Label."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # Mikrosekunden-Suffix, damit zwei Captchas in derselben Sekunde
    # (z.B. Login-Pre + Login-Post) sich nicht gegenseitig ueberschreiben.
    suffix = f"{int(time.time() * 1_000_000) % 1_000_000:06d}"
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label).strip("_") or "captcha"
    return f"sim24_captcha_{stamp}_{suffix}_{safe_label}"


def _write_captcha_conf(conf_path: str, *, guess: str,
                        correct: bool | None) -> None:
    """Schreibt das .conf-File (immer 2 Variablen: guess, correct).

    correct=None bedeutet: noch nicht bekannt (Script hat noch keine Antwort
    vom Server erhalten oder der Kontext liess keine sichere Aussage zu).
    """
    if not conf_path:
        return
    payload = {"guess": guess, "correct": correct}
    try:
        with open(conf_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, sort_keys=True,
                      indent=None, separators=(",", ":"))
            f.write("\n")
    except OSError as e:
        log(f"Captcha-Archiv: .conf unter '{conf_path}' nicht schreibbar "
            f"({e}).", verbose=True)


def _archive_captcha(data: bytes, ext: str, label: str) -> str:
    """Spiegelt ein Captcha-Bild nach ~/.captcha/ und merkt sich den Stem.

    Rueckgabe: absoluter Pfad zur .conf-Datei (oder leerer String bei Fehler).
    Das .conf wird zunaechst mit correct=None angelegt, sobald der gesendete
    Guess feststeht, wird es per _mark_last_captcha_correct() aktualisiert.
    """
    _LAST_CAPTCHA["stem"] = None
    _LAST_CAPTCHA["answer"] = None
    archive = _captcha_archive_dir()
    stem = _captcha_archive_stem(label)
    img_path = os.path.join(archive, stem + ext)
    conf_path = os.path.join(archive, stem + ".conf")
    try:
        with open(img_path, "wb") as f:
            f.write(data)
    except OSError as e:
        log(f"Captcha-Archiv: Bild '{img_path}' nicht schreibbar ({e}).",
            verbose=True)
        return ""
    # Initialer .conf ohne Guess/correct – wird in show_captcha() nach der
    # Loesung und in den Aufrufern nach der Server-Antwort ueberschrieben.
    _write_captcha_conf(conf_path, guess="", correct=None)
    _LAST_CAPTCHA["stem"] = stem
    return conf_path


def _record_captcha_guess(answer: str) -> None:
    """Trägt den in show_captcha() ermittelten Guess in das aktuelle .conf ein.

    correct bleibt zunaechst None, bis der Aufrufer nach der Server-Antwort
    _mark_last_captcha_correct() aufruft.
    """
    stem = _LAST_CAPTCHA.get("stem")
    if not stem:
        return
    _LAST_CAPTCHA["answer"] = answer
    conf_path = os.path.join(_captcha_archive_dir(), stem + ".conf")
    _write_captcha_conf(conf_path, guess=answer, correct=None)


def _mark_last_captcha_correct(correct: bool | None) -> None:
    """Markiert das zuletzt archivierte Captcha als (un)gueltig.

    correct=None loescht die Bewertung wieder (z.B. wenn die Server-Antwort
    keine Aussage zuliess und spaeter doch noch eine Bewertung kommen sollte).
    """
    stem = _LAST_CAPTCHA.get("stem")
    answer = _LAST_CAPTCHA.get("answer", "")
    if not stem:
        return
    conf_path = os.path.join(_captcha_archive_dir(), stem + ".conf")
    _write_captcha_conf(conf_path, guess=answer, correct=correct)


# --------------------------------------------------------------------------- #
#  Captcha-Dialog (tkinter, poppt automatisch auf – auch im systemd-Service
#  wenn ein Display erreichbar ist)
# --------------------------------------------------------------------------- #
def _captcha_dialog_tk(data: bytes, ctype: str, path: str) -> str | None:
    """Zeigt ein tkinter-Fenster mit dem Captcha-Bild und Eingabefeld.

    Kehrt sofort mit None zurueck, wenn tkinter nicht verfuegbar ist oder
    kein Display vorhanden ist – der Aufrufer kann dann auf die
    Fallback-Methoden (Env, Datei, TTY) zurueckfallen.
    """
    try:
        import tkinter as tk
        from tkinter import ttk, messagebox
    except Exception:
        return None

    # Display-Check: kein DISPLAY -> tkinter wuerde scheitern
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        # WSLg / WSL2 mit GUI-Support setzt DISPLAY; bei headless ohne DISPLAY
        # startet tkinter gar nicht erst, aber wir pruefen trotzdem explizit.
        try:
            root = tk.Tk()
            root.withdraw()
            root.destroy()
        except Exception:
            return None

    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        return None

    result = {"answer": None, "ready": False}

    def on_submit():
        result["answer"] = entry.get().strip()
        result["ready"] = True
        root.quit()

    def on_cancel():
        root.quit()

    root = tk.Tk()
    root.title("sim24 – Captcha-Eingabe")
    root.resizable(False, False)

    # Bild laden – mit Fehlerbehandlung falls das Format nicht stimmt
    # PIL ist optional (Pillow); wenn nicht verfuegbar, zeigen wir den Pfad
    pil_img_data = None
    try:
        from PIL import Image as PILImage_
        from PIL import ImageTk as PILImageTk_
        import io as io_module_
        pil_img_data = PILImage_.open(io_module_.BytesIO(data))
        pil_img_data = pil_img_data.convert("RGB")
        photo = PILImageTk_.PhotoImage(pil_img_data, master=root)
        img_label = tk.Label(root, image=photo)
        img_label.image = photo  # type: ignore[reportAttributeAccessIssue]
        img_label.pack(padx=10, pady=(10, 0))
    except Exception:
        tk.Label(root, text=f"Captcha-Bild:\n{path}",
                 font=("Helvetica", 10)).pack(padx=10, pady=10)

    frame = ttk.Frame(root, padding=10)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text="Bitte den Code aus dem Bild eingeben:").pack(
        pady=(0, 5))

    entry = ttk.Entry(frame, width=30, font=("Helvetica", 14))
    entry.pack(pady=(0, 10))
    entry.focus()

    btn_frame = ttk.Frame(frame)
    btn_frame.pack()
    ttk.Button(btn_frame, text="OK", command=on_submit,
              width=10).pack(side="left", padx=5)
    ttk.Button(btn_frame, text="Abbrechen", command=on_cancel,
              width=10).pack(side="left", padx=5)

    # Enter im Eingabefeld = Submit
    entry.bind("<Return>", lambda _: on_submit())
    # Escape = Abbrechen
    root.bind("<Escape>", lambda _: on_cancel())

    # Dialog zentriert auf dem Bildschirm
    root.update_idletasks()
    root.geometry(
        f"+{(root.winfo_screenwidth() // 2) - 200}+"
        f"{(root.winfo_screenheight() // 2) - 100}"
    )

    root.mainloop()
    root.destroy()

    return result["answer"] if result["ready"] else None


# --------------------------------------------------------------------------- #
#  Captcha automatisch lesen (PyTorch-CRNN aus lindenau-cedix/sim24_captcha)
# --------------------------------------------------------------------------- #
# sim24-Captchas sind 200x50 px, 5-stellig (case-insensitiv alphanumerisch),
# gerendert in Trebuchet MS Bold mit Squiggly-Noise-Linien. Wir lesen sie lokal
# mit dem trainierten CRNN+CTC-Modell aus
# https://github.com/lindenau-cedix/sim24_captcha (`captcha_solver/`, Aufruf ueber
# `captcha_solver.infer.Solver`). Das Modell liegt in `models/captcha_net.pt`
# und ist git-ignored – es muss einmalig via `python3 captcha_solver_cli.py
# train` erzeugt werden (siehe README). Kein Cloud-Dienst, keine API-Kosten, das
# Bild verlaesst die Maschine nicht.
#
# Bewusst tolerant: eine einzelne Erkennung MUSS nicht stimmen. Bei falschem
# Code holt der Buchungs-/Login-Loop ein frisches Captcha und probiert erneut
# (run_booking_loop bei rc==4, do_login intern). Confidence unter
# SIM24_CAPTCHA_MIN_CONF wird wie "nicht erkannt" behandelt -> der Loop holt
# ebenfalls ein frisches Bild.
#
# Abschaltbar via --no-captcha-ocr bzw. SIM24_CAPTCHA_OCR=0; dann greift wieder
# direkt die manuelle Eingabe-Kette (Dialog -> Env -> TTY -> Datei).

# Max. Captcha-Versuche pro Aktion (Login/Buchung), wenn OCR aktiv ist. Jeder
# Versuch holt ein frisches Captcha – so gleicht der Loop einzelne Fehllesungen
# aus. Default ist effektiv unbegrenzt: wenn das Modell jede Lesung versemmelt
# (oder ein unlesbares Captcha liefert), schickt der Loop eine Zufalls-5-Zeichen-
# Sequenz, sim24 weist sie ab, der naechste Versuch laedt ein neues Bild. Der
# eigentliche Schutz gegen Endlos-Loops liegt auf der Buchungs-Seite in
# BOOKING_HARD_CAP (=200 Buchungen pro Monitor-Trigger) – _book_once bricht
# vorher ab, sobald sim24 kein 'Buchen' mehr anbietet (rc=2). Wer eine
# explizite Obergrenze pro Aktion will: SIM24_CAPTCHA_OCR_ATTEMPTS=N setzen.
CAPTCHA_OCR_MAX_ATTEMPTS = 1_000_000
# Minimale Modell-Confidence, unter der der Guess verworfen wird (0..1). Das
# CRNN liefert pro Zeichen eine Softmax-Wahrscheinlichkeit; das Produkt ist die
# String-Confidence. ~0.0 = "Modell hat keine Ahnung", >0.5 = brauchbar.
CAPTCHA_OCR_MIN_CONF_DEFAULT = 0.30

# Auto-Download des vortrainierten Modells aus dem Upstream-Repo
# (lindenau-cedix/sim24_captcha), wenn lokal keins gefunden wird. Liefert
# CRNN+CTC mit 29-Klassen-Alphabet (sim24 verwendet keine 0/1/g/i/l/o/q).
# Ueberschreibbar per SIM24_CAPTCHA_MODEL_URL; abschaltbar mit
# SIM24_CAPTCHA_MODEL_AUTO_DOWNLOAD=0 (fuer Air-Gapped-Setups).
CAPTCHA_MODEL_DOWNLOAD_URL = os.environ.get(
    "SIM24_CAPTCHA_MODEL_URL",
    "https://raw.githubusercontent.com/lindenau-cedix/sim24_captcha/main/models/captcha_net.pt",
)

# Von configure_captcha_ocr() aus den CLI-Argumenten / Env gesetzt.
_OCR_ENABLED = True
_OCR_MODEL_PATH: str | None = None   # Default wird in configure_captcha_ocr() aufgeloest
_OCR_MIN_CONF: float = CAPTCHA_OCR_MIN_CONF_DEFAULT
_OCR_WARNED = False                  # "Toolchain fehlt"-Warnung nur einmal loggen
_OCR_DOWNLOAD_ATTEMPTED = False      # Auto-Download nur einmal pro Lauf versuchen
_SOLVER = None                        # Lazy-init: erst beim ersten Captcha laden


def _default_model_search_paths() -> list[str]:
    """Reihenfolge, in der nach dem trainierten Modell gesucht wird.

    1. SIM24_CAPTCHA_MODEL / --captcha-model (immer explizit, ueberschreibt alles)
    2. models/captcha_net.pt neben sim24.py (dev-repo)
    3. /opt/sim24bot/models/captcha_net.pt (Installer-Ziel)
    4. ~/.config/sim24/models/captcha_net.pt
    """
    here = os.path.dirname(os.path.abspath(__file__))
    return [
        os.path.join(here, "models", "captcha_net.pt"),
        "/opt/sim24bot/models/captcha_net.pt",
        os.path.expanduser("~/.config/sim24/models/captcha_net.pt"),
    ]


def configure_captcha_ocr(args) -> None:
    """Uebernimmt --no-captcha-ocr / --captcha-model / --captcha-min-conf bzw.
    die zugehoerigen Env-Vars. Setzt die Modul-Globals, die solve_captcha_ocr()
    dann beim ersten Aufruf auswertet (lazy Solver-Init).

    Wird einmal pro Programmstart (main/do_monitor) aufgerufen; show_captcha()
    bekommt keine args durchgereicht, darum die Modul-Globals.
    """
    global _OCR_ENABLED, _OCR_MODEL_PATH, _OCR_MIN_CONF, _SOLVER
    enabled = not getattr(args, "no_captcha_ocr", False)
    env_flag = os.environ.get("SIM24_CAPTCHA_OCR", "").strip().lower()
    if env_flag in ("0", "off", "no", "false", "nein"):
        enabled = False
    _OCR_ENABLED = enabled

    # Modellpfad: CLI > Env > Default-Suche.
    explicit = (getattr(args, "captcha_model", None)
                or os.environ.get("SIM24_CAPTCHA_MODEL"))
    if explicit:
        _OCR_MODEL_PATH = os.path.expanduser(explicit)
    else:
        _OCR_MODEL_PATH = None   # wird in _get_solver() ermittelt

    # Mindest-Confidence.
    raw = (getattr(args, "captcha_min_conf", None)
           or os.environ.get("SIM24_CAPTCHA_MIN_CONF")
           or CAPTCHA_OCR_MIN_CONF_DEFAULT)
    try:
        _OCR_MIN_CONF = max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        _OCR_MIN_CONF = CAPTCHA_OCR_MIN_CONF_DEFAULT

    # Wenn sich was geaendert hat, alten Solver-Cache verwerfen.
    _SOLVER = None


def _download_pretrained_model(target_path: str) -> bool:
    """Laedt das vortrainierte captcha_net.pt vom Upstream-Repo nach target_path.

    Nur stdlib (urllib), keine zusaetzlichen Deps. Schreibt atomar via
    temp+rename, damit ein abgebrochener Download kein halbes Modell hinterlaesst.
    Liefert True bei Erfolg, False bei jedem Fehler (Netzwerk, HTTP, FS, Timeout).
    """
    import shutil
    import tempfile
    import urllib.error
    import urllib.request

    target_dir = os.path.dirname(target_path)
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as e:
        log(f"Captcha-OCR: Zielordner {target_dir} nicht anlegbar ({e}).",
            verbose=True)
        return False

    url = CAPTCHA_MODEL_DOWNLOAD_URL
    log(f"Captcha-OCR: lade vortrainiertes Modell von {url} ...", verbose=True)
    req = urllib.request.Request(
        url, headers={"User-Agent": "sim24bot/1.0 (+captcha-ocr-bootstrap)"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.status != 200:
                log(f"Captcha-OCR: Download HTTP {resp.status} von {url}.",
                    verbose=True)
                return False
            # Content-Length-Check: ein 16-MB-Modell darf nicht "ueberraschend"
            # nach 50 KB enden. raw.githubusercontent liefert korrekt
            # application/octet-stream + length, also vertrauenswuerdig.
            with tempfile.NamedTemporaryFile(
                dir=target_dir, prefix=".captcha_net.pt.tmp.", delete=False
            ) as tmp:
                shutil.copyfileobj(resp, tmp, length=64 * 1024)
                tmp_path = tmp.name
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        log(f"Captcha-OCR: Download fehlgeschlagen ({type(e).__name__}: {e}).",
            verbose=True)
        return False

    # Sanity-Check: das File muss gross genug sein, um ein echtes Modell zu sein.
    try:
        size = os.path.getsize(tmp_path)
    except OSError as e:
        log(f"Captcha-OCR: temp-File nicht lesbar ({e}).", verbose=True)
        return False
    if size < 1_000_000:    # <1 MB ist mit Sicherheit kaputt
        log(f"Captcha-OCR: Download zu klein ({size} B), verwerfe.", verbose=True)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return False

    try:
        os.replace(tmp_path, target_path)
    except OSError as e:
        log(f"Captcha-OCR: konnte {target_path} nicht schreiben ({e}).",
            verbose=True)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return False
    log(f"Captcha-OCR: Modell heruntergeladen ({size} B) -> {target_path}.",
        verbose=True)
    return True


def _resolve_model_path() -> str | None:
    """Sucht das trainierte Modell entlang der bekannten Pfade.

    Wenn nichts gefunden wird UND die OCR aktiviert ist UND der Auto-Download
    nicht explizit abgeschaltet wurde, wird das vortrainierte Modell vom
    Upstream-Repo heruntergeladen und unter dem ersten beschreibbaren Pfad
    der Suchreihenfolge abgelegt.

    Rueckgabe: absoluter Pfad oder None (kein Modell gefunden / Download
    fehlgeschlagen).
    """
    global _OCR_DOWNLOAD_ATTEMPTED

    if _OCR_MODEL_PATH:
        return _OCR_MODEL_PATH if os.path.isfile(_OCR_MODEL_PATH) else None
    for p in _default_model_search_paths():
        if os.path.isfile(p):
            return p

    # Nichts gefunden: Auto-Download versuchen, sofern erlaubt.
    if not _OCR_ENABLED:
        return None
    if _OCR_DOWNLOAD_ATTEMPTED:
        return None
    auto_env = os.environ.get("SIM24_CAPTCHA_MODEL_AUTO_DOWNLOAD", "").strip().lower()
    if auto_env in ("0", "off", "no", "false", "nein"):
        return None
    _OCR_DOWNLOAD_ATTEMPTED = True

    # In den ersten beschreibbaren Suchpfad herunterladen. Der Eltern-Ordner
    # muss noch nicht existieren; _download_pretrained_model legt ihn an.
    for target in _default_model_search_paths():
        if _download_pretrained_model(target):
            return target
        # Bei Fehler: naechsten Pfad probieren (z.B. read-only Docker-Mount,
        # fehlende Netzwerk-Permissions).
    return None


def _log_missing_toolchain(verbose: bool) -> None:
    """Einmalige, sichtbare Installations-Hinweise, wenn das Solver-Setup fehlt."""
    global _OCR_WARNED
    if _OCR_WARNED:
        return
    _OCR_WARNED = True
    log("Captcha-OCR inaktiv: PyTorch-Solver nicht verfuegbar.", verbose=True)
    log("  -> entweder torch/numpy fehlen, oder das Modell wurde noch nicht "
        "trainiert.", verbose=True)
    if _OCR_DOWNLOAD_ATTEMPTED:
        log("  -> Auto-Download des vortrainierten Upstream-Modells wurde bereits "
            "versucht und ist fehlgeschlagen (Netzwerk? Permissions?).", verbose=True)
    log("  Setup: einmalig im Repo-Ordner", verbose=True)
    log("    python3 -m pip install torch numpy pillow", verbose=True)
    log("    python3 captcha_solver_cli.py train   # erzeugt models/captcha_net.pt",
        verbose=True)
    log("  Alternativ das vortrainierte Modell aus dem Upstream-Repo laden:", verbose=True)
    log(f"    curl -L -o models/captcha_net.pt {CAPTCHA_MODEL_DOWNLOAD_URL}", verbose=True)
    log("  Auto-Download abschalten: SIM24_CAPTCHA_MODEL_AUTO_DOWNLOAD=0", verbose=True)
    log("  Deaktivieren mit --no-captcha-ocr bzw. SIM24_CAPTCHA_OCR=0.",
        verbose=True)


def _get_solver():
    """Lazy-Init des Solvers. Liefert None, wenn torch/Modell fehlt.

    Wirft nie – Fehler werden geloggt und als "OCR nicht verfuegbar"
    interpretiert. show_captcha() faellt dann auf die manuelle Kette zurueck.
    """
    global _SOLVER
    if _SOLVER is not None:
        return _SOLVER
    try:
        # Import erst hier, damit sim24 status/book ohne torch funktioniert
        # (der Import zieht captcha_solver.infer -> torch nach).
        from captcha_solver.infer import Solver
    except Exception as e:
        log(f"Captcha-OCR: Solver-Modul nicht importierbar ({e}).",
            verbose=True)
        return None
    model_path = _resolve_model_path()
    if not model_path:
        _log_missing_toolchain(verbose=True)
        return None
    try:
        from pathlib import Path as _Path
        _SOLVER = Solver(model_path=_Path(model_path), device="auto")
    except FileNotFoundError as e:
        log(f"Captcha-OCR: {e}", verbose=True)
        _log_missing_toolchain(verbose=True)
        return None
    except Exception as e:
        log(f"Captcha-OCR: Solver konnte nicht geladen werden ({type(e).__name__}: {e}).",
            verbose=True)
        return None
    log(f"Captcha-OCR: PyTorch-Solver geladen (Modell: {model_path}, "
        f"Alphabet-Groesse: {_SOLVER.codec.num_classes}, "
        f"Min-Conf: {_OCR_MIN_CONF:.2f}).", verbose=True)
    return _SOLVER


def captcha_ocr_active() -> bool:
    """True, wenn das automatische Captcha-Loesen momentan moeglich ist.

    Achtung: gibt True zurueck, sobald OCR global aktiviert ist und torch
    importierbar ist – ob das Modell tatsaechlich da ist, stellt erst der
    lazy-init in _get_solver() fest. Praktisch reicht das, weil show_captcha
    ohne Modell ohnehin None zurueckbekommt und auf die manuelle Kette faellt.
    """
    if not _OCR_ENABLED:
        return False
    try:
        import captcha_solver.infer  # noqa: F401  (nur Import-Pruefung)
    except Exception:
        return False
    return True


def captcha_ocr_attempts() -> int:
    """Anzahl Captcha-Versuche pro Aktion (1 wenn OCR aus, sonst Mehrfach)."""
    if not captcha_ocr_active():
        return 1
    try:
        n = int(os.environ.get("SIM24_CAPTCHA_OCR_ATTEMPTS", "")
                or CAPTCHA_OCR_MAX_ATTEMPTS)
    except ValueError:
        n = CAPTCHA_OCR_MAX_ATTEMPTS
    return max(1, n)


def solve_captcha_ocr(data: bytes, ctype: str, verbose: bool,
                      label: str = "Captcha") -> str | None:
    """Versucht, das Captcha lokal per PyTorch-CRNN zu lesen. None = Solver
    komplett unbrauchbar (deaktiviert, Import-Fehler, Solver wirft Exception
    UND liefert kein Ergebnis), kein moeglicher Zufalls-Fallback.

    Schreibt die Bytes in eine Temp-Datei (das Solver erwartet einen Pfad),
    ruft den trainierten Solver auf, und liefert IMMER einen 5-Zeichen-Guest
    zurueck – entweder den des Modells oder, falls das Modell nichts
    Vernuenftiges liefert, einen zufaelligen [a-z0-9]-String. Begruendung:
    wir wollen, dass sim24 bei jeder Falschlesung selbst ein frisches
    Captcha nachschiebt; das geht nur, wenn wir *immer* etwas abschicken,
    auch wenn das Modell nur Muell produziert. Die Korrektur-Schleife in
    _book_once_with_captcha_retry / do_login faengt rc==4 ('Captcha falsch')
    ab und holt das naechste Bild.

    Zurueckgegeben wird None nur, wenn gar nichts generierbar ist:
      - OCR global deaktiviert (--no-captcha-ocr / SIM24_CAPTCHA_OCR=0)
      - Solver / torch / Modell komplett nicht verfuegbar UND die
        Zufalls-Fallback-Funktion selbst fehlschlaegt (praktisch nie)

    In allen anderen Faellen (Modell liefert zu kurzes / falsches Format
    / leeren String / Exception) wird ein zufaelliger 5-[a-z0-9]-String
    zurueckgegeben. sim24 weist ihn mit rc==4 ab, der Retry-Loop laedt ein
    neues Bild, das Modell bekommt eine neue Chance.

    Die Confidence-Schwelle _OCR_MIN_CONF bleibt nur als Logging-Hint
    erhalten: bei einem niedrigen Guess loggen wir ihn sichtbar mit
    "LOW-CONF", damit der User im Log sehen kann, dass die OCR gerade ins
    Blaue raten musste.
    """
    if not _OCR_ENABLED:
        return None

    import random
    import string

    def _random_captcha() -> str:
        return "".join(random.choices(string.ascii_lowercase + string.digits,
                                      k=5))

    solver = _get_solver()
    if solver is None:
        # Kein Solver da: schicke einen Zufalls-Guest, sim24 weist ihn ab,
        # der Retry-Loop laedt ein neues Bild. So bleibt der Auto-Modus
        # erhalten, auch ohne Modell. Der einzige Grund None zurueckzugeben
        # waere, dass selbst random fehlschlaegt – das passiert nicht.
        ans = _random_captcha()
        log(f"Captcha-OCR ({label}): kein Solver verfuegbar – schicke "
            f"Zufalls-Guess '{ans}' als 'neues Captcha erzwingen'.",
            verbose=verbose)
        return ans

    import tempfile
    # PIL wird hier nur benutzt, um den Content-Type in eine passende
    # Datei-Extension zu mappen – der Solver selbst liest das Bild per
    # `preprocess.load_rgb` (PIL), also reicht eine .jpg/.png mit den Rohbytes.
    ext = ".png"
    if "jpeg" in ctype or "jpg" in ctype:
        ext = ".jpg"
    elif "gif" in ctype:
        ext = ".gif"

    tmp_path = None
    solver_failed = False
    raw = ""
    conf = 0.0
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as f:
            tmp_path = f.name
            f.write(data)
        try:
            text, conf = solver.solve(tmp_path)
            raw = text or ""
        except Exception as e:
            solver_failed = True
            log(f"Captcha-OCR ({label}): Solver-Fehler ({type(e).__name__}: {e})"
                f" – Zufalls-Guess als 'neues Captcha erzwingen'.",
                verbose=verbose)
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    if solver_failed:
        ans = _random_captcha()
        log(f"Captcha-OCR ({label}): Zufalls-Guess '{ans}' wird gesendet.",
            verbose=verbose)
        return ans

    # Normalisieren: lower + nur alnum. sim24 will 5 [a-z0-9].
    text = raw.strip().lower()
    text = "".join(ch for ch in text if ch.isalnum())

    if len(text) != 5 or not text.isascii():
        # Modell konnte kein 5-[a-z0-9] produzieren -> Zufalls-Guess.
        # Das ist genau der "Modell hat das Bild nicht gelesen"-Fall, den
        # du automatisch weiterrutschen lassen willst: schickt sim24 einen
        # Random-String, weist ihn ab, neuer Versuch mit neuem Bild.
        ans = _random_captcha()
        log(f"Captcha-OCR ({label}): ungueltiges Ergebnis '{raw}' -> "
            f"normalisiert '{text}' (len={len(text)}, conf={conf:.2f}) – "
            f"Zufalls-Guess '{ans}' wird gesendet.",
            verbose=verbose)
        return ans

    if conf < _OCR_MIN_CONF:
        log(f"Captcha-OCR ({label}): '{text}' (Conf {conf:.2f} < "
            f"{_OCR_MIN_CONF:.2f}) – LOW-CONF, wird trotzdem gesendet.",
            verbose=verbose)
    else:
        log(f"Captcha-OCR ({label}): '{text}' (Conf {conf:.2f})",
            verbose=verbose)
    return text


# --------------------------------------------------------------------------- #
#  Captcha anzeigen
# --------------------------------------------------------------------------- #
def show_captcha(data: bytes, ctype: str, verbose: bool,
                 label: str = "Captcha") -> str:
    """Speichert das Captcha, zeigt es und liefert die Loesung.

    Reihenfolge:
      0. automatische PyTorch-CRNN-OCR (lokal) – Standard an
      1. tkinter-Dialog (automatisch, auch im systemd-Service mit Display)
      2. Env SIM24_CAPTCHA
      3. xdg-open/termux-open (Bild oeffnen + TTY-Eingabe)
      4. Antwortdatei (Headless/systemd-Fallback)
    """
    cap_dir = _captcha_dir()
    ext = ".png"
    if "jpeg" in ctype or "jpg" in ctype:
        ext = ".jpg"
    elif "gif" in ctype:
        ext = ".gif"
    path = os.path.join(cap_dir, f"sim24_captcha_{label.replace(' ', '_')}" + ext)
    with open(path, "wb") as fh:
        fh.write(data)
    log(f"\nCaptcha gespeichert: {path}", verbose=True)

    # Spiegelung nach ~/.captcha/ + initiales .conf mit correct=None. Bild
    # verlaesst die Maschine nicht; das Archiv ist nur eine zusaetzliche
    # Sicherheitskopie, die spaeter ausgewertet werden kann (Trefferquote der
    # OCR, manuelle Korrektur, ...). Schreibfehler hier blockieren nie die
    # eigentliche Captcha-Loesung.
    archive_conf = _archive_captcha(data, ext, label)

    # 0) Automatische OCR-Loesung (lokal via PyTorch-CRNN) – Standard an.
    #    Liefert sie ein Ergebnis, wird es direkt verwendet; ist es falsch, holt
    #    der aufrufende Loop ein frisches Captcha und probiert erneut. Nur wenn
    #    OCR aus ist / nicht verfuegbar ist / nichts erkennt, geht es manuell
    #    weiter (Dialog/Env/TTY/Datei).
    ocr_answer = solve_captcha_ocr(data, ctype, verbose, label=label)
    if ocr_answer:
        log(f"Captcha automatisch erkannt (OCR): '{ocr_answer}'", verbose=True)
        _record_captcha_guess(ocr_answer)
        if archive_conf:
            log(f"Captcha-Archiv: {archive_conf}", verbose=True)
        return ocr_answer

    # 1) tkinter-Dialog (funktioniert auch im systemd-Service mit Display)
    tk_answer = _captcha_dialog_tk(data, ctype, path)
    if tk_answer:
        log(f"Captcha via Dialog eingegeben.", verbose=True)
        _record_captcha_guess(tk_answer)
        if archive_conf:
            log(f"Captcha-Archiv: {archive_conf}", verbose=True)
        return tk_answer

    # 2) Env SIM24_CAPTCHA
    env_ans = os.environ.get("SIM24_CAPTCHA")
    if env_ans:
        _record_captcha_guess(env_ans.strip())
        if archive_conf:
            log(f"Captcha-Archiv: {archive_conf}", verbose=True)
        return env_ans.strip()

    # 3) Bild oeffnen + TTY-Eingabe (interaktiver Terminal-Betrieb)
    opened = False
    for opener in ("termux-open", "xdg-open", "open"):
        if _which(opener):
            try:
                subprocess.Popen([opener, path],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                opened = True
                log(f"(geoeffnet mit {opener})", verbose=True)
                break
            except Exception:
                pass
    if not opened:
        log("Bitte Captcha-Datei manuell oeffnen und Code ablesen.",
            verbose=True)

    if sys.stdin and sys.stdin.isatty():
        try:
            tty_ans = input(f"{label} eingeben: ").strip()
            if tty_ans:
                _record_captcha_guess(tty_ans)
                if archive_conf:
                    log(f"Captcha-Archiv: {archive_conf}", verbose=True)
                return tty_ans
        except EOFError:
            pass

    # 4) Headless/systemd: auf Antwortdatei warten
    ans_file = os.path.join(cap_dir, "sim24_captcha.txt")
    try:
        if os.path.isfile(ans_file):
            os.remove(ans_file)
    except OSError:
        pass
    log(f"CAPTCHA_NEEDED: Bild={path}  ->  Loesung in {ans_file} schreiben "
        f"(warte bis 300s) ...", verbose=True)
    for _ in range(300):
        try:
            if os.path.isfile(ans_file):
                a = open(ans_file, encoding="utf-8").read().strip()
                if a:
                    try:
                        os.remove(ans_file)
                    except OSError:
                        pass
                    _record_captcha_guess(a)
                    if archive_conf:
                        log(f"Captcha-Archiv: {archive_conf}", verbose=True)
                    return a
        except OSError:
            pass
        time.sleep(1)
    fail("Captcha-Timeout – keine Eingabe erhalten.")


def _which(prog: str) -> str | None:
    for d in os.environ.get("PATH", "").split(os.pathsep):
        cand = os.path.join(d, prog)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


# --------------------------------------------------------------------------- #
#  Konfiguration / Zugangsdaten
# --------------------------------------------------------------------------- #
def _read_cred_file(p: str) -> tuple[str | None, str | None]:
    """Zugangsdaten aus JSON ({user,password}) ODER Text (user:pass) lesen."""
    with open(p, encoding="utf-8") as fh:
        s = fh.read().strip().lstrip("﻿")
    if s[:1] in "{[":
        cfg = json.loads(s)
        return (cfg.get("user") or cfg.get("alias"),
                cfg.get("password") or cfg.get("pass"))
    for line in s.splitlines():            # Textformat: user:pass
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Zeilen mit dem 2FA-Secret sind keine Zugangsdaten (siehe
        # _read_totp_file) und duerfen nicht als user:pass gelesen werden.
        if re.match(r"(?i)^(?:totp[_-]?secret|totp)\s*[:=]", line):
            continue
        if ":" in line:
            u, pw = line.split(":", 1)      # Passwort darf ':' enthalten
            return (u.strip(), pw.strip())
        return (line.strip(), None)
    return (None, None)


def _cred_file_paths(args) -> list[str]:
    """Alle Dateien, die als Zugangsdaten-Quelle in Frage kommen.

    Reihenfolge = Prioritaet: --config zuerst, dann die Defaults im
    Arbeitsverzeichnis, dann die Pfade unter ~/.config/sim24/.
    """
    cfg_paths = []
    if args.config:
        cfg_paths.append(args.config)
    cfg_paths += ["config.json", "credentials.txt",
                  os.path.expanduser("~/.config/sim24/config.json"),
                  os.path.expanduser("~/.config/sim24/credentials.txt")]
    return cfg_paths


def credential_candidates(args) -> list[tuple[str, str]]:
    """Alle vollstaendigen (user, pw)-Paare aus allen Quellen.

    Reihenfolge = so, wie sie beim Login probiert werden:
      1. das "gemischte" Paar (Benutzername aus der hoechstpriorisierten
         Quelle, Passwort aus der naechsten, die eines liefert) – das ist
         das Paar, das `load_credentials()` auch zurueckgibt, und damit
         unveraendertes Altverhalten.
      2. je Quelle das vollstaendige Paar (CLI/Env, config.json,
         credentials.txt, ~/.config/sim24/...).

    Grund: verschiedene Quellen koennen veraltete Zugangsdaten enthalten.
    Frueher verdeckte ein vollstaendiges Paar aus der ersten Datei alle
    anderen still – ein falsches Passwort in config.json hat dann ein
    korrektes in credentials.txt unerreichbar gemacht. Jetzt werden alle
    Paare der Reihe nach probiert (siehe do_login()).
    """
    env_user = args.user or os.environ.get("SIM24_USER")
    env_pw = args.password or os.environ.get("SIM24_PASS")

    file_sources: list[tuple[str, str | None, str | None]] = []
    for p in _cred_file_paths(args):
        if not p or not os.path.isfile(p):
            continue
        try:
            fu, fp = _read_cred_file(p)
        except (OSError, ValueError):
            continue
        file_sources.append((p, fu, fp))

    # 1) gemischtes Paar (Legacy-Verhalten: hoechste Prioritaet je Feld)
    mixed_user = env_user
    mixed_pw = env_pw
    for _src, fu, fp in file_sources:
        mixed_user = mixed_user or fu
        mixed_pw = mixed_pw or fp

    cands: list[tuple[str, str]] = []
    if mixed_user and mixed_pw:
        cands.append((mixed_user, mixed_pw))
    # 2) vollstaendige Paare je Quelle: Env/CLI zuerst, dann die Dateien
    if env_user and env_pw and (env_user, env_pw) not in cands:
        cands.append((env_user, env_pw))
    for _src, fu, fp in file_sources:
        if fu and fp and (fu, fp) not in cands:
            cands.append((fu, fp))
    return cands


def load_credentials(args) -> tuple[str, str]:
    user = args.user or os.environ.get("SIM24_USER")
    pw = args.password or os.environ.get("SIM24_PASS")

    cfg_paths = _cred_file_paths(args)
    for p in cfg_paths:
        if (not user or not pw) and p and os.path.isfile(p):
            try:
                fu, fp = _read_cred_file(p)
                user = user or fu
                pw = pw or fp
                log(f"Zugangsdaten aus {p}", verbose=args.verbose)
            except (OSError, ValueError) as e:
                # Immer melden: eine unlesbare Datei fuehrt sonst
                # unerklaerlich zu "Kein Benutzername angegeben".
                warn(f"Zugangsdaten: {p} unlesbar ({e}) – Rechte pruefen "
                     f"(chmod 600 + UID des Containers beachten).")

    if not user:
        try:
            user = input("sim24 Benutzername: ").strip()
        except EOFError:
            fail("Kein Benutzername angegeben.")
    if not pw:
        try:
            pw = getpass.getpass("sim24 Passwort: ")
        except EOFError:
            fail("Kein Passwort angegeben.")
    if not user or not pw:
        fail("Benutzername/Passwort fehlen.")
    return user, pw


# --------------------------------------------------------------------------- #
#  2FA / TOTP (RFC 6238)
# --------------------------------------------------------------------------- #
# sim24 sichert den Login mit einer Authentifizierungs-App ab: nach dem
# Passwort fragt sim24 einen zeitbasierten Code (TOTP, 6-stellig, 30-s-Takt,
# HMAC-SHA1 ueber Base32). Das geheime Shared Secret bekommt man bei der
# 2FA-Aktivierung im sim24-Portal (als "Schluessel"/"Secret" zum Eintragen
# in die Auth-App).
#
# Bewusst ohne pyotp: der Kern von sim24.py bleibt abhaengigkeitsfrei
# (nur Standardbibliothek), wie es im README steht.
#
# Wo das Secret liegt (Reihenfolge der Aufloesung):
#   1. --totp-secret <BASE32>
#   2. Umgebungsvariable SIM24_TOTP_SECRET
#   3. "totp_secret" (oder "totp": {...}) in config.json
#   4. Zeile "totp: <BASE32>" in credentials.txt
#
# Das Secret wird NIE ausgegeben oder geloggt.

# Feldnamen, die auf einen 2FA-Code hindeuten (Gross-/Kleinschreibung egal).
TOTP_FIELD_HINTS = (
    "2fa", "totp", "otp", "mfa", "twofactor", "two-factor", "secondfactor",
    "authcode", "authenticator", "securitycode", "sicherheitscode",
    "bestaetigungscode", "einmalcode", "onetimecode",
)

# Textbausteine, die auf eine 2FA-Seite hindeuten (fuer Felder mit
# generischem Namen wie "UserLoginType[code]").
#
# WICHTIG: "2-faktor"/"zwei-faktor" sind hier bewusst NICHT enthalten –
# die normale sim24-Login-Seite enthaelt immer den Reiter
# "Zwei-Faktor-Authentifizierung aktivieren" (das Angebot zur Aktivierung).
# Mit diesen Stichworten wuerde jede Login-Seite als 2FA-Challenge
# fehlinterpretiert.
TOTP_TEXT_HINTS = (
    "authentifizierungs-app", "authentifizierungsapp", "authenticator",
    "totp", "bestätigungscode", "bestaetigungscode", "sicherheitscode",
    "security code", "einmalcode", "one-time code", "one time code", "mfa",
)

# Feldnamen, die zum Login gehoeren und niemals das 2FA-Feld sind.
LOGIN_FIELD_NAMES = ("alias", "password", "logindata", "rememberusername",
                     "msisdn", "email", "zipcode")


def _base32_decode(secret: str) -> bytes:
    """Base32-Secret (wie von der Auth-App angezeigt) -> Bytes.

    Leerzeichen und Bindestriche werden ignoriert, die Padding wird ergaenzt
    (sim24 zeigt das Secret haeufig ohne "=").
    """
    s = re.sub(r"[\s\-]", "", secret or "").upper()
    if not s:
        raise ValueError("leeres TOTP-Secret")
    s += "=" * (-len(s) % 8)
    try:
        return base64.b32decode(s, casefold=True)
    except (ValueError, binascii.Error) as e:
        raise ValueError(f"TOTP-Secret ist kein gueltiges Base32: {e}") from e


def totp_code(secret: str, *, when: float | None = None, digits: int = 6,
              period: int = 30, algorithm: str = "SHA1") -> str:
    """TOTP-Code (RFC 6238) aus einem Base32-Secret berechnen.

    `when` ist der Unix-Zeitstempel (Default: jetzt). Der Code gilt fuer
    `period` Sekunden ab Beginn des aktuellen Zeitfensters; Auth-Apps
    akzeptieren in der Regel auch das Fenster davor/danach.
    """
    key = _base32_decode(secret)
    digestmod = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256,
                 "SHA512": hashlib.sha512}.get(algorithm.upper(), hashlib.sha1)
    counter = int((time.time() if when is None else when) // period)
    msg = counter.to_bytes(8, "big")
    digest = hmac.new(key, msg, digestmod).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF)
    return str(code % (10 ** digits)).zfill(digits)


def _read_totp_file(p: str) -> str | None:
    """TOTP-Secret aus einer Datei lesen (JSON oder Text).

    JSON:  {"totp_secret": "BASE32"}  oder  {"totp": {"secret": "BASE32", ...}}
    Text:  Zeile "totp: BASE32" bzw. "totp_secret= BASE32"

    Fehler werden NICHT verschluckt: eine unlesbare Datei (z.B. im
    Docker-Container wegen falscher Rechte) fuehrt sonst zu
    "Kein 2FA-Secret gefunden", ohne dass man die wahre Ursache sieht.
    """
    try:
        with open(p, encoding="utf-8") as fh:
            s = fh.read().strip().lstrip("﻿")
    except OSError as e:
        warn(f"2FA-Secret: {p} nicht lesbar ({e.strerror or e}) – "
             f"Rechte pruefen (chmod 600 + UID des Containers beachten).")
        return None
    if not s:
        return None
    if s[:1] in "{[":
        try:
            cfg = json.loads(s)
        except ValueError as e:
            warn(f"2FA-Secret: {p} ist kein gueltiges JSON ({e}) – "
                 f"Datei pruefen.")
            return None
        if not isinstance(cfg, dict):
            return None
        val = cfg.get("totp_secret") or cfg.get("totp")
        if isinstance(val, dict):
            val = val.get("secret")
        if isinstance(val, str) and val.strip():
            return val.strip()
        return None
    for line in s.splitlines():
        m = re.match(r"(?i)^\s*(?:totp[_-]?secret|totp)\s*[:=]\s*(\S+)\s*$",
                     line)
        if m:
            return m.group(1)
    return None


def resolve_totp_secret(args) -> str | None:
    """2FA-Secret aufloesen: CLI > Env > Dateien (wie bei den Zugangsdaten).

    Rueckgabe: das Base32-Secret oder None (dann wird kein 2FA-Code
    gesendet – der Login laeuft wie bisher).
    """
    cli = getattr(args, "totp_secret", None)
    if cli and cli.strip():
        return cli.strip()
    env = os.environ.get("SIM24_TOTP_SECRET", "").strip()
    if env:
        return env
    for p in _cred_file_paths(args):
        if not p or not os.path.isfile(p):
            continue
        sec = _read_totp_file(p)
        if sec:
            log(f"2FA-Secret aus {p}", verbose=getattr(args, "verbose", False))
            return sec
    return None


def _totp_digit_field(name: str) -> tuple[str, int] | None:
    """'totpCode_digit_3' -> ('totpCode', 3); sonst None.

    sim24 nutzt fuer den 2FA-Code ein PIN-Widget: sichtbare Felder
    "totpCode_digit_1" ... "totpCode_digit_6" und ein verstecktes
    Sammelfeld "totpCode" (das data-target des Widgets), in das die
    Ziffern zusammengefuehrt werden.
    """
    m = re.match(r"^(.+?)[_-]digit[_-]?(\d+)$", name or "", re.I)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def find_totp_field(form: HtmlForm) -> str | None:
    """Name des Eingabefelds fuer den 2FA-Code in einem Formular.

    Bevorzugt ein Feld, dessen Name/ID auf 2FA hindeutet. Captcha- und
    Token-Felder werden uebersprungen. Bei PIN-Widgets wird das
    Sammelfeld ("totpCode") bevorzugt gegenueber den einzelnen
    Ziffern-Feldern ("totpCode_digit_1" ...).
    """
    cands: list[str] = []
    for name, meta in form.field_meta.items():
        hay = (name + " " + (meta.get("id") or "")).lower()
        if "captcha" in hay or "token" in hay:
            continue
        if any(k in hay for k in TOTP_FIELD_HINTS):
            if meta.get("type") in ("text", "tel", "number", "password",
                                    None, ""):
                cands.append(name)
    for n in cands:
        if _totp_digit_field(n) is None:
            return n
    return cands[0] if cands else None


def _is_login_form(form: HtmlForm) -> bool:
    """True, wenn das Formular Benutzername-/Passwortfelder enthaelt."""
    for n in form.fields:
        low = n.lower()
        if "alias" in low or "password" in low:
            return True
    return False


def find_totp_form(page: PageParser,
                    html: str = "") -> tuple[HtmlForm, str] | None:
    """Formular + Feldname, falls die Seite einen 2FA-Schritt enthaelt.

    Primaer wird das Feld ueber den Namen erkannt. Der Fallback (Textsuche
    + genau ein leeres sichtbares Textfeld) gilt NUR fuer Formulare, die
    keine Login-Felder enthalten – sonst wuerde die normale sim24-
    Login-Seite (die immer den Reiter "Zwei-Faktor-Authentifizierung
    aktivieren" mitbringt) als 2FA-Challenge fehlinterpretiert und das
    Benutzername-Feld als Code-Feld missverstanden.
    """
    for f in page.forms:
        name = find_totp_field(f)
        if name:
            return f, name
    if html and any(k in html.lower() for k in TOTP_TEXT_HINTS):
        for f in page.forms:
            if _is_login_form(f):
                continue
            cands = [n for n, m in f.field_meta.items()
                     if m.get("type") in ("text", "tel", "number")
                     and not f.fields.get(n)
                     and "token" not in n.lower()
                     and "captcha" not in n.lower()
                     and not any(x in n.lower() for x in LOGIN_FIELD_NAMES)]
            if len(cands) == 1:
                return f, cands[0]
    return None


def _totp_form_url(base_url: str, form: HtmlForm) -> str:
    """Ziel-URL des 2FA-Formulars bestimmen."""
    action = (form.action or "").strip()
    if action:
        return urllib.parse.urljoin(base_url, action)
    # Formular ohne action-Attribut: beim Login-Formular das bekannte
    # POST-Ziel nehmen, sonst die aktuelle Seite.
    if any("alias" in n.lower() for n in form.fields):
        return LOGIN_CHECK
    return base_url


def submit_totp_step(sess: Session, resp: Response, secret: str, user: str,
                     pw: str, verbose: bool) -> Response | None:
    """2FA-Schritt ausfuehren, falls die Antwort einen enthaelt.

    Berechnet den TOTP-Code, schickt ihn mit dem Formular ab und gibt die
    neue Antwort zurueck. Rueckgabe None = die Antwort enthielt keinen
    2FA-Schritt (dann bleibt alles wie vorher).
    """
    page = parse_page(resp.text)
    found = find_totp_form(page, resp.text)
    if not found:
        return None
    form, field = found
    try:
        code = totp_code(secret)
    except ValueError as e:
        log(f"      2FA: {e}", verbose=True)
        return None
    log(f"      2FA-Schritt erkannt (Feld '{field}') – sende TOTP-Code ...",
        verbose=True)

    data = dict(form.fields)
    data[field] = code
    # PIN-Widget: die sichtbaren Einzelziffern-Felder zusaetzlich fuellen
    # (sim24 traegt den Code im versteckten Sammelfeld "totpCode", aber
    # die Einzelfelder mitzuschicken schadet nicht).
    for name in list(form.fields):
        d = _totp_digit_field(name)
        if not d:
            continue
        _base, idx = d
        if 1 <= idx <= len(code):
            data[name] = code[idx - 1]
    # Bekannte Zugangsdaten nicht leer mitschicken: das Formular wird nach
    # dem Passwort ohne Passwortwert neu gerendert.
    for name in list(data):
        if data[name]:
            continue
        low = name.lower()
        if "alias" in low:
            data[name] = user
        elif "password" in low:
            data[name] = pw
    # Submit-Button mitschicken, falls das Formular einen hat.
    for b in form.buttons:
        if b.get("name"):
            data.setdefault(b["name"], b.get("value") or "")
            break
    # Evtl. verlangt die 2FA-Seite zusaetzlich ein Captcha.
    cap_img = find_captcha_image(page)
    if cap_img and cap_img.get("src"):
        cap_field = guess_captcha_field(form)
        if cap_field and cap_field != field:
            cap_url = urllib.parse.urljoin(resp.url or LOGIN_PAGE,
                                           cap_img["src"])
            cap = sess.get(cap_url, referer=resp.url or LOGIN_PAGE,
                           tag="totp_captcha_img")
            ctype = cap.headers.get("Content-Type", "image/png")
            data[cap_field] = show_captcha(cap.body, ctype, verbose,
                                           label="2FA Captcha")

    url = _totp_form_url(resp.url or LOGIN_PAGE, form)
    return sess.post(url, data, referer=resp.url or LOGIN_PAGE,
                     tag="login_totp")


# --------------------------------------------------------------------------- #
#  Flow-Schritte
# --------------------------------------------------------------------------- #
def extract_token(html: str) -> str | None:
    m = re.search(r'name="UserLoginType\[_token\]"\s+value="([^"]+)"', html)
    if m:
        return m.group(1)
    # generischer Fallback
    m = re.search(r'UserLoginType\[_token\][^>]*value="([^"]+)"', html)
    return m.group(1) if m else None


def is_logged_in(sess: Session, resp: Response) -> bool:
    """Erkennt eine eingeloggte Session anhand mehrerer Signale.

    Hintergrund: sim24 hat den Namen des Auth-Cookies von `sw_TKN` auf
    `sw_LGN` umgestellt; je nach Login-Pfad werden Cookies zusaetzlich erst
    nach einem 302-Redirect in den Cookiejar geschrieben. Wir akzeptieren
    deshalb eine ODER-Verknuepfung aus klassischem Cookie, neuer Cookie-
    Familie (`sw_LGN` + `Bestandskunde` + `_SID`) und der textbasierten
    Heuristik (Logout-Link statt Login-Formular). So ueberleben wir die
    naechste Cookie-Rotation, solange sim24 mindestens EIN Signal liefert.
    """
    # Primaer: das alte Auth-Cookie (klassisch).
    tkn = sess.cookie("sw_TKN")
    if tkn and tkn.lower() != "null":
        return True
    # Sekundaer: die neue Cookie-Familie. sim24 setzt nach erfolgreichem
    # Login u.a. sw_LGN=1, Bestandskunde=true und eine _SID. Wenn der
    # Server uns eingeloggt hat, sind diese Cookies gesetzt.
    sw_lgn = sess.cookie("sw_LGN")
    bestandskunde = sess.cookie("Bestandskunde")
    sid = sess.cookie("_SID")
    if sw_lgn == "1":
        return True
    if bestandskunde and bestandskunde.lower() == "true" and sid:
        return True
    # Fallback: Heuristik ueber den Body. Login-Formular vorhanden =>
    # nicht eingeloggt. Logout-Link/Abmelden-Button vorhanden =>
    # eingeloggt. Greift auch dann, wenn die Cookies (noch) nicht im
    # Cookiejar stehen, die gerenderte Seite aber schon den Logged-in-
    # Zustand zeigt (passiert beim 302-Follow).
    t = resp.text.lower()
    if "userlogintype[alias]" in t:
        return False
    # Die 2FA-Seite enthaelt zwar "logout" (Logout-Timer-Div), der Login
    # ist aber noch nicht abgeschlossen. Deshalb: solange ein 2FA-Formular
    # auf der Seite steht, ist man NICHT eingeloggt.
    if find_totp_form(parse_page(resp.text), resp.text) is not None:
        return False
    if "logout" in t or "abmelden" in t:
        return True
    return False


# --------------------------------------------------------------------------- #
#  Login-Session dauerhaft halten (Cookie-Persistenz + Gueltigkeitspruefung)
# --------------------------------------------------------------------------- #
# sim24-Anmeldungen sind reine Cookies (sw_LGN, Bestandskunde, _SID, ...).
# Solange der Server die Session nicht verwirft, reicht es, den Cookiejar
# weiterzuverwenden. Ein erneuter Login kostet nicht nur Zeit – sim24 zeigt
# bei "verdaechtigen" Logins zusaetzlich ein Captcha. Ein Login pro
# Monitor-Tick wuerde also genau das Captcha-Fenster aufreissen, das wir
# vermeiden wollen.
#
# Deshalb drei Regeln:
#   1. Der Monitor haelt EINE Session (Cookiejar) fuer die gesamte Laufzeit.
#   2. Neu angemeldet wird nur, wenn der Server die Session tatsaechlich
#      verworfen hat – erkennbar daran, dass die geholte Seite wieder das
#      Login-Formular zeigt (der Server ist die Quelle der Wahrheit, nicht
#      das Cookie im Cookiejar).
#   3. Die Cookies werden zusaetzlich auf Platte gesichert, damit auch ein
#      Neustart von Prozess/Container die Anmeldung nicht unnoetig verliert.
SESSION_COOKIE_FILENAME = "cookies.json"


def session_cookie_file(args=None) -> str | None:
    """Pfad der Datei, in der die Session-Cookies persistiert werden.

    Reihenfolge:
      1. ``--cookie-file`` bzw. ``SIM24_COOKIE_FILE`` (explizit gewaehlt)
      2. ``<Verzeichnis von sim24.py>/captcha-runtime/`` – im Docker-Setup
         das gemountete Volume, bleibt also ueber Container-Neustarts weg
      3. ``~/.config/sim24/``
      4. ``/tmp/`` (ueberlebt nur Prozess-Neustarts)

    ``None`` bedeutet: keine Persistenz – die Session gilt dann nur fuer
    den laufenden Prozess.
    """
    explicit = (getattr(args, "cookie_file", None)
                or os.environ.get("SIM24_COOKIE_FILE"))
    if explicit:
        explicit = str(explicit).strip()
        if explicit.lower() in ("0", "off", "none", "false"):
            return None
        return os.path.abspath(os.path.expanduser(explicit))
    if getattr(args, "no_persist_session", False):
        return None
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (
        os.path.join(here, "captcha-runtime", SESSION_COOKIE_FILENAME),
        os.path.expanduser("~/.config/sim24/" + SESSION_COOKIE_FILENAME),
        os.path.join("/tmp", "sim24-" + SESSION_COOKIE_FILENAME),
    ):
        folder = os.path.dirname(path)
        try:
            os.makedirs(folder, exist_ok=True)
            probe = os.path.join(folder, ".sim24_write_test")
            with open(probe, "w") as fh:
                fh.write("")
            os.remove(probe)
            return path
        except OSError:
            continue
    return None


def _cookie_to_dict(c) -> dict:
    return {
        "name": c.name,
        "value": c.value,
        "domain": c.domain,
        "path": c.path,
        "secure": bool(c.secure),
        "expires": c.expires,
        "version": c.version,
        "port": c.port,
        "port_specified": bool(c.port_specified),
        "domain_specified": bool(c.domain_specified),
        "domain_initial_dot": bool(c.domain_initial_dot),
        "path_specified": bool(c.path_specified),
        "rest": dict(getattr(c, "_rest", {}) or {}),
    }


def save_session_cookies(sess: Session, path: str) -> bool:
    """Cookiejar als JSON sichern (inkl. Session-Cookies ohne Ablaufdatum).

    Wichtig: ``http.cookiejar.MozillaCookieJar`` wuerde Session-Cookies
    (z.B. ``_SID``) verwerfen – gerade die sind aber die eigentliche
    Anmeldung. Deshalb eigenes JSON-Format: ``{"cookies": [...]}``.

    Ist der Inhalt unveraendert, wird nicht neu geschrieben (der Monitor
    ruft das nach jedem Poll-Tick auf).
    """
    try:
        items = [_cookie_to_dict(c) for c in sess.jar]
        payload = json.dumps({"cookies": items}, indent=1) + "\n"
        try:
            with open(path) as fh:
                if fh.read() == payload:
                    return True        # nichts geaendert -> nichts zu tun
        except OSError:
            pass
        tmp = f"{path}.tmp"
        with open(tmp, "w") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError) as e:
        log(f"Session-Cookies nicht gesichert ({e}).", verbose=True)
        return False


def load_session_cookies(sess: Session, path: str) -> int:
    """Gesicherte Cookies in den Cookiejar zurueckspielen.

    Rueckgabe: Anzahl der geladenen Cookies (0 = keine Datei/keine Cookies).
    """
    try:
        with open(path) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return 0
    except (OSError, ValueError) as e:
        log(f"Session-Cookie-Datei nicht lesbar ({e}).", verbose=True)
        return 0
    items = data.get("cookies") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return 0
    n = 0
    for it in items:
        if not isinstance(it, dict) or not it.get("name"):
            continue
        expires = it.get("expires")
        try:
            expires = float(expires) if expires is not None else None
        except (TypeError, ValueError):
            expires = None
        try:
            c = http.cookiejar.Cookie(
                version=int(it.get("version") or 0),
                name=it["name"],
                value=it.get("value") or "",
                port=it.get("port"),
                port_specified=bool(it.get("port_specified")),
                domain=it.get("domain") or "",
                domain_specified=bool(it.get("domain_specified")),
                domain_initial_dot=bool(it.get("domain_initial_dot")),
                path=it.get("path") or "/",
                path_specified=bool(it.get("path_specified", True)),
                secure=bool(it.get("secure")),
                expires=expires,
                discard=expires is None,
                comment=None,
                comment_url=None,
                rest=dict(it.get("rest") or {}),
            )
        except (TypeError, ValueError):
            continue
        sess.jar.set_cookie(c)
        n += 1
    return n


AUTH_COOKIE_NAMES = ("sw_TKN", "sw_LGN", "Bestandskunde")


def clear_auth_cookies(sess: Session) -> None:
    """Auth-Cookies aus dem Cookiejar entfernen (vor einem echten Relogin).

    Grund: `is_logged_in()` wertet auch die Cookies im Jar aus. Haette der
    Server die Session verworfen, stehen die alten Auth-Cookies aber noch
    im Jar – ein *gescheiterter* Relogin wuerde dadurch faelschlich als
    Erfolg durchgehen. Deshalb vor dem Anmelden die Auth-Cookies rauswerfen;
    die Session-Kennung (`_SID`) bleibt erhalten (der Server vergibt beim
    Login ohnehin eine neue).
    """
    for c in list(sess.jar):
        if c.name in AUTH_COOKIE_NAMES:
            try:
                sess.jar.clear(c.domain, c.path, c.name)
            except KeyError:
                pass


def page_is_login_page(html: str, url: str | None = None) -> bool:
    """Zeigt die Antwort das (unauthentifizierte) Login-Formular?

    Das ist das verlaesslichste Signal fuer "die Session ist weg": sim24
    leitet unauthentifizierte Zugriffe auf die Login-Seite um, und nur dort
    gibt es die Felder ``UserLoginType[alias]``/``[password]``.
    """
    t = html.lower()
    if "userlogintype[alias]" in t or "userlogintype[password]" in t:
        return True
    if url:
        path = urllib.parse.urlparse(url).path.lower()
        if path in ("", "/") or "login" in path:
            # Nur mit weiteren Anzeichen – die Startseite "/" ist mehrdeutig.
            if "password" in t and ("anmeld" in t or "login" in t):
                return True
    return False


def session_is_valid(resp: Response) -> bool:
    """Ist die Session laut Server noch gueltig?

    Der Server ist die Quelle der Wahrheit: ein Cookie im Cookiejar kann
    laengst vom Server invalidiert worden sein (Session-Timeout, Logout,
    Cookie-Rotation). Deshalb zaehlt die *gerenderte Seite*: zeigt sie das
    Login-Formular oder einen 2FA-Schritt, ist die Session nicht (mehr)
    brauchbar.
    """
    html = resp.text
    if page_is_login_page(html, resp.url):
        return False
    # 2FA-Seite: der Login ist unvollstaendig -> auch keine gueltige Session.
    if find_totp_form(parse_page(html), html) is not None:
        return False
    return True


class LoginKeeper:
    """Haelt eine sim24-Anmeldung so lange wie moeglich am Leben.

    - Der Cookiejar wird ueber die gesamte Laufzeit wiederverwendet: kein
      Login pro Monitor-Tick, kein Captcha pro Tick.
    - Neu angemeldet wird nur, wenn der Server die Session verworfen hat
      (die geholte Seite zeigt wieder das Login-Formular).
    - Die Cookies werden zusaetzlich auf Platte gesichert, damit ein
      Neustart von Prozess/Container die Anmeldung nicht verliert.
    """

    def __init__(self, args, user: str, pw: str,
                 candidates: list[tuple[str, str]] | None = None,
                 totp_secret: str | None = None,
                 sess: Session | None = None,
                 force_login: bool = False):
        self.args = args
        self.verbose = bool(getattr(args, "verbose", False))
        self.user = user
        self.pw = pw
        self.candidates = candidates
        self.totp_secret = totp_secret
        self.force_login = bool(force_login)
        self.sess = sess if sess is not None else Session(
            verbose=self.verbose,
            dump_dir=getattr(args, "dump", None),
            insecure=getattr(args, "insecure", False),
        )
        self.cookie_file = session_cookie_file(args)
        self.logins = 0
        self.relogins = 0
        if self.cookie_file:
            n = load_session_cookies(self.sess, self.cookie_file)
            if n:
                log(f"{n} gespeicherte Session-Cookies geladen "
                    f"({self.cookie_file}).", verbose=True)

    # -- Cookies sichern --------------------------------------------------
    def save(self) -> None:
        if self.cookie_file:
            save_session_cookies(self.sess, self.cookie_file)

    # -- Anmeldung --------------------------------------------------------
    def login(self) -> None:
        """Meldet an (bzw. meldet neu an) und sichert die Cookies."""
        # Alte Auth-Cookies rauswerfen, damit ein gescheiterter Login nicht
        # durch die Reste der alten Session als Erfolg durchgeht.
        clear_auth_cookies(self.sess)
        do_login(self.sess, self.user, self.pw, self.verbose,
                 candidates=self.candidates, totp_secret=self.totp_secret)
        self.logins += 1
        if self.logins > 1:
            self.relogins += 1
        self.save()

    def ensure_page(self) -> Response:
        """Nachbuchseite holen und dabei eine gueltige Session sicherstellen.

        Ist die vorhandene Session noch gueltig, wird sie einfach weiter
        benutzt (kein Login, kein Captcha). Nur wenn der Server sie
        verworfen hat, wird neu angemeldet und die Seite erneut geholt.
        """
        if not self.force_login:
            r = fetch_gprs(self.sess)
            if session_is_valid(r):
                return r
            log("Session ist nicht mehr gueltig – melde mich neu an ...",
                verbose=True)
        self.login()
        return fetch_gprs(self.sess)


def _login_attempt(sess: Session, user: str, pw: str,
                   verbose: bool,
                   totp_secret: str | None = None) -> tuple[Response, bool]:
    """Ein einzelner Login-Durchlauf inkl. evtl. Captcha.

    Rueckgabe: (letzte Antwort, captcha_gesehen). Wirft KEIN fail() bei
    falschem Login – das entscheidet der aufrufende do_login, damit ein per OCR
    falsch geloestes Captcha einen frischen Versuch bekommt.
    """
    log("[1/?] Login-Seite laden ...", verbose=True)
    r = sess.get(LOGIN_PAGE, tag="login_page")
    token = extract_token(r.text)
    if not token:
        fail("CSRF-Token auf der Login-Seite nicht gefunden "
             "(Seitenstruktur geaendert?).")
    log("      Token & Session erhalten, melde an ...", verbose=True)

    captcha_seen = False
    # Vor dem Login: Captcha pruefen (sim24 zeigt teils ein Captcha VOR dem
    # Login-Formular, z.B. bei verdachtigem Login-Versuch).
    page = parse_page(r.text)
    cap_img = find_captcha_image(page)
    login_overrides = {}
    if cap_img and cap_img.get("src"):
        captcha_seen = True
        # CSRF-Token und Captcha muessen aus derselben Seiten-Renderung
        # stammen: sim24 vergibt bei JEDEM Reload ein neues Captcha (eigene
        # "n="-ID). Deshalb erst die Seite neu laden (frisches Token) und
        # DANACH das Bild dieser Seite holen und loesen. Vorher (Bild
        # loesen, dann Seite neu laden) war der Guess immer fuer ein
        # bereits ersetztes Captcha – der Login scheiterte dann grundsaetzlich.
        r = sess.get(LOGIN_PAGE, tag="login_page_after_captcha")
        token = extract_token(r.text)
        page = parse_page(r.text)
        cap_img = find_captcha_image(page)
        if cap_img and cap_img.get("src"):
            cap_url = urllib.parse.urljoin(LOGIN_PAGE, cap_img["src"])
            log("      Login-Captcha erkannt, lade Bild ...", verbose=True)
            cap = sess.get(cap_url, referer=LOGIN_PAGE, tag="login_captcha_img")
            ctype = cap.headers.get("Content-Type", "image/png")
            answer = show_captcha(cap.body, ctype, verbose, label="Login Captcha")
            field = guess_captcha_field(page.forms[0]) if page.forms else None
            if field:
                login_overrides[field] = answer

    data = {
        "UserLoginType[alias]": user,
        "UserLoginType[password]": pw,
        "UserLoginType[logindata]": "",
        "UserLoginType[_token]": token,
    }
    data.update(login_overrides)
    # 2FA, Variante A: sim24 verlangt den Code schon im Login-Formular.
    if totp_secret:
        found = find_totp_form(page, r.text)
        if found:
            data[found[1]] = totp_code(totp_secret)
            log(f"      2FA-Feld im Login-Formular erkannt "
                f"('{found[1]}') – TOTP-Code wird mitgeschickt.", verbose=True)
    r = sess.post(LOGIN_CHECK, data, referer=LOGIN_PAGE, tag="login_check")

    # sim24 schickt das Auth-Cookie teils erst auf der Redirect-Zielseite,
    # nicht im 302 selbst. Wenn unsere Erkennung nach dem POST noch
    # "nicht eingeloggt" sagt, der Server aber 302 geantwortet hat, holen
    # wir das Redirect-Ziel nach und pruefen nochmal. Damit ueberleben
    # wir den Fall, dass die Cookies-on-redirect-Strategie greift.
    if r.status in (301, 302, 303, 307, 308) and not is_logged_in(sess, r):
        loc = r.headers.get("Location") if r.headers else None
        if loc:
            target = urllib.parse.urljoin(LOGIN_CHECK, loc)
            log("      Login 302 erhalten, folge Redirect zur Pruefung ...",
                verbose=True)
            r = sess.get(target, referer=LOGIN_PAGE, tag="login_redirect_follow")

    # 2FA, Variante B: sim24 fragt den Code in einem eigenen Formular ab
    # (POST /login/2fa_check). Entscheidend ist das Vorhandensein des
    # 2FA-Formulars – NICHT is_logged_in(): die 2FA-Seite enthaelt im
    # Logout-Timer das Wort "logout" und wuerde sonst als "eingeloggt"
    # gelten, obwohl der Login noch unvollstaendig ist.
    if totp_secret:
        for _attempt in range(3):
            r_totp = submit_totp_step(sess, r, totp_secret, user, pw, verbose)
            if r_totp is None:
                break
            r = r_totp
            # Code abgelehnt? Dann steht das 2FA-Formular weiterhin da.
            if find_totp_form(parse_page(r.text), r.text) is None:
                break
            log("      2FA-Code abgelehnt – neuer Code, neuer Versuch ...",
                verbose=True)

    # Nach dem POST: evtl. nochmal Captcha (sim24 zeigt es manchmal NACH dem
    # ersten Fehlversuch).
    if not is_logged_in(sess, r):
        page2 = parse_page(r.text)
        cap_img2 = find_captcha_image(page2)
        if cap_img2 and cap_img2.get("src"):
            captcha_seen = True
            cap_url2 = urllib.parse.urljoin(LOGIN_PAGE, cap_img2["src"])
            log("      Captcha nach Login-Versuch erkannt, lade Bild ...",
                verbose=True)
            cap2 = sess.get(cap_url2, referer=LOGIN_PAGE, tag="login_captcha2_img")
            ctype2 = cap2.headers.get("Content-Type", "image/png")
            answer2 = show_captcha(cap2.body, ctype2, verbose,
                                   label="Login Captcha")
            token2 = extract_token(r.text) or token
            form2 = page2.forms[0] if page2.forms else None
            field2 = guess_captcha_field(form2) if form2 else None
            login_overrides2 = {}
            if field2:
                login_overrides2[field2] = answer2
            data2 = {
                "UserLoginType[alias]": user,
                "UserLoginType[password]": pw,
                "UserLoginType[logindata]": "",
                "UserLoginType[_token]": token2,
            }
            data2.update(login_overrides2)
            # 2FA, Variante A: auch im Captcha-Retry den Code mitschicken,
            # falls die Seite ihn verlangt.
            if totp_secret:
                found2 = find_totp_form(page2, r.text)
                if found2:
                    data2[found2[1]] = totp_code(totp_secret)
            r = sess.post(LOGIN_CHECK, data2, referer=LOGIN_PAGE,
                          tag="login_check_retry")
            # Auch nach dem Captcha-Retry: ggf. dem 302 folgen, damit
            # Cookies auf der Redirect-Seite in den Cookiejar landen,
            # bevor der Aufrufer is_logged_in prueft.
            if r.status in (301, 302, 303, 307, 308) and \
                    not is_logged_in(sess, r):
                loc2 = r.headers.get("Location") if r.headers else None
                if loc2:
                    target2 = urllib.parse.urljoin(LOGIN_CHECK, loc2)
                    log("      Login 302 (Retry) erhalten, folge Redirect ...",
                        verbose=True)
                    r = sess.get(target2, referer=LOGIN_PAGE,
                                 tag="login_redirect_follow_retry")
            # 2FA, Variante B: auch nach dem Captcha-Retry kann noch ein
            # 2FA-Schritt kommen.
            if totp_secret and not is_logged_in(sess, r):
                r_totp2 = submit_totp_step(sess, r, totp_secret, user, pw,
                                           verbose)
                if r_totp2 is not None:
                    r = r_totp2

    return r, captcha_seen


def _login_pair(sess: Session, user: str, pw: str,
                verbose: bool,
                totp_secret: str | None = None) -> tuple[Response | None, bool]:
    """Login mit genau einem (Benutzername, Passwort)-Paar.

    Rueckgabe: (erfolgreiche Antwort oder None, ob ein Captcha im Spiel
    war). Wirft bewusst KEIN fail() – die aufrufende Funktion entscheidet,
    ob ein weiteres Paar probiert wird.
    """
    # War ein Captcha im Spiel und ist die OCR aktiv, lohnt sich ein erneuter
    # Versuch mit frischem Captcha (eine OCR-Lesung kann danebenliegen). Ohne
    # Captcha bzw. ohne OCR bleibt es beim bisherigen Ein-Versuch-Verhalten.
    attempts = captcha_ocr_attempts()
    r = None
    captcha_any = False
    for i in range(1, attempts + 1):
        r, captcha_seen = _login_attempt(sess, user, pw, verbose, totp_secret)
        captcha_any = captcha_any or captcha_seen
        logged_in = is_logged_in(sess, r)
        # Bewertung des soeben in _login_attempt -> show_captcha archivierten
        # Captchas: Wenn der Login klappt, war das Captcha (sofern eins im Spiel
        # war) gueltig; wenn er scheitert UND ein Captcha gesehen wurde, war es
        # mit hoher Wahrscheinlichkeit falsch. Sonst bleibt correct=None.
        if captcha_seen:
            _mark_last_captcha_correct(logged_in)
        if logged_in:
            log("      Login OK.", verbose=True)
            return r, captcha_any
        if not (captcha_seen and i < attempts):
            break
        log(f"      Login fehlgeschlagen (Captcha evtl. falsch) – neuer "
            f"Versuch {i + 1}/{attempts} mit frischem Captcha ...", verbose=True)
        time.sleep(1)
    return None, captcha_any


def do_login(sess: Session, user: str, pw: str, verbose: bool,
             candidates: list[tuple[str, str]] | None = None,
             totp_secret: str | None = None) -> Response:
    """Einloggen; optional weitere Zugangsdaten-Paare als Fallback.

    `candidates` (siehe credential_candidates()) enthaelt alternative
    (Benutzername, Passwort)-Paare aus anderen Quellen. Sie werden
    probiert, falls das erste Paar nicht funktioniert – so verdeckt ein
    veraltetes Passwort in config.json nicht mehr ein korrektes in
    credentials.txt (oder umgekehrt).

    `totp_secret` (Base32) aktiviert die 2FA-Stufe: sim24 fragt dann
    zeitbasierten Code ab, den sim24.py selbst berechnet.
    """
    pairs: list[tuple[str, str]] = [(user, pw)]
    for c in (candidates or []):
        if c and c not in pairs:
            pairs.append(c)
    last_captcha = False

    for idx, (u, p) in enumerate(pairs):
        r, captcha_any = _login_pair(sess, u, p, verbose, totp_secret)
        if r is not None:
            return r
        last_captcha = last_captcha or captcha_any
        if idx + 1 < len(pairs):
            log(f"      Login fehlgeschlagen – versuche naechste "
                f"Zugangsdaten-Quelle ({len(pairs) - idx - 1} weitere) ...",
                verbose=True)

    # Fehlermeldung so praezise wie moeglich: ein fehlgeschlagener Login
    # mit Captcha im Spiel ist fast immer eine Fehl-OCR, nicht ein
    # falsches Passwort.
    msg = "Login fehlgeschlagen – "
    if last_captcha:
        msg += ("vermutlich wurde das Captcha nicht richtig erkannt (OCR) "
                "oder das Passwort ist falsch; ")
    if totp_secret:
        msg += ("2FA ist aktiv: Secret/Code pruefen und die Uhrzeit des "
                "Containers kontrollieren (docker compose run --rm sim24 date)")
    else:
        msg += "Benutzername/Passwort pruefen"
    fail(msg)
    return None  # unerreichbar (fail() beendet den Prozess)


def fetch_gprs(sess: Session) -> Response:
    log("[2/?] Nachbuchseite laden ...", verbose=True)
    return sess.get(GPRS_PAGE, referer=BASE + "/", tag="gprs_page")


# Heuristische Statuserkennung auf der GPRS-Seite.
def describe_status(html: str) -> str:
    t = re.sub(r"<[^>]+>", " ", html)
    t = re.sub(r"\s+", " ", t)
    bits = []
    for pat in (r"(\d+[.,]?\d*\s*(?:GB|MB)[^.]{0,40}(?:verbrauch|genutzt|"
                r"verbleib|verf[uü]gbar)[^.]{0,40})",
                r"((?:verbleib|verf[uü]gbar)[^.]{0,30}\d+[.,]?\d*\s*(?:GB|MB))"):
        for m in re.finditer(pat, t, re.I):
            bits.append(m.group(1).strip())
    seen, out = set(), []
    for b in bits:
        if b not in seen:
            seen.add(b)
            out.append(b)
    return " | ".join(out[:6]) if out else "(kein Verbrauch erkannt)"


def booking_state(page: PageParser) -> str:
    if resolve_click(page, "buchen", "nachbuch", "nachladen",
                     "mehr volumen", "2 gb", "datenpaket"):
        return "active"
    if has_disabled_button(page, "buchen", "nachbuch", "nachladen",
                           "mehr volumen", "2 gb", "datenpaket"):
        return "disabled"
    return "unknown"


def booking_state_text(state: str) -> str:
    if state == "active":
        return "JA"
    if state == "disabled":
        return "nein (Button derzeit deaktiviert – noch Datenvolumen vorhanden)"
    if state == "logged_out":
        return "nein (Session abgelaufen)"
    return "nein/unklar"


def monitor_log(msg: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {msg}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- #
#  Speedtest (Drosselungserkennung per Downloadrate)
# --------------------------------------------------------------------------- #
# Nutzt curl (wie wlan-failback.sh) statt Cloudflare urllib:
# - liefert %{size_download} und %{time_total} direkt, keine Chunk-Summe noetig
# - Accept-Encoding identity vermeidet Decompression-Overhead
# - Cache-Bust verhindert CDN-Caching
SPEEDTEST_URL = "https://speed.cloudflare.com/__down"
SPEEDTEST_BYTES = 2_097_152          # 2 MB Testlaenge (wie wlan-failback.sh)
SPEEDTEST_TIMEOUT = 20                # Sekunden (curl --max-time)
# Harter Python-Backstop ueber das curl-eigene --max-time hinaus: falls curl
# auf einer kaputten/gedrosselten Leitung selbst haengt (TLS-Handshake, DNS),
# wird der Subprozess nach max_seconds + dieser Reserve sicher abgeschossen,
# damit der Monitor-Loop nie dauerhaft einfriert.
SPEEDTEST_HARD_TIMEOUT_MARGIN = 10    # Sekunden


def measure_speed_mbps(url: str | None = None, *,
                        threshold: float | None = None,
                        max_bytes: int = SPEEDTEST_BYTES,
                        max_seconds: float = SPEEDTEST_TIMEOUT,
                        insecure: bool = False) -> float | None:
    """Misst die Downloadrate in Mbit/s per curl. None = Messung nicht moeglich.

    Liest die URL aus dem Argument, dem --speedtest-url CLI-Argument oder dem
    Default SPEEDTEST_URL. Das Cache-Bust per Timestamp verhindert, dass ein
    vorgeschalteter Proxy die Messung verfaelscht.

    Curl-Aufruf wie in wlan-failback.sh (gleiche Flags, gleiche Messstrecke),
    aber mit zwei bewussten Abweichungen, die fuer den Dauerlauf wichtig sind:

    1. Teil-Download bei Timeout wird ausgewertet statt verworfen.
       curl schreibt `%{size_download} %{time_total}` auch dann, wenn es per
       `--max-time` abgebrochen wird (Exit 28). Auf einer gedrosselten
       sim24-Leitung (~64 kbit/s) laedt der 2-MB-Test in 20 s NIE komplett –
       genau dann liefert der Teil-Download die niedrige Rate, die die
       Drosselung beweist. Frueher warf `check_output` hier `CalledProcessError`
       und die Messung wurde als "nicht auswertbar" weggeworfen, sodass der
       Monitor auf gedrosselter Leitung nie gebucht hat.
    2. Harter Python-Timeout als Backstop ueber curls `--max-time` hinaus,
       damit ein haengender curl-Prozess den Monitor-Loop nicht einfriert
       ("nur eine Messung, dann nichts mehr").

    stdout enthaelt dank `--output /dev/null` ausschliesslich die `--write-out`-
    Werte; stderr wird separat gehalten, damit die Auswertung der Zahlen nicht
    durch curls Fehlermeldung verschmutzt wird (anders als das `2>&1` im
    Bash-Original, das dort egal ist, weil bash bei Timeout gar nicht parst).
    """
    target = url or SPEEDTEST_URL
    cache_bust = time.time_ns() // 1_000_000
    full_url = f"{target}?bytes={max_bytes}&cacheBust={cache_bust}"

    # curl --max-time wie in wlan-failback.sh (max_seconds = SPEEDTEST_TIMEOUT = 20)
    curl_max_time = str(int(max_seconds))

    cmd = [
        "curl", "-L", "--silent", "--show-error",
        "--max-time", curl_max_time,
        "--output", "/dev/null",
        "--write-out", "%{size_download} %{time_total}",
    ]
    if insecure:
        cmd.append("--insecure")

    # Python-Backstop strikt groesser als curls eigenes --max-time: normal beendet
    # curl sich nach max_seconds selbst; nur ein haengender curl wird hier gekillt.
    hard_timeout = int(max_seconds) + SPEEDTEST_HARD_TIMEOUT_MARGIN

    try:
        proc = subprocess.run(
            cmd + [full_url],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=hard_timeout,
        )
    except subprocess.TimeoutExpired:
        # curl hat trotz --max-time nicht reagiert und wurde abgeschossen –
        # ohne diesen Backstop wuerde der Monitor-Loop hier dauerhaft einfrieren.
        monitor_log(f"Speedtest: curl reagierte nicht binnen {hard_timeout}s "
                    "und wurde abgebrochen.")
        return None
    except OSError as e:
        # z.B. curl nicht installiert / nicht im PATH (haeufig im systemd-Service)
        monitor_log(f"Speedtest: curl nicht ausfuehrbar ({e}).")
        return None

    # curl schreibt die --write-out-Werte auch bei Exit != 0 (z.B. 28 = Timeout)
    # nach stdout. Genau dieser Teil-Download macht die Drosselung messbar.
    parts = proc.stdout.strip().split()
    if len(parts) >= 2:
        try:
            bytes_down = float(parts[0])
            time_total = float(parts[1])
        except (ValueError, IndexError):
            bytes_down = time_total = 0.0
        if bytes_down > 0 and time_total > 0:
            return bytes_down * 8 / time_total / 1_000_000

    # Keine verwertbaren Bytes -> echtes Verbindungsproblem (kein DNS, kein
    # Connect, 0 Byte). Den Rueckmeldetext von curl (stderr) loggt der
    # Monitor-Aufrufer als "nicht auswertbar"; hier nur None zurueckgeben.
    return None


def submit_form(sess: Session, form: HtmlForm, current_url: str,
                overrides: dict | None, button_label: str | None,
                tag: str, include_button: bool = False) -> Response:
    action = urllib.parse.urljoin(current_url, form.action or current_url)
    data = dict(form.fields)
    # Button-Wert nur mitsenden, wenn das Formular per echtem Klick (nicht per
    # JS .submit()) abgeschickt wird – submitForm() in der Seiten-JS sendet ihn
    # NICHT mit. include_button steuert das.
    if include_button:
        chosen = None
        if button_label:
            for b in form.buttons:
                lab = (b.get("label") or b.get("value") or "").lower()
                if button_label.lower() in lab and b.get("name"):
                    chosen = b
                    break
        if chosen is None:
            for b in form.buttons:
                if b.get("name"):
                    chosen = b
                    break
        if chosen and chosen.get("name"):
            data[chosen["name"]] = chosen.get("value", "")
    if overrides:
        data.update(overrides)
    if form.method == "get":
        sep = "&" if "?" in action else "?"
        return sess.get(action + sep + urllib.parse.urlencode(data, doseq=True),
                        referer=current_url, tag=tag)
    return sess.post(action, data, referer=current_url, tag=tag)


def book_once(sess: Session, args) -> int:
    """Ein einzelner Nachbuch-Durchlauf (Session muss eingeloggt sein).

    Rueckgabe: 0 = Erfolg, 2 = kein 'Buchen' (nicht moeglich),
    3 = kein 'Aktivieren'-Dialog, 4 = Aktivieren fehlgeschlagen MIT
    Captcha-Reject (Antwort enthaelt ein neues Captcha-Bild; loest den
    OCR-Retry-Loop aus), 5 = Aktivieren ohne eindeutiges Ergebnis und ohne
    Captcha-Hinweis (z.B. ungewoehnlicher HTTP-Status). Wirft hier KEIN
    sys.exit, damit die Mehrfach-Schleife sauber weiterlaufen bzw.
    zusammenfassen kann.
    """
    verbose = args.verbose
    r = fetch_gprs(sess)
    log("      Status: " + describe_status(r.text), verbose=True)
    page = parse_page(r.text)

    cur_url = r.url
    current_path = urllib.parse.urlparse(cur_url).path or \
        "/mytariff/invoice/showGprsDataUsage"

    # ---- Schritt "Buchen" -> Bestaetigungsdialog laden -------------------
    # Mehrere Needles fuer Resilienz gegen Text-Renames auf der sim24-Seite.
    click = resolve_click(page, "buchen", "nachbuch", "nachladen",
                          "mehr volumen", "2 gb", "datenpaket")
    if click is None:
        if has_disabled_button(page, "buchen", "nachbuch", "nachladen",
                               "mehr volumen", "2 gb", "datenpaket"):
            log("Nachbuchen aktuell nicht moeglich: 'Buchen' ist deaktiviert "
                "(du hast derzeit noch Datenvolumen).", verbose=True)
        else:
            _no_booking_diag(page, r, args)
        return 2
    kind, url, form = click
    if form is None and kind in ("ajax", "submit"):
        # Mehrere moegliche Feldnamen fuer den Service-/Package-Code, weil
        # sim24 diesen Bezeichner zwischen Releases umbenannt hat
        # (servicecode / packagecode / productcode / tariffoption /
        # optioncode). Die alte Logik suchte nur nach "servicecode" und
        # fiel still auf das erste Formular zurueck.
        code_needles = ("servicecode", "packagecode", "productcode",
                        "tariffoption", "optioncode")
        form = next(
            (f for f in page.forms
             if any(any(n in fname.lower() for n in code_needles)
                    for fname in f.fields)),
            None,
        )
        if form is None:
            form = page.forms[0] if page.forms else None
    if form is None:
        _no_booking_diag(page, r, args)
        return 2
    log("[3/5] 'Buchen' – Bestaetigungsdialog laden ...", verbose=True)
    if kind == "ajax":
        r = ajax_post(sess, urllib.parse.urljoin(cur_url, url), form.fields,
                      current_path, cur_url, "buchen_ajax")
        dlg_html, _red = ajax_body(r)
    elif kind == "submit":
        r = submit_form(sess, form, cur_url, None, None, "buchen_submit")
        dlg_html = r.text
    else:  # link
        r = sess.get(urllib.parse.urljoin(cur_url, url), referer=cur_url,
                     tag="buchen_link")
        dlg_html = r.text
    dlg = parse_page(dlg_html)

    # ---- Schritt "Aktivieren" (+ evtl. Captcha) --------------------------
    # Mehrere Needles fuer Resilienz gegen Text-Renames auf dem Bestaetigungs-
    # dialog. Greift sowohl deutsche Umlaute (bestätigen) als auch ASCII-
    # Fallback (bestaetigen) und kostenpflichtige Varianten.
    click = resolve_click(dlg, "aktivier", "bestätig", "bestaetig",
                          "verbindlich", "kostenpflichtig", "jetzt kaufen",
                          "jetzt buchen", "verbindlich buchen")
    if click is None:
        if booking_success(dlg_html):
            return _ok(sess, gegencheck=False)
        _no_activate_diag(dlg, r, args)
        return 3
    kind, url, form = click
    if form is None:
        form = dlg.forms[0] if dlg.forms else None
    if form is None:
        _no_activate_diag(dlg, r, args)
        return 3

    overrides = {}
    cap_img = find_captcha_image(dlg)
    if cap_img and cap_img.get("src"):
        cap_url = urllib.parse.urljoin(cur_url, cap_img["src"])
        log("[4/5] Captcha erforderlich, lade Bild ...", verbose=True)
        cap = sess.get(cap_url, referer=cur_url, tag="captcha_img")
        ctype = cap.headers.get("Content-Type", "image/png")
        answer = show_captcha(cap.body, ctype, verbose, label="Aktivieren Captcha")
        field = guess_captcha_field(form) or "captcha"
        log(f"      Captcha-Feld: {field}", verbose=verbose)
        overrides[field] = answer
    else:
        log("[4/5] Kein Captcha noetig.", verbose=True)

    log("[5/5] 'Aktivieren' – Datenvolumen buchen ...", verbose=True)
    if kind == "ajax":
        r = ajax_post(sess, urllib.parse.urljoin(cur_url, url), form.fields,
                      current_path, cur_url, "aktivieren_ajax", overrides)
        res_html, red = ajax_body(r)
    elif kind == "submit":
        r = submit_form(sess, form, cur_url, overrides, None, "aktivieren_submit")
        res_html, red = r.text, None
    else:
        u = urllib.parse.urljoin(cur_url, url)
        if overrides:
            u += ("&" if "?" in u else "?") + urllib.parse.urlencode(overrides)
        r = sess.get(u, referer=cur_url, tag="aktivieren_link")
        res_html, red = r.text, None

    res_page = parse_page(res_html)
    if not (red or booking_success(res_html)) and find_captcha_image(res_page):
        log("✗ Captcha falsch oder abgelaufen – Durchlauf verworfen.",
            verbose=True)
        # rc=4 ist die zuverlaessige "nicht gebucht"-Marke: die Antwort
        # enthaelt ein frisches Captcha-Bild, also hat sim24 die Buchung
        # aktiv abgelehnt. Nur dieser Pfad loest den OCR-Retry aus.
        return 4
    if red or booking_success(res_html):
        return _ok(sess, extract_fragment_message(res_html), gegencheck=False)
    if r.status in (200, 302):
        log("\nHinweis: Erfolg nicht eindeutig bestaetigt – Serverantwort:",
            verbose=True)
        return _ok(sess, extract_fragment_message(res_html), gegencheck=False)
    # Antwort hat weder Captcha noch ein klares Positiv/Negativ-Signal
    # und der HTTP-Status ist auch unbrauchbar. Vorher landete das pauschal
    # in rc=4, was den OCR-Retry-Loop dazu brachte, beliebige Fehllesungen
    # immer wieder neu zu befeuern. Wir splitten den Pfad auf: rc=5 heisst
    # "kein klares Buchungs-Ergebnis, OCR-Retry lohnt nicht". Der
    # aufrufende Loop beendet die Schleife genauso wie bei rc=2, loest
    # aber KEINEN frischen Captcha-Versuch aus.
    log("✗ Aktivieren ohne eindeutiges Ergebnis (HTTP %d) – breche ab, "
        "kein Captcha-Retry." % r.status, verbose=True)
    return 5


# Absolute Obergrenze pro Trigger im unbegrenzten Modus (--count 0). Schuetzt
# vor Endlosschleifen, falls die Erfolgserkennung faelschlich 0 liefert, obwohl
# sim24 gar nicht bucht.
BOOKING_HARD_CAP = 200


def _book_once_with_captcha_retry(sess: Session, args) -> int:
    """book_once mit automatischer Captcha-Wiederholung (nur bei aktiver OCR).

    rc==4 ('Captcha falsch/abgelaufen' bzw. 'Aktivieren fehlgeschlagen')
    bedeutet zuverlaessig 'nicht gebucht' – book_once gibt 4 nur zurueck, wenn
    in der Antwort wieder ein Captcha steht oder der HTTP-Status untauglich ist,
    nie nach einer (auch nur vermuteten) erfolgreichen Buchung. Darum ist ein
    erneuter Durchlauf mit frischem Captcha gefahrlos (keine Doppelbuchung).
    Netzfehler reicht die Funktion unveraendert an den aufrufenden Loop weiter.

    Nach jedem book_once wird das gerade in show_captcha() archivierte Captcha
    im ~/.captcha/-Archiv bewertet: rc==0 -> correct=True, rc==4 ->
    correct=False. Andere rc-Werte (z.B. 2 = 'Buchen' inaktiv, 5 =
    'Aktivieren ohne eindeutiges Ergebnis') lassen keine Aussage ueber das
    Captcha zu -> correct=None (unveraendert). Der OCR-Retry-Loop feuert
    ausschliesslich auf rc==4; rc==5 beendet die Schleife sofort, um
    sinnlose Captcha-Wiederholungen zu vermeiden, wenn sim24 gar kein
    Captcha-Signal zurueckgibt.
    """
    attempts = captcha_ocr_attempts()
    rc = 4
    for a in range(1, attempts + 1):
        rc = book_once(sess, args)
        if rc == 0:
            _mark_last_captcha_correct(True)
        elif rc == 4:
            _mark_last_captcha_correct(False)
        # rc 2/3/Netzfehler: keine Aussage ueber das Captcha -> None beibehalten
        if rc != 4 or a >= attempts:
            return rc
        log(f"Captcha evtl. falsch (Code 4) – neuer Buchungsversuch "
            f"{a + 1}/{attempts} mit frischem Captcha ...", verbose=True)
        time.sleep(1)
    return rc


def run_booking_loop(sess: Session, args, *,
                     raise_on_network_error: bool = False) -> tuple[int, int]:
    count = getattr(args, "count", 1)
    count = 1 if count is None else count
    unlimited = count <= 0
    if unlimited:
        count = BOOKING_HARD_CAP
    multi = unlimited or count > 1
    delay = max(0.0, getattr(args, "delay", 1.0) or 0.0)
    ok = 0
    rc = 0
    for i in range(1, count + 1):
        if multi:
            total = "unbegrenzt" if unlimited else str(count)
            log(f"\n========== Buchung {i}/{total} ==========", verbose=True)
        try:
            rc = _book_once_with_captcha_retry(sess, args)
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                ssl.SSLError):
            if raise_on_network_error or not multi:
                raise          # Einzellauf/Monitor darf selbst wiederholen
            log(f"Netzfehler im Durchlauf {i} – Schleife beendet "
                "(Doppelbuchung vermeiden).", verbose=True)
            break
        if rc == 0:
            ok += 1
        elif rc == 2:
            log("Nachbuchen aktuell nicht (mehr) moeglich – Schleife beendet.",
                verbose=True)
            break
        else:
            log(f"Durchlauf {i} fehlgeschlagen (Code {rc}) – Schleife beendet.",
                verbose=True)
            break
        if i < count:
            time.sleep(delay)
    else:
        if unlimited:
            log(f"Sicherheitsgrenze von {BOOKING_HARD_CAP} Buchungen pro "
                "Trigger erreicht – Schleife beendet.", verbose=True)

    if multi:
        if unlimited:
            log(f"\n==> {ok} Buchung(en) erfolgreich.", verbose=True)
        else:
            log(f"\n==> {ok}/{count} Buchung(en) erfolgreich.", verbose=True)
    try:   # finaler Gesamtstand (Gutschrift ggf. mit kurzer Verzoegerung)
        r = sess.get(GPRS_PAGE, referer=BASE + "/")
        log("Aktueller Stand: " + describe_status(r.text), verbose=True)
    except Exception:
        pass
    return ok, (0 if ok > 0 else (rc or 1))


def do_book(sess: Session, args) -> int:
    user, pw = load_credentials(args)
    keeper = LoginKeeper(args, user, pw,
                         candidates=credential_candidates(args),
                         totp_secret=resolve_totp_secret(args), sess=sess,
                         force_login=getattr(args, "force_login", False))
    # ensure_page() stellt sicher, dass eine gueltige Session vorliegt
    # (neu angemeldet wird nur, wenn sim24 die Session verworfen hat).
    keeper.ensure_page()
    _ok, rc = run_booking_loop(keeper.sess, args)
    keeper.save()
    return rc


def booking_success(html: str) -> bool:
    t = html.lower()
    # Captcha-Reject muss VOR anderen Matches geprueft werden: sim24 sendet
    # bei falschem Captcha trotzdem den vollstaendigen Bestaetigungsdialog
    # zurueck, in dem Marketing-Text wie "datenpaket buchen" vorkommt. Ohne
    # expliziten Reject-Match wuerde booking_success fälschlich True liefern.
    captcha_reject = (
        "der eingegebene code ist nicht korrekt",
        "captcha ist nicht korrekt",
        "code ist nicht korrekt",
        "sicherheitscode ist nicht",
        "ungültiger code", "ungueltiger code",
        "formerrorsdialog",
    )
    if any(c in t for c in captcha_reject):
        return False
    pos = ("erfolgreich", "wurde gebucht", "wurde aktiviert",
           "erfolgreich nachgebucht", "wurde hinzugef", "gebucht.",
           "aktiviert.", "vielen dank", "gutgeschrieben",
           "steht zur verf", "wurde dir",
           # sim24 bestaetigt eine Nachbuchung so:
           "in bearbeitung", "dein auftrag", "auftrag ist in",
           "isconfirmed", "erfolgreich beauftragt")
    neg = ("fehlgeschlagen", "nicht möglich", "nicht moeglich", "fehler bei",
           "ungültig", "ungueltig", "konnte nicht")
    if any(n in t for n in neg):
        return False
    return any(p in t for p in pos)


def _no_booking_diag(page: PageParser, r: Response, args) -> None:
    print("\nKein 'Buchen'-Element gefunden. Moegliche Gruende:", file=sys.stderr)
    print(" - Nachbuchen aktuell nicht moeglich (Kontingent/Zeitfenster), oder",
          file=sys.stderr)
    print(" - die Seitenstruktur weicht ab.", file=sys.stderr)
    print("Status:", describe_status(r.text), file=sys.stderr)
    _dump_candidates(page)
    if not args.dump:
        print("Tipp: erneut mit  --dump out/  ausfuehren und out/ teilen.",
              file=sys.stderr)


def _no_activate_diag(page: PageParser, r: Response, args) -> None:
    print("\nKein 'Aktivieren'-Dialog gefunden.", file=sys.stderr)
    _dump_candidates(page)
    if not args.dump:
        print("Tipp: erneut mit  --dump out/  ausfuehren und out/ teilen.",
              file=sys.stderr)


def _dump_candidates(page: PageParser) -> None:
    print("  Gefundene Formulare:", file=sys.stderr)
    for f in page.forms:
        print("   ", repr(f), file=sys.stderr)
    btn_links = [a for a in page.links
                 if a.get("text") and len(a["text"]) < 40]
    print("  Einige Links:", file=sys.stderr)
    for a in btn_links[:25]:
        print(f"    [{a['text']}] -> {a.get('href')}"
              + (f"  onclick={a['onclick'][:60]}" if a.get("onclick") else ""),
              file=sys.stderr)


def do_status(sess: Session, args) -> int:
    user, pw = load_credentials(args)
    keeper = LoginKeeper(args, user, pw,
                         candidates=credential_candidates(args),
                         totp_secret=resolve_totp_secret(args), sess=sess,
                         force_login=getattr(args, "force_login", False))
    r = keeper.ensure_page()
    page = parse_page(r.text)
    print("Datenstatus:", describe_status(r.text))
    print("Nachbuchen moeglich:", booking_state_text(booking_state(page)))
    if args.verbose:
        _dump_candidates(page)
    return 0


def do_totp(args) -> int:
    """Aktuellen 2FA-Code ausgeben (Diagnose des Secrets)."""
    secret = resolve_totp_secret(args)
    if not secret:
        fail("Kein 2FA-Secret gefunden – setze --totp-secret, "
             "SIM24_TOTP_SECRET oder 'totp_secret' in der config.json.")
    try:
        code = totp_code(secret)
    except ValueError as e:
        fail(f"2FA-Secret unbrauchbar: {e}")
        return 1
    left = 30 - int(time.time() % 30)
    print(f"2FA-Code: {code}   (noch {left}s gueltig)")
    return 0


def do_login_only(sess: Session, args) -> int:
    user, pw = load_credentials(args)
    keeper = LoginKeeper(args, user, pw,
                         candidates=credential_candidates(args),
                         totp_secret=resolve_totp_secret(args), sess=sess,
                         force_login=getattr(args, "force_login", False))
    # ensure_page() meldet nur dann an, wenn die Session (aus der
    # Cookie-Datei oder dem laufenden Prozess) nicht mehr gilt.
    keeper.ensure_page()
    # Zeige den ersten verfuegbaren Auth-Cookie. sim24 hat den Namen von
    # `sw_TKN` auf `sw_LGN` umgestellt; damit eine Diagnose nicht jedes Mal
    # `n/a` ausgibt, suchen wir der Reihe nach alle bekannten Namen.
    auth_names = ("sw_TKN", "sw_LGN", "Bestandskunde", "_SID")
    for name in auth_names:
        val = sess.cookie(name)
        if val:
            print(f"Login OK. {name} = {val[:12]} ...")
            return 0
    print("Login OK. (kein Auth-Cookie im Cookiejar gefunden)")
    return 0


def wait_for_booking(sess: Session, *, timeout: float | None, delay: float,
                      first_resp: Response | None = None) -> str:
    """Laedt die Nachbuchseite wiederholt neu, bis 'Buchen' aktiv ist.

    sim24 schaltet den Button nach einer Drosselung manchmal erst verzoegert frei
    (der Server aktualisiert das Volumen langsamer, als die Datenbremse greift).
    Diese Funktion refresht die Seite, bis `booking_state` `active` meldet oder das
    Zeitbudget `timeout` aufgebraucht ist. `timeout=None` wartet ohne Zeitlimit.

    `first_resp` ist eine bereits geholte Antwort derselben Seite – sie spart
    einen Request, wenn der Aufrufer die Seite direkt davor schon geladen hat.

    Rueckgabe: der zuletzt gesehene Zustand (`active`, `disabled`, `unknown`
    oder `logged_out` – letzteres heisst: die Session ist waehrend des
    Wartens abgelaufen, der Aufrufer soll neu anmelden).
    Netzfehler werden zur Behandlung an den Aufrufer weitergereicht.
    """
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    pause = max(0.5, delay)
    attempt = 0
    state = "unknown"
    while True:
        attempt += 1
        if attempt == 1 and first_resp is not None:
            r = first_resp
        else:
            r = fetch_gprs(sess)
        # Session unterwegs abgelaufen? Dann bringt weiteres Warten nichts –
        # der Aufrufer muss neu anmelden.
        if page_is_login_page(r.text, r.url):
            return "logged_out"
        state = booking_state(parse_page(r.text))
        if state == "active":
            if attempt > 1:
                monitor_log(f"'Buchen' ist aktiv (nach {attempt} Versuch(en)) – buche jetzt.")
            return "active"
        if deadline is None:
            wait = pause
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return state
            wait = min(pause, remaining)
        monitor_log(f"'Buchen' noch nicht aktiv ({booking_state_text(state)}); "
                    f"aktualisiere in {wait:.0f}s erneut (Versuch {attempt}).")
        time.sleep(wait)


def do_monitor(args) -> int:
    user, pw = load_credentials(args)
    # Alternative Zugangsdaten-Paare (config.json, credentials.txt, ...):
    # Falls das erste Paar nicht funktioniert, wird das naechste probiert.
    cred_candidates = credential_candidates(args)
    totp_secret = resolve_totp_secret(args)
    interval = max(1.0, getattr(args, "interval", 20.0) or 20.0)
    cooldown = max(0.0, getattr(args, "cooldown", 180.0) or 0.0)
    threshold = max(0.0, getattr(args, "speed_threshold", 1.0) or 0.0)
    st_url = getattr(args, "speedtest_url", None) or SPEEDTEST_URL
    st_bytes = max(1,
                   int(getattr(args, "speedtest_bytes", SPEEDTEST_BYTES)
                       or SPEEDTEST_BYTES))
    st_seconds = max(1.0, getattr(args, "speedtest_seconds", SPEEDTEST_TIMEOUT)
                     or SPEEDTEST_TIMEOUT)
    raw_at = getattr(args, "activate_timeout", None)
    activate_timeout = None if raw_at is None or raw_at < 0 else max(0.0, raw_at)
    refresh_delay = max(0.5, getattr(args, "refresh_delay", 5.0) or 5.0)

    raw_count = getattr(args, "count", None)
    args.count = 0 if raw_count is None or raw_count <= 0 else raw_count
    if args.count <= 0:
        cap_txt = "bis Nachbuchen nicht mehr moeglich"
    else:
        cap_txt = f"max. {args.count} pro Speedtest-Trigger"

    if activate_timeout is None:
        wait_txt = "warte ohne Zeitlimit auf aktiven Button"
    elif activate_timeout > 0:
        wait_txt = f"warte bis {activate_timeout:g}s auf aktiven Button"
    else:
        wait_txt = "ohne Warten auf den Button"
    monitor_log(
        f"Monitor gestartet: Speedtest alle {interval:g}s, "
        f"Schwelle {threshold:g} Mbit/s, Buchungen {cap_txt}, {wait_txt}."
    )
    if getattr(args, "drain_on_throttle", False):
        monitor_log("Hinweis: --drain-on-throttle ist jetzt Standard.")
    monitor_log(f"Messpunkt: {st_url}")

    # EINE Anmeldung fuer die gesamte Laufzeit: der Cookiejar wird
    # weiterverwendet, ein Relogin passiert nur, wenn sim24 die Session
    # tatsaechlich verworfen hat. Vorher wurde im BOOKING-State jedes Mal
    # eine frische Session + Login aufgebaut (=> Captcha-Fenster pro Trigger).
    keeper = LoginKeeper(args, user, pw, candidates=cred_candidates,
                          totp_secret=totp_secret)

    # State machine: MEASING -> BOOKING -> COOLDOWN -> MEASING.
    # Netzfehler im BOOKING-State gehen direkt wieder nach BOOKING, ohne
    # COOLDOWN: auf einer gedrosselten/kaputten Leitung soll der Monitor weiter
    # versuchen zu buchen, bis der Login/Flow wieder durchkommt.
    MEASING, BOOKING, COOLDOWN = "MEASING", "BOOKING", "COOLDOWN"
    state = MEASING

    while True:
        # ------------------------------------------------------------------ #
        # MEASING: Speedtest im regulären Intervall
        # ------------------------------------------------------------------ #
        if state == MEASING:
            try:
                mbps = measure_speed_mbps(st_url, threshold=threshold,
                                          max_bytes=st_bytes,
                                          max_seconds=st_seconds,
                                          insecure=args.insecure)
            except Exception as e:
                monitor_log(f"Speedtest-Fehler ({type(e).__name__}: {e}); "
                            "behandle wie Drosselung und versuche zu buchen.")
                state = BOOKING
                continue

            if mbps is None:
                # Speedtest nicht auswertbar (0 Byte, DNS/Connect-Fehler, curl
                # haengt/fehlt). Auf einer gedrosselten sim24-Leitung kann der
                # CDN-Endpoint komplett unerreichbar werden, sodass wir gar
                # keine Rate mehr messen koennen - genau dann ist Nachbuchen
                # der richtige Move. Worst case: ein Fehlalarm loest genau
                # eine BOOKING-Runde aus; `book_once` kommt dann mit rc=2
                # (Button inaktiv) zurueck, danach regulaerer COOLDOWN. Wenn
                # Login/Buchung wegen Netzfehlern nicht durchkommen, bleibt der
                # Monitor ohne COOLDOWN im BOOKING-Retry.
                monitor_log(
                    "Speedtest nicht auswertbar - behandle wie Drosselung "
                    "und versuche zu buchen."
                )
                state = BOOKING
                continue

            throttled = mbps < threshold
            monitor_log(
                f"Gemessen: {mbps:.2f} Mbit/s (Schwelle {threshold:g}) -> "
                f"{'GEDROSSELT' if throttled else 'ok'}"
            )

            if throttled:
                state = BOOKING
                continue
            # Nicht gedrosselt: reguläres Intervall warten, dann erneut messen
            time.sleep(interval)
            continue

        # ------------------------------------------------------------------ #
        # BOOKING: Einloggen und buchen bis Button inaktiv wird
        # ------------------------------------------------------------------ #
        if state == BOOKING:
            try:
                sess = keeper.sess
                # Session pruefen: nur bei wirklich ungueltiger Session wird
                # neu angemeldet (sonst bleibt der Login erhalten).
                r = keeper.ensure_page()
                if not session_is_valid(r):
                    monitor_log("Login weiterhin nicht wirksam – COOLDOWN.")
                    state = COOLDOWN
                    continue

                # Warten bis Buchen-Button aktiv ist
                if activate_timeout is None or activate_timeout > 0:
                    btn_state = wait_for_booking(sess, timeout=activate_timeout,
                                                 delay=refresh_delay,
                                                 first_resp=r)
                    if btn_state == "logged_out":
                        # Session ist waehrend des Wartens abgelaufen ->
                        # einmal neu anmelden und weiter warten.
                        monitor_log("Session abgelaufen – melde mich neu an "
                                    "und warte weiter ...")
                        keeper.login()
                        r = keeper.ensure_page()
                        btn_state = wait_for_booking(
                            sess, timeout=activate_timeout,
                            delay=refresh_delay, first_resp=r)
                    if btn_state != "active":
                        timeout_txt = ("ohne Zeitlimit"
                                      if activate_timeout is None
                                      else f"binnen {activate_timeout:g}s")
                        monitor_log(
                            f"'Buchen' wurde {timeout_txt} nicht aktiv "
                            f"({booking_state_text(btn_state)}). "
                            f"Wechsel zu COOLDOWN."
                        )
                        state = COOLDOWN
                        continue

                # Buchungs-Schleife: sofort weitermachen, kein interval-Delay
                while True:
                    ok, rc = run_booking_loop(
                        sess, args, raise_on_network_error=True
                    )
                    keeper.save()

                    # Erfolg: prüfen ob Button noch aktiv ist
                    if ok > 0:
                        r = fetch_gprs(sess)
                        btn_state = booking_state(parse_page(r.text))
                        if btn_state == "active":
                            # Button noch aktiv -> sofort weiterbuchen
                            monitor_log("Button noch aktiv – buche sofort weiter.")
                            continue
                        # Button inaktiv geworden -> Cooldown
                        monitor_log(
                            f"{ok} Buchung(en). Button inaktiv – "
                            f"COOLDOWN {cooldown:g}s."
                        )
                        state = COOLDOWN
                        break

                    # Kein Erfolg: rc == 2 -> Button schon inaktiv
                    if rc == 2:
                        monitor_log(
                            "Nachbuchen nicht (mehr) moeglich – COOLDOWN."
                        )
                        state = COOLDOWN
                        break

                    # Sonstiger Fehler -> Cooldown
                    monitor_log(
                        f"Buchung fehlgeschlagen (Code {rc}) – COOLDOWN."
                    )
                    state = COOLDOWN
                    break

            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    ssl.SSLError) as e:
                monitor_log(
                    f"Netzfehler bei Login/Buchung ({e}); "
                    "versuche sofort erneut zu buchen."
                )
                state = BOOKING
            except SystemExit as e:
                # do_login ruft fail() -> sys.exit(), wenn der Login (auch nach
                # mehreren OCR-Captcha-Versuchen) scheitert. Im Dauerlauf soll
                # das den Monitor nicht beenden: cooldown, dann neu messen.
                monitor_log(f"Login/Buchung abgebrochen ({e}); -> COOLDOWN.")
                state = COOLDOWN
            except Exception as e:
                monitor_log(f"Unerwarteter Fehler ({type(e).__name__}: {e}); "
                            "-> COOLDOWN.")
                state = COOLDOWN
            continue

        # ------------------------------------------------------------------ #
        # COOLDOWN: Warten, dann sofort zurueck zu MEASING
        # (der Speedtest stellt dann fest ob Drosselung noch anliegt)
        # ------------------------------------------------------------------ #
        if state == COOLDOWN:
            if cooldown > 0:
                monitor_log(f"COOLDOWN {cooldown:g}s ...")
                time.sleep(cooldown)
            state = MEASING
            continue


# --------------------------------------------------------------------------- #
#  Button-Polling-Monitor (kein Speedtest, pollt nur den 'Buchen'-Button)
# --------------------------------------------------------------------------- #
def do_poll_monitor(args) -> int:
    """Dauerlauf, der ohne Speedtest nur den 'Buchen'-Button pollt.

    Pro Tick: Login, GPRS-Seite laden, Button-Zustand pruefen.
      - 'active'   -> sofort run_booking_loop() (bis sim24 nicht mehr buchen
        laesst, gesteuert durch --count / BOOKING_HARD_CAP). Danach COOLDOWN.
      - nicht aktiv -> kein Warten, einfach nach poll_interval erneut pruefen.

    Vorteile gegenueber do_monitor():
      - kein curl, kein CDN-Endpoint, kein messbedingter Highspeed-Verbrauch
      - laeuft auch wenn speed.cloudflare.com unerreichbar ist (z.B. hinter
        restriktiven Firewalls)
    Voraussetzung: sim24 muss den 'Buchen'-Button bei Drosselung oder
    Bereitschaft zuverlaessig aktivieren. Wer darauf nicht vertraut, bleibt
    beim klassischen --mode speedtest.

    Wiederverwendet do_login, fetch_gprs, booking_state, run_booking_loop und
    monitor_log, damit OCR, Captcha-Retry, --count-Limit und die Netzfehler-
    Semantik identisch zum Speedtest-Monitor sind.
    """
    user, pw = load_credentials(args)
    # Alternative Zugangsdaten-Paare (config.json, credentials.txt, ...):
    # Falls das erste Paar nicht funktioniert, wird das naechste probiert.
    cred_candidates = credential_candidates(args)
    totp_secret = resolve_totp_secret(args)
    cooldown = max(0.0, getattr(args, "cooldown", 180.0) or 0.0)
    poll_interval = max(1.0, float(
        os.environ.get("SIM24_POLL_INTERVAL")
        or getattr(args, "poll_interval", 60.0) or 60.0
    ))

    raw_count = getattr(args, "count", None)
    args.count = 0 if raw_count is None or raw_count <= 0 else raw_count
    if args.count <= 0:
        cap_txt = "bis Nachbuchen nicht mehr moeglich"
    else:
        cap_txt = f"max. {args.count} pro Trigger"

    monitor_log(
        f"Poll-Monitor gestartet: pruefe 'Buchen' alle {poll_interval:g}s, "
        f"Buchungen {cap_txt}, COOLDOWN {cooldown:g}s nach jedem Lauf."
    )

    # EINE Anmeldung fuer die gesamte Laufzeit: der Cookiejar bleibt
    # erhalten, ein Relogin passiert nur, wenn sim24 die Session wirklich
    # verworfen hat. Vorher wurde bei JEDEM Tick neu angemeldet – das hat
    # nicht nur langsam, sondern auch regelmaessig ein Captcha ausgeloest.
    keeper = LoginKeeper(args, user, pw, candidates=cred_candidates,
                          totp_secret=totp_secret)

    while True:
        sess = keeper.sess
        try:
            # Laedt die Nachbuchseite und meldet nur dann neu an, wenn die
            # Session nicht mehr gueltig ist.
            r = keeper.ensure_page()
            if not session_is_valid(r):
                monitor_log("Login weiterhin nicht wirksam – neuer "
                            f"Versuch in {poll_interval:g}s.")
                time.sleep(poll_interval)
                continue
            state = booking_state(parse_page(r.text))
            monitor_log(
                f"Poll: 'Buchen' = {booking_state_text(state)}."
            )
            # Cookie-Datei aktuell halten (der Server verlaengert die
            # Session-Cookies ggf. bei jedem Zugriff) – unveraenderte
            # Inhalte werden nicht neu geschrieben.
            keeper.save()

            if state != "active":
                time.sleep(poll_interval)
                continue

            monitor_log("'Buchen' aktiv – buche jetzt.")
            ok, rc = run_booking_loop(
                sess, args, raise_on_network_error=True
            )
            keeper.save()
            monitor_log(
                f"Lauf beendet: {ok} Buchung(en), Code {rc}."
            )

        except (urllib.error.URLError, TimeoutError, ConnectionError,
                ssl.SSLError) as e:
            monitor_log(
                f"Netzfehler im Poll-Monitor ({e}); "
                f"neuer Versuch in {poll_interval:g}s."
            )
            time.sleep(poll_interval)
            continue
        except SystemExit as e:
            # do_login ruft fail() -> sys.exit(); im Dauerlauf nicht beenden.
            monitor_log(f"Login abgebrochen ({e}); neuer Versuch in "
                        f"{poll_interval:g}s.")
            time.sleep(poll_interval)
            continue
        except Exception as e:
            monitor_log(f"Unerwarteter Fehler ({type(e).__name__}: {e}); "
                        f"neuer Versuch in {poll_interval:g}s.")
            time.sleep(poll_interval)
            continue

        if cooldown > 0:
            monitor_log(f"COOLDOWN {cooldown:g}s ...")
            time.sleep(cooldown)


# --------------------------------------------------------------------------- #
#  CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="sim24 Datenvolumen nachbuchen (ohne Browser).")
    p.add_argument("command", choices=["book", "status", "login", "monitor",
                                       "totp"],
                   help="book = nachbuchen, status = Verbrauch zeigen, "
                        "login = nur anmelden, monitor = Dauerlauf; mit "
                        "--mode speedtest (Standard) wird die Geschwindigkeit "
                        "gemessen und bei Drosselung gebucht, mit --mode "
                        "button-poll nur der 'Buchen'-Button alle "
                        "--poll-interval s geprueft; totp = gibt den "
                        "aktuellen 2FA-Code aus (Diagnose)")
    p.add_argument("--user", "-u", help="Benutzername (sonst Env/Config/Abfrage)")
    p.add_argument("--password", "-p", help="Passwort (sonst Env/Config/Abfrage)")
    p.add_argument("--config", "-c", help="Pfad zur config.json")
    p.add_argument("--totp-secret", metavar="BASE32",
                   help="2FA-Secret (Base32) fuer die Authentifizierungs-App; "
                        "sonst Env SIM24_TOTP_SECRET bzw. 'totp_secret' in "
                        "config.json. Wird nie ausgegeben oder geloggt.")
    p.add_argument("--dump", metavar="DIR",
                   help="alle HTTP-Antworten in DIR speichern (Diagnose)")
    p.add_argument("--cookie-file", metavar="PFAD",
                   help="Datei, in der die Session-Cookies (Login) "
                        "gespeichert werden. Default: <sim24.py>/captcha-runtime/"
                        "cookies.json (im Docker-Setup das gemountete Volume), "
                        "sonst ~/.config/sim24/cookies.json. Damit bleibt der "
                        "Login auch ueber Prozess-/Container-Neustarts hinweg "
                        "erhalten. Auch SIM24_COOKIE_FILE.")
    p.add_argument("--no-persist-session", action="store_true",
                   help="Session-Cookies nicht auf Platte speichern – der "
                        "Login gilt dann nur fuer den laufenden Prozess")
    p.add_argument("--force-login", action="store_true",
                   help="status/book/login: immer neu anmelden, statt eine "
                        "gespeicherte Session weiterzuverwenden (Diagnose)")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="ausfuehrliche Ausgabe")
    p.add_argument("--insecure", action="store_true",
                   help="TLS-Pruefung abschalten (nur Notfall)")
    p.add_argument("--no-captcha-ocr", action="store_true",
                   help="automatisches Captcha-Lesen (PyTorch-CRNN aus "
                        "lindenau-cedix/sim24_captcha) abschalten; dann nur "
                        "manuelle Eingabe (auch via SIM24_CAPTCHA_OCR=0)")
    p.add_argument("--captcha-model", metavar="PFAD",
                   help="Pfad zum trainierten Captcha-Modell "
                        "(models/captcha_net.pt). Default: erstes Vorkommen "
                        "unter ./models/, /opt/sim24bot/models/, "
                        "~/.config/sim24/models/ (auch SIM24_CAPTCHA_MODEL). "
                        "Wird nichts gefunden, laedt sim24 das vortrainierte "
                        "Modell aus dem Upstream-Repo (lindenau-cedix/sim24_captcha) "
                        "automatisch herunter; abschaltbar mit "
                        "SIM24_CAPTCHA_MODEL_AUTO_DOWNLOAD=0.")
    p.add_argument("--captcha-min-conf", type=float, default=None, metavar="F",
                   help="Minimale Modell-Confidence [0..1], unter der der "
                        "Guess verworfen und ein neues Captcha geholt wird "
                        "(Standard 0.30; auch SIM24_CAPTCHA_MIN_CONF)")
    p.add_argument("--retries", type=int, default=2,
                   help="Wiederholungen bei Netzfehlern (Standard 2; nicht fuer monitor)")
    p.add_argument("--count", "-n", type=int, default=None,
                   help="Buchungen pro Durchlauf/Trigger. 'book': Standard 1. "
                        "'monitor': Standard 0 und damit bis nicht mehr moeglich. "
                        "Werte <= 0 buchen bis sim24 stoppt; positive Werte "
                        "begrenzen die Buchungen pro Speedtest-Trigger "
                        f"(Sicherheitsgrenze {BOOKING_HARD_CAP}).")
    p.add_argument("--drain-on-throttle", action="store_true",
                   help="monitor: Kompatibilitaetsoption; nach einer "
                        "Drosselungsmessung mehrfach zu buchen ist jetzt "
                        "Standard. Fuer nur ein Paket pro Trigger --count 1 "
                        "setzen.")
    p.add_argument("--delay", type=float, default=1.0,
                   help="Pause in Sekunden zwischen Mehrfachbuchungen "
                        "(Standard 1.0)")
    p.add_argument("--interval", type=float, default=20.0,
                   help="Speedtest-Intervall fuer 'monitor' in Sekunden "
                        "(Standard 20)")
    p.add_argument("--mode", choices=["speedtest", "button-poll"],
                   default="speedtest",
                   help="monitor: 'speedtest' = klassischer Speedtest-Monitor "
                        "(Standard); 'button-poll' = pollt nur den 'Buchen'-"
                        "Button alle --poll-interval s und bucht, sobald "
                        "aktiv. Kein curl, kein CDN-Endpoint, weniger "
                        "Highspeed-Volumenverbrauch. Setzt voraus, dass "
                        "sim24 den Button bei Drosselung/Bereitschaft "
                        "zuverlaessig aktiviert.")
    p.add_argument("--poll-interval", type=float, default=60.0, metavar="SEK",
                   help="monitor (button-poll): Sekunden zwischen Button-"
                        "Pruefungen (Standard 60; auch SIM24_POLL_INTERVAL). "
                        "Bei aktivem Button wird sofort gebucht; danach folgt "
                        "COOLDOWN und dann die naechste Pruefung.")
    p.add_argument("--speed-threshold", type=float, default=1.0, metavar="MBIT",
                   help="Drosselungsschwelle in Mbit/s; gemessene Rate darunter "
                        "gilt als gedrosselt (Standard 1.0)")
    p.add_argument("--speedtest-url", metavar="URL", default=SPEEDTEST_URL,
                   help="Mess-Endpunkt fuer den Speedtest (Standard: Cloudflare)")
    p.add_argument("--speedtest-bytes", type=int, default=SPEEDTEST_BYTES,
                   metavar="N",
                   help="Bytes pro Messung (Standard {})".format(SPEEDTEST_BYTES))
    p.add_argument("--speedtest-seconds", type=float,
                   default=SPEEDTEST_TIMEOUT, metavar="SEK",
                   help="max. Dauer einer einzelnen Messung in Sekunden "
                        "(Standard {})".format(SPEEDTEST_TIMEOUT))
    p.add_argument("--activate-timeout", type=float, default=None, metavar="SEK",
                   help="monitor: max. Sekunden, die nach erkannter Drosselung "
                        "auf das Aktivwerden des 'Buchen'-Buttons gewartet wird "
                        "(Seite wird alle --refresh-delay s neu geladen; "
                        "Standard ohne Zeitlimit, 0 = nicht warten)")
    p.add_argument("--refresh-delay", type=float, default=5.0, metavar="SEK",
                   help="monitor: Pause zwischen den Seiten-Refreshes beim Warten "
                        "auf 'Buchen' (Standard 5)")
    p.add_argument("--failure-delay", type=float, default=30.0,
                   help="Kompatibilitaetsoption fuer alte Service-Units; "
                        "Netzfehler im 'monitor' werden inzwischen ohne "
                        "Wartezeit direkt erneut im BOOKING-State versucht")
    p.add_argument("--cooldown", type=float, default=180.0,
                   help="Pause nach erfolgreicher automatischer Buchung im 'monitor' "
                        "in Sekunden (Standard 180)")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    configure_captcha_ocr(args)
    if args.command == "totp":
        return do_totp(args)
    if args.command == "monitor":
        if getattr(args, "mode", "speedtest") == "button-poll":
            return do_poll_monitor(args)
        return do_monitor(args)

    last_err = None
    for attempt in range(1, args.retries + 2):
        sess = Session(verbose=args.verbose, dump_dir=args.dump,
                       insecure=args.insecure)
        try:
            if args.command == "book":
                return do_book(sess, args)
            if args.command == "status":
                return do_status(sess, args)
            if args.command == "login":
                return do_login_only(sess, args)
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                ssl.SSLError) as e:
            last_err = e
            log(f"Netzfehler (Versuch {attempt}): {e}", verbose=True)
            time.sleep(min(2 * attempt, 6))
        except SystemExit:
            raise
    fail(f"Abbruch nach Netzfehlern: {last_err}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nAbgebrochen.", file=sys.stderr)
        sys.exit(130)
