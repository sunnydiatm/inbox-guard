"""A made-up Google on this computer, with its own certificate, for the tests."""

import json
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

GMAIL, OAUTH = "gmail.googleapis.com", "oauth2.googleapis.com"


def make_certificate(folder, name, hosts):
    """A new key and certificate, so that none has to be in the repo."""
    cert, key = folder / f"{name}.crt", folder / f"{name}.key"
    names = ",".join(f"DNS:{host}" for host in hosts)
    command = "openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=test"
    subprocess.run(
        [*command.split(), "-addext", f"subjectAltName={names}"]
        + ["-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    return cert, key


def error(*reasons, details=()):
    """An error of the Gmail API, with text that must never be shown."""
    return {
        "error": {
            "message": "SECRET",
            "errors": [{"reason": reason, "message": "SECRET"} for reason in reasons],
            "details": [{"reason": reason} for reason in details],
        }
    }


class FakeGoogle:
    """Records requests. Answers each path with what a test sets, in order.

    An answer is (status, data), where data is bytes or something for JSON. The last
    one for a path is used again and again.
    """

    def __init__(self, cert, key):
        self.requests = []  # method, host, path, query or form, headers
        self.answers = {}
        self.headers = {}
        self.drip = False  # one byte at a time, for ever
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                url = urlsplit(self.path)
                size = int(self.headers.get("Content-Length") or 0)
                form = self.rfile.read(size).decode() if size else url.query
                host, path = self.headers["Host"], url.path
                fake.requests.append(
                    (self.command, host, path, parse_qs(form), dict(self.headers))
                )
                answers = fake.answers.get(path) or [(404, error("notFound"))]
                status, data = answers.pop(0) if len(answers) > 1 else answers[0]
                if not isinstance(data, bytes):
                    data = json.dumps(data).encode()
                self.send_response(status)
                for name, value in fake.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    while fake.drip:
                        self.wfile.write(b" ")
                        time.sleep(0.02)
                    self.wfile.write(data)
                except OSError:  # the client has given up
                    pass

            do_GET = do_POST = answer

        class Server(ThreadingHTTPServer):
            def handle_error(self, *_):  # such as a client that refuses the certificate
                pass

            def finish_request(self, request, address):
                with context.wrap_socket(request, server_side=True) as secure:
                    super().finish_request(secure, address)

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        run = threading.Thread(target=self.server.serve_forever, args=[0.01])
        run.daemon = True
        run.start()

    def paths(self):
        return [path for _, _, path, _, _ in self.requests]

    def queries(self, path):
        return [query for _, _, asked, query, _ in self.requests if asked == path]

    def close(self):
        self.drip = False
        self.server.shutdown()
        self.server.server_close()
