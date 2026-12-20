"""Minimaler Fake-sim24-Server fuer Offline-Tests."""
import http.server
import threading
import urllib.parse

LOGIN_PAGE_HTML = """<html><head><title>sim24 Login</title></head><body>
<h1>Anmelden</h1>
<form method="post" action="/public/login_check" id="loginAction">
  <input type="text" name="UserLoginType[alias]" value="">
  <input type="password" name="UserLoginType[password]" value="">
  <input type="hidden" name="UserLoginType[logindata]" value="">
  <input type="hidden" name="UserLoginType[_token]" value="TOKEN-123">
  <input type="submit" name="submit" value="Anmelden">
</form>
</body></html>"""

PORTAL_HTML = """<html><body><div class="portal">Hallo, du bist angemeldet.
<a href="/logout">Logout</a></div></body></html>"""

GPRS_HTML = """<html><body>
<div class="verbrauch">Sie haben 2 GB verbraucht</div>
<form method="post" action="/public/book" id="bookForm">
  <input type="hidden" name="serviceCode" value="SVC">
</form>
<button type="button" disabled="disabled" onclick="sendPostAndReplaceContentQrCode('/public/book','bookForm')">Buchen</button>
</body></html>"""


class FakeSim24:
    def __init__(self, user="alice", password="s3cret"):
        self.user = user
        self.password = password
        self.sessions = {}          # sid -> True
        self.logins = 0             # Anzahl erfolgreicher Logins
        self.login_attempts = 0     # Anzahl Login-POSTs
        self.gprs_calls = 0
        self._next_sid = 1
        handler = self._make_handler()
        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def invalidate(self):
        """Alle Server-Sessions verwerfen (sim24 hat den Login 'vergessen')."""
        self.sessions.clear()

    def _session_id(self, cookie_header):
        if not cookie_header:
            return None
        for part in cookie_header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "_SID" and value in self.sessions:
                return value
        return None

    def _make_handler(self):
        sim = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, code, body=b"", ctype="text/html; charset=utf-8",
                      cookies=(), location=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                for c in cookies:
                    self.send_header("Set-Cookie", c)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                sid = sim._session_id(self.headers.get("Cookie"))
                path = urllib.parse.urlparse(self.path).path
                if path == "/mytariff/invoice/showGprsDataUsage":
                    sim.gprs_calls += 1
                    if sid is None:
                        self._send(302, location="/")
                        return
                    self._send(200, GPRS_HTML.encode())
                    return
                if path == "/speed":
                    self._send(200, b"x" * 65536, ctype="application/octet-stream")
                    return
                if path in ("/", "/start"):
                    if sid is None:
                        self._send(200, LOGIN_PAGE_HTML.encode())
                    else:
                        self._send(200, PORTAL_HTML.encode())
                    return
                self._send(404, b"not found")

            def do_POST(self):
                path = urllib.parse.urlparse(self.path).path
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode() if length else ""
                fields = urllib.parse.parse_qs(raw)
                if path == "/public/login_check":
                    sim.login_attempts += 1
                    alias = (fields.get("UserLoginType[alias]") or [""])[0]
                    pw = (fields.get("UserLoginType[password]") or [""])[0]
                    if alias == sim.user and pw == sim.password:
                        sim.logins += 1
                        sid = f"sid{sim._next_sid}"
                        sim._next_sid += 1
                        sim.sessions[sid] = True
                        self._send(302, cookies=[
                            "sw_LGN=1; Path=/",
                            "Bestandskunde=true; Path=/",
                            f"_SID={sid}; Path=/",
                        ], location="/start")
                    else:
                        self._send(200, LOGIN_PAGE_HTML.encode())
                    return
                self._send(404, b"not found")

            def log_message(self, *a):
                pass

        return H
