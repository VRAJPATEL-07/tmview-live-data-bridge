"""One-off discovery probe: confirm the REAL TMview request/response before trusting app.py.

Run ONLY a handful of times (it sends ~2 requests with a delay). It prints the
status, the top-level JSON keys and the first record's keys, and saves the raw
response to samples/ (git-ignored) so you can fix the field mapping in app.py.

    PROXY_URLS=http://user:pass@host:port python scripts/probe.py nike
    python scripts/probe.py nike --direct      # compare WITHOUT proxy (2 requests)
"""
import json
import os
import sys
import time
from urllib.parse import urljoin

import requests

direct = "--direct" in sys.argv
args = [arg for arg in sys.argv[1:] if arg != "--direct"]
q = args[0] if args else "nike"
proxy_urls = [
    value.strip()
    for value in os.environ.get("PROXY_URLS", "").split(",")
    if value.strip()
]
if not direct and not proxy_urls:
    print("No PROXY_URLS configured; set it or pass --direct.", file=sys.stderr)
    sys.exit(2)
proxy = None if direct else proxy_urls[0]

s = requests.Session()
if proxy:
    s.proxies = {"http": proxy, "https": proxy}
s.headers["User-Agent"] = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"

base_url = os.environ.get("TMVIEW_BASE", "https://www.tmdn.org")
warmup_path = os.environ.get("TMVIEW_WARMUP_PATH", "/tmview/")
search_path = os.environ.get(
    "TMVIEW_SEARCH_PATH", "/tmview/api/search/results?translate=true"
)

print("route:", "DIRECT" if direct else "via first configured proxy")
try:
    r0 = s.get(urljoin(base_url, warmup_path), timeout=10)
    r0.raise_for_status()
except requests.RequestException as e:
    print("warm-up failed:", type(e).__name__, file=sys.stderr)
    sys.exit(1)
print("warm-up:", r0.status_code, "cookies:", list(s.cookies.keys()))
time.sleep(2)

body = {
    "page": "1",
    "pageSize": "30",
    "criteria": "C",
    "basicSearch": q,
    "newPage": True,
}
try:
    r = s.post(
        urljoin(base_url, search_path),
        json=body,
        headers={
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": base_url,
            "Referer": urljoin(base_url, warmup_path),
        },
        timeout=15,
    )
except requests.RequestException as e:
    print("search failed:", type(e).__name__, file=sys.stderr)
    sys.exit(1)
print("search:", r.status_code, r.headers.get("content-type"))
if r.status_code != 200:
    print("TMview returned HTTP", r.status_code, file=sys.stderr)
    sys.exit(1)
try:
    data = r.json()
except ValueError:
    print("NOT JSON. First 300 chars:\n", r.text[:300])
    sys.exit(1)

if not isinstance(data, dict):
    print("Unexpected response: expected a JSON object", file=sys.stderr)
    sys.exit(1)

print("top-level keys:", list(data.keys()))
print(
    "response page:",
    data.get("page"),
    "totalPages:",
    data.get("totalPages"),
    "totalResults:",
    data.get("totalResults"),
)
recs = data.get("tradeMarks")
if not isinstance(recs, list):
    print("Unexpected response: tradeMarks is missing or is not a list", file=sys.stderr)
    sys.exit(1)
print("records:", len(recs))
if recs:
    if not isinstance(recs[0], dict):
        print("Unexpected response: trademark record is not an object", file=sys.stderr)
        sys.exit(1)
    print("first record keys:", sorted(recs[0].keys()))
os.makedirs("samples", exist_ok=True)
with open(f"samples/{q}-{'direct' if not proxy else 'proxy'}.json", "w") as f:
    json.dump(data, f, indent=2)
print("saved raw response to samples/")
