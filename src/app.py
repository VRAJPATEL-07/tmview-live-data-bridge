"""TMview Live Data Bridge.

AWS Lambda handler for API Gateway HTTP API / Lambda Function URL (payload v2).

  GET /search?q=<term>&page=<n>   live TMview search, mapped to a fixed JSON shape
  GET /health                     liveness + proxy egress IP

Design rules:
  * Every call is fetched live from TMview. Nothing is cached or stored.
  * Every outbound call (IP echo, TMview warm-up, TMview search) goes through
    ONE proxy picked per request. We never fall back to a direct connection,
    so egress_ip can never be the cloud provider's datacenter IP.
  * Gentle on the site: min interval between upstream calls, short timeouts,
    at most one retry on timeout/5xx, no retry on 429, page cap.
  * All configuration comes from environment variables (see .env.example).
"""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import requests

log = logging.getLogger()
log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# ---- configuration (all overridable via env) --------------------------------
TMVIEW_BASE = os.environ.get("TMVIEW_BASE", "https://www.tmdn.org")
SEARCH_PATH = os.environ.get(
    "TMVIEW_SEARCH_PATH", "/tmview/api/search/results?translate=true"
)
WARMUP_PATH = os.environ.get("TMVIEW_WARMUP_PATH", "/tmview/")
DETAIL_BASE = os.environ.get(
    "TMVIEW_DETAIL_BASE", "https://www.tmdn.org/tmdsviewcdc/trademark/data/"
)
IP_ECHO_URL = os.environ.get("IP_ECHO_URL", "https://api.ipify.org?format=json")
PAGE_SIZE = int(os.environ.get("PAGE_SIZE", "30"))
# TMview's own "page" parameter may be 0- or 1-based; confirm with scripts/probe.py.
UPSTREAM_PAGE_BASE = int(os.environ.get("UPSTREAM_PAGE_BASE", "1"))
HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "5"))
MIN_INTERVAL = float(os.environ.get("MIN_INTERVAL_SECONDS", "1.0"))
MAX_PAGE = int(os.environ.get("MAX_PAGE", "50"))
MAX_QUERY_LEN = int(os.environ.get("MAX_QUERY_LEN", "100"))
MAX_RETRIES = 1
RETRY_DELAY_SECONDS = 2
SECRET_CONNECT_TIMEOUT = 2
SECRET_READ_TIMEOUT = 3
USER_AGENT = os.environ.get(
    "USER_AGENT",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36",
)


class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---- proxy handling ----------------------------------------------------------
_proxies = None
_proxy_index = 0
_proxy_lock = threading.Lock()


def _read_proxy_secret(secret_name):
    try:
        import boto3
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError:
        raise HttpError(503, "Secrets Manager client is unavailable") from None

    try:
        response = boto3.client(
            "secretsmanager",
            config=Config(
                connect_timeout=SECRET_CONNECT_TIMEOUT,
                read_timeout=SECRET_READ_TIMEOUT,
                retries={"mode": "standard", "total_max_attempts": 1},
            ),
        ).get_secret_value(SecretId=secret_name)
    except ClientError as e:
        error = e.response.get("Error", {}) if isinstance(e.response, dict) else {}
        if error.get("Code") == "ResourceNotFoundException":
            raise HttpError(503, "Configured proxy secret was not found") from None
        log.error("Secrets Manager request failed (%s)", type(e).__name__)
        raise HttpError(503, "Unable to retrieve configured proxy secret") from None
    except BotoCoreError as e:
        log.error("Secrets Manager request failed (%s)", type(e).__name__)
        raise HttpError(503, "Unable to retrieve configured proxy secret") from None

    if not isinstance(response, dict) or not isinstance(
        response.get("SecretString"), str
    ):
        raise HttpError(503, "Configured proxy secret has no valid SecretString")
    return response["SecretString"]


def _proxy_urls_from_secret(value):
    if not isinstance(value, str) or not value.strip():
        raise HttpError(503, "Configured proxy secret is empty or invalid")
    value = value.strip()
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        if not value.lower().startswith(("http://", "https://")):
            raise HttpError(
                503, "Configured proxy secret is not valid JSON or a proxy URL list"
            )
        return value

    if not isinstance(payload, dict):
        raise HttpError(503, "Configured proxy secret must be a JSON object")
    proxy_urls = payload.get("proxy_urls")
    if not isinstance(proxy_urls, str) or not proxy_urls.strip():
        raise HttpError(
            503, "Configured proxy secret must contain a non-empty proxy_urls string"
        )
    return proxy_urls


def _validate_proxy_url(proxy_url):
    if not proxy_url or proxy_url != proxy_url.strip():
        raise HttpError(503, "Invalid proxy URL in configured proxy pool")
    if any(character.isspace() for character in proxy_url):
        raise HttpError(503, "Invalid proxy URL in configured proxy pool")
    if re.search(r"%(?![0-9a-fA-F]{2})", proxy_url):
        raise HttpError(503, "Invalid proxy URL in configured proxy pool")
    try:
        parsed = urlsplit(proxy_url)
        port = parsed.port
    except ValueError:
        raise HttpError(503, "Invalid proxy URL in configured proxy pool") from None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or port is None
        or not 1 <= port <= 65535
        or not parsed.username
        or not parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise HttpError(503, "Invalid proxy URL in configured proxy pool")
    return proxy_url


def _parse_proxy_urls(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise HttpError(503, "No proxy configured (set PROXY_SECRET_NAME or PROXY_URLS)")

    entries = []
    for line in raw.strip().splitlines():
        if not line.strip():
            raise HttpError(503, "Invalid empty entry in configured proxy pool")
        for entry in line.split(","):
            if not entry.strip():
                raise HttpError(503, "Invalid empty entry in configured proxy pool")
            entries.append(_validate_proxy_url(entry.strip()))
    if not entries:
        raise HttpError(503, "No proxy configured (set PROXY_SECRET_NAME or PROXY_URLS)")
    return entries


def load_proxies():
    """Proxy URLs come from Secrets Manager (prod) or PROXY_URLS env (local dev).

    Secrets Manager accepts the JSON object {"proxy_urls": "http://u:p@h:port,..."}
    or an unambiguous plain comma/newline-separated proxy URL list.
    """
    global _proxies
    if _proxies is not None:
        return _proxies
    secret_name = os.environ.get("PROXY_SECRET_NAME")
    if secret_name:
        raw = _proxy_urls_from_secret(_read_proxy_secret(secret_name))
    else:
        raw = os.environ.get("PROXY_URLS", "")
    _proxies = _parse_proxy_urls(raw)
    return _proxies


def pick_proxy():
    global _proxy_index
    with _proxy_lock:
        proxies = load_proxies()
        if not proxies:
            raise HttpError(
                503, "No proxy configured (set PROXY_SECRET_NAME or PROXY_URLS)"
            )
        proxy = proxies[_proxy_index % len(proxies)]
        _proxy_index = (_proxy_index + 1) % len(proxies)
        return proxy


def new_session(proxy):
    s = requests.Session()  # cookie jar lives for this one request only
    s.proxies = {"http": proxy, "https": proxy}
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return s


def get_egress_ip(session):
    try:
        r = session.get(IP_ECHO_URL, timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        payload = r.json()
    except (requests.RequestException, ValueError) as e:
        raise HttpError(502, f"Proxy / IP-echo failed: {type(e).__name__}")
    if not isinstance(payload, dict) or not isinstance(payload.get("ip"), str):
        raise HttpError(502, "Proxy / IP-echo returned an invalid response")
    return payload["ip"]


# ---- politeness --------------------------------------------------------------
_lock = threading.Lock()
_last_call = 0.0


def throttle():
    """Enforce a minimum gap between upstream calls made by this container."""
    global _last_call
    with _lock:
        wait = MIN_INTERVAL - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()


# ---- TMview ------------------------------------------------------------------
def fetch_tmview(session, q, page):
    # Keep the existing warm-up/session flow before the data call.
    throttle()
    try:
        session.get(
            urljoin(TMVIEW_BASE, WARMUP_PATH),
            headers={"Accept": "text/html,application/xhtml+xml"},
            timeout=HTTP_TIMEOUT,
        ).raise_for_status()
    except requests.RequestException as e:
        raise HttpError(502, f"TMview warm-up failed: {type(e).__name__}")

    # 2) the actual data call (what the page's JavaScript does)
    body = {
        "page": str(page - 1 + UPSTREAM_PAGE_BASE),
        "pageSize": str(PAGE_SIZE),
        "criteria": "C",
        "basicSearch": q,
        "newPage": True,
    }
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": TMVIEW_BASE,
        "Referer": urljoin(TMVIEW_BASE, WARMUP_PATH),
    }
    url = urljoin(TMVIEW_BASE, SEARCH_PATH)
    resp = None
    for attempt in range(MAX_RETRIES + 1):
        throttle()
        try:
            resp = session.post(url, json=body, headers=headers, timeout=HTTP_TIMEOUT)
        except requests.RequestException as e:
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            raise HttpError(502, f"TMview request failed: {type(e).__name__}")
        if resp.status_code in (500, 502, 503, 504) and attempt < MAX_RETRIES:
            time.sleep(RETRY_DELAY_SECONDS)
            continue
        break

    if resp.status_code == 429:  # never retry a rate-limit response
        raise HttpError(429, "TMview rate-limited this request; try again later")
    if resp.status_code != 200:
        raise HttpError(502, f"TMview returned HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise HttpError(502, "TMview returned non-JSON (possible bot challenge page)")


def _first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", []):
            return v
    return None


def _nice_classes(v):
    if v is None:
        return []
    if isinstance(v, (int, str)):
        v = re.split(r"[,\s;]+", str(v))
    elif not isinstance(v, (list, tuple, set)):
        return []
    out = set()
    for x in v:
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            pass
    return sorted(out)


def _applicant(v):
    if isinstance(v, list):
        return "; ".join(str(x) for x in v)
    return v


def map_record(rec):
    """TMview record -> our fixed shape.

    TMview omits some fields on some records, so missing values remain null or
    use the field-specific empty representation.
    """
    if not isinstance(rec, dict):
        raise HttpError(502, "Unexpected TMview trademark record (not an object)")
    st13 = _first(rec, "ST13", "st13")
    return {
        "name": _first(rec, "tmName", "markName", "name"),
        "office": _first(rec, "tmOffice", "office"),
        "status": _first(rec, "tradeMarkStatus", "tmStatus", "status"),
        "application_number": _first(rec, "applicationNumber", "applicationNo"),
        "nice_classes": _nice_classes(_first(rec, "niceClass", "niceClasses")),
        "applicant": _applicant(_first(rec, "applicantName", "applicant", "applicants")),
        "application_date": _first(rec, "applicationDate", "filingDate"),
        "st13": st13,
        "source_url": f"{DETAIL_BASE}{st13}" if st13 else None,
    }


def _pagination_value(payload, key):
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise HttpError(502, f"Unexpected TMview pagination value for {key}")
    try:
        value = int(value)
    except ValueError:
        raise HttpError(502, f"Unexpected TMview pagination value for {key}")
    if value < 0:
        raise HttpError(502, f"Unexpected TMview pagination value for {key}")
    return value


def parse_payload(payload):
    if not isinstance(payload, dict):
        raise HttpError(502, "Unexpected TMview response (not an object)")
    records = payload.get("tradeMarks")
    if not isinstance(records, list):
        keys = ",".join(sorted(payload.keys())[:12])
        raise HttpError(502, f"Unexpected TMview response shape (keys: {keys})")
    total = _pagination_value(payload, "totalResults")
    page = _pagination_value(payload, "page")
    total_pages = _pagination_value(payload, "totalPages")
    return (
        [map_record(record) for record in records],
        total if total is not None else len(records),
        page,
        total_pages,
    )


# ---- routes ------------------------------------------------------------------
def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def route_health():
    session = new_session(pick_proxy())
    return 200, {"status": "ok", "egress_ip": get_egress_ip(session)}


def route_search(params):
    q = (params.get("q") or "").strip()
    if not q:
        raise HttpError(400, "Missing required query parameter: q")
    if len(q) > MAX_QUERY_LEN:
        raise HttpError(400, f"q too long (max {MAX_QUERY_LEN} characters)")
    try:
        page = int(params.get("page") or 1)
    except ValueError:
        raise HttpError(400, "page must be an integer")
    if not 1 <= page <= MAX_PAGE:
        raise HttpError(400, f"page must be between 1 and {MAX_PAGE}")

    session = new_session(pick_proxy())  # one proxy for the whole request
    egress_ip = get_egress_ip(session)  # same proxy path as the TMview calls
    results, total, upstream_page, total_pages = parse_payload(
        fetch_tmview(session, q, page)
    )
    if upstream_page is not None:
        mapped_upstream_page = upstream_page - UPSTREAM_PAGE_BASE + 1
        if mapped_upstream_page != page:
            raise HttpError(502, "TMview returned an unexpected current page")
    body = {
        "query": q,
        "page": page,
        "total_results": total,
        "count": len(results),
        "results": results,
        "egress_ip": egress_ip,
        "fetched_live_at": now_iso(),
    }
    if total_pages is not None:
        body["total_pages"] = total_pages
    return 200, body


def respond(status, body):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def lambda_handler(event, context=None):
    http = (event.get("requestContext") or {}).get("http") or {}
    method = http.get("method") or event.get("httpMethod") or "GET"
    path = (event.get("rawPath") or event.get("path") or "/").rstrip("/")
    try:
        if method != "GET":
            raise HttpError(405, "Only GET is supported")
        if path.endswith("/health"):
            return respond(*route_health())
        if path.endswith("/search"):
            return respond(*route_search(event.get("queryStringParameters") or {}))
        raise HttpError(404, "Not found. Try /search?q=nike&page=1 or /health")
    except HttpError as e:
        log.warning("%s %s -> %s %s", method, path, e.status, e.message)
        return respond(e.status, {"error": e.message})
    except Exception:  # noqa: BLE001
        log.exception("unhandled error")
        return respond(500, {"error": "Internal error"})


if __name__ == "__main__":  # local run: PROXY_URLS=... python app.py nike 1
    import sys

    term = sys.argv[1] if len(sys.argv) > 1 else "nike"
    pg = sys.argv[2] if len(sys.argv) > 2 else "1"
    print(json.dumps(lambda_handler({"rawPath": "/search", "queryStringParameters": {"q": term, "page": pg}}), indent=2))
