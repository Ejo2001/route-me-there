"""Container HEALTHCHECK: GET /healthz over http or https depending on TLS_ENABLED."""
import os
import ssl
import sys
import urllib.request

tls = os.environ.get("TLS_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
port = os.environ.get("PORT") or ("8443" if tls else "8080")
scheme = "https" if tls else "http"
context = ssl._create_unverified_context() if tls else None  # self-signed certificate
try:
    with urllib.request.urlopen(f"{scheme}://127.0.0.1:{port}/healthz", context=context, timeout=4) as response:
        sys.exit(0 if response.status == 200 else 1)
except Exception as exc:  # noqa: BLE001
    print(f"healthcheck failed: {exc}", file=sys.stderr)
    sys.exit(1)
