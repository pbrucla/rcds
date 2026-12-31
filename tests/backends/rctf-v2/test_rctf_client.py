import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator, Optional

import pytest

from rcds.backends.rctf.rctf import RCTFAdmin

NGINX_413 = (
    "<html>\r\n<head><title>413 Request Entity Too Large</title></head>\r\n"
    "<body>\r\n<center><h1>413 Request Entity Too Large</h1></center>\r\n"
    "<hr><center>nginx</center>\r\n</body>\r\n</html>\r\n"
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(
        self, status: int, body: str, content_type: str, reason: Optional[str] = None
    ) -> None:
        data = body.encode()
        self.send_response(status, reason)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def json(self, kind: str, data=None) -> None:
        self.reply(200, json.dumps({"kind": kind, "data": data}), "application/json")

    def do_GET(self):
        if self.path == "/api/v1/admin/challs":
            self.json("goodAdminChallenges", [])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/v1/auth/login":
            self.json("goodLogin", {"authToken": "t"})
        elif self.path == "/api/v1/admin/upload":
            # Python 3.13 changed its default reason for 413, so set the one that
            # nginx sends
            self.reply(413, NGINX_413, "text/html", "Request Entity Too Large")

    def do_PUT(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply(502, "", "text/html")


@pytest.fixture
def rctf() -> Iterator[RCTFAdmin]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield RCTFAdmin(f"http://127.0.0.1:{server.server_address[1]}/", "tok")
    finally:
        server.shutdown()
        server.server_close()


def test_json_replies_still_work(rctf):
    assert rctf.list_challenges_v1() == []


def test_html_error_page_reports_status_files_and_body(rctf):
    with pytest.raises(RuntimeError) as e:
        rctf.create_upload_v1({"big.pdf": b"x" * 2_000_000, "small.txt": b"y"})
    assert str(e.value) == (
        "uploading big.pdf, small.txt (2.0 MB) failed: HTTP 413 Request Entity"
        " Too Large, and the response isn't JSON: <html> <head><title>413 Request"
        " Entity Too Large</title></head> <body> <center><h1>413 Request Entity"
        " Too Large</h1></center> <hr><center>nginx</center> </body> </html>"
    )


def test_empty_error_reply_is_reported(rctf):
    with pytest.raises(RuntimeError) as e:
        rctf.put_challenge_v1("chall", {"name": "x"})
    assert str(e.value) == (
        "chall: uploading challenge failed: HTTP 502 Bad Gateway, and the"
        " response isn't JSON (empty body)"
    )


def test_admin_bot_hint_is_kept(rctf):
    with pytest.raises(RuntimeError, match=r"adminBot requires rCTF v2\) failed"):
        rctf.put_challenge_admin_bot_v2("chall", "x")


def test_connection_failure_names_the_action():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed once the block ends
    with pytest.raises(RuntimeError, match="^rCTF login failed: "):
        RCTFAdmin(f"http://127.0.0.1:{port}/", "tok")
