"""Pass-through to Ollama's OpenAI-compatible API that turns model "thinking" off.

Mealie can't send reasoning_effort in the request body (its provider
requestParams become URL query params, which Ollama ignores), and thinking
models (gemma4, qwen3...) think by default on /v1, which can push ingredient
parsing past a reverse proxy's timeout. This adds
"reasoning_effort": "none" to JSON POST bodies that don't set it, and streams
everything else through untouched. Stdlib only.
"""
import http.client
import json
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = urllib.parse.urlsplit(os.environ.get("UPSTREAM", "http://host.docker.internal:11434"))
TIMEOUT = int(os.environ.get("UPSTREAM_TIMEOUT", "600"))
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-connection", "host", "content-length"}


def add_no_think(body: bytes, content_type: str) -> bytes:
    if "json" not in content_type:
        return body
    try:
        data = json.loads(body)
    except ValueError:
        return body
    if isinstance(data, dict) and "model" in data:
        data.setdefault("reasoning_effort", "none")
        return json.dumps(data).encode()
    return body


class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _forward(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if self.command == "POST":
            body = add_no_think(body, self.headers.get("Content-Type", ""))
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        headers["Content-Length"] = str(len(body))
        conn = http.client.HTTPConnection(UPSTREAM.hostname, UPSTREAM.port or 80, timeout=TIMEOUT)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except OSError as e:
            self.send_error(502, f"upstream unreachable: {e}")
            return
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        # Relay chunk by chunk so streamed (SSE) completions arrive as they're made.
        while chunk := resp.read1(65536):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        conn.close()
        self.close_connection = True

    do_GET = do_POST = do_DELETE = do_PUT = _forward

    def log_message(self, fmt, *args):
        print(f"{self.command} {self.path} -> " + (fmt % args), flush=True)


if __name__ == "__main__":
    assert json.loads(add_no_think(b'{"model":"m"}', "application/json"))["reasoning_effort"] == "none"
    assert json.loads(add_no_think(b'{"model":"m","reasoning_effort":"high"}', "application/json"))["reasoning_effort"] == "high"
    assert add_no_think(b"not json", "application/json") == b"not json"
    port = int(os.environ.get("PORT", "8080"))
    print(f"ollama-nothink :{port} -> {UPSTREAM.geturl()}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Proxy).serve_forever()
