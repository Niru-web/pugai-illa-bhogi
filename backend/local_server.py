"""
Pugai Illa Bhogi - local demo server (Python standard library only).

Serves frontend/index.html at / and passes /scan, /pledge, /areas, /smoke, /health
to app.handler with the same event shape API Gateway HTTP API (payload v2.0) sends to Lambda.

LOCAL_MODE is switched on here, so pledges and the scan counter go to backend/local_data.json
instead of DynamoDB. Bedrock is still called for real, using your AWS CLI credentials.

    python backend/local_server.py            # http://localhost:8000
    python backend/local_server.py --port 9000
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
INDEX_HTML = os.path.join(ROOT, "frontend", "index.html")

os.environ.setdefault("LOCAL_MODE", "1")
os.environ.setdefault("AWS_REGION", "ap-south-1")
sys.path.insert(0, os.path.join(HERE, "src"))
import app  # noqa: E402  (needs the env vars above first)

API_ROUTES = {"/scan", "/pledge", "/areas", "/smoke", "/health"}
MAX_BODY = 6 * 1024 * 1024  # Lambda's synchronous payload limit


class Handler(BaseHTTPRequestHandler):
    server_version = "PugaiLocal/1.0"

    def _send(self, status, body, content_type, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (headers or {}).items():
            if k.lower() not in ("content-type", "content-length"):
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _route(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"

        if method == "GET" and path in ("/", "/index.html"):
            with open(INDEX_HTML, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")

        if path not in API_ROUTES:
            return self._send(404, json.dumps({"error": "not found"}), "application/json")

        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._send(413, json.dumps({"error": "Request too large"}), "application/json")
        body = self.rfile.read(length).decode("utf-8") if length else None

        qs = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        event = {
            "version": "2.0",
            "routeKey": f"{method} {path}",
            "rawPath": path,
            "rawQueryString": parsed.query,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "requestContext": {
                "http": {
                    "method": method,
                    "path": path,
                    "protocol": self.request_version,
                    "sourceIp": self.client_address[0],
                    "userAgent": self.headers.get("User-Agent", ""),
                },
                "stage": "$default",
                "timeEpoch": int(time.time() * 1000),
            },
            "body": body,
            "isBase64Encoded": False,
        }
        if qs:
            event["queryStringParameters"] = qs

        result = app.handler(event, None)
        headers = result.get("headers", {})
        self._send(result.get("statusCode", 200), result.get("body", ""),
                   headers.get("Content-Type", "application/json"), headers)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "content-type")
        self.end_headers()


def main():
    ap = argparse.ArgumentParser(description="Pugai Illa Bhogi local server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Pugai Illa Bhogi running at http://localhost:{args.port}  "
          f"(LOCAL_MODE={app.LOCAL_MODE}, model={app.MODEL_ID}, data={app.LOCAL_DATA_FILE})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
