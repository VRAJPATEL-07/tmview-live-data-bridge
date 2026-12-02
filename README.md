# TMview Live Data Bridge

Small AWS Lambda API that serves **live** TMview trademark data through a rotating proxy.

| Endpoint | Purpose |
|---|---|
| `GET /search?q=<term>&page=<n>` | Live TMview search (30 rows/page) in a fixed JSON shape |
| `GET /health` | `{"status":"ok","egress_ip":"<proxy exit IP>"}` |

## Layout
```
src/app.py            Lambda handler (all logic)
src/requirements.txt  requests
template.yaml         SAM: Lambda + Function URL + Secrets Manager read policy
scripts/probe.py      one-off discovery probe (confirm real request / field names)
tests/test_app.py     offline unit tests
.env.example          local config template (no secrets)
```

## Local run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r src/requirements.txt pytest
cp .env.example .env   # fill PROXY_URLS, then: set -a; source .env; set +a
python scripts/probe.py nike     # 2 requests, confirms request + response fields
python src/app.py nike 1         # runs the handler locally
python -m pytest tests/
```

On Windows PowerShell, use the venv interpreter directly (no activation required):
```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r src\requirements.txt pytest
Copy-Item .env.example .env      # fill PROXY_URLS before probing
Get-Content .env | ForEach-Object {
  if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
    Set-Item -Path "Env:$($matches[1])" -Value $matches[2]
  }
}
.\.venv\Scripts\python.exe scripts\probe.py nike
.\.venv\Scripts\python.exe src\app.py nike 1
.\.venv\Scripts\python.exe -m pytest tests\
```

## Deploy (AWS SAM)
```bash
aws secretsmanager create-secret --name tmview-bridge/proxy \
  --secret-string '{"proxy_urls":"http://USER:PASS@HOST:PORT"}'
sam build && sam deploy --guided      # note the BaseUrl / HealthUrl outputs
curl "$BASE/health"; curl "$BASE/search?q=nike&page=1"
```

## Config (env vars)
`PROXY_SECRET_NAME` (prod) or `PROXY_URLS` (local), `TMVIEW_BASE`, `TMVIEW_SEARCH_PATH`,
`UPSTREAM_PAGE_BASE`, `MIN_INTERVAL_SECONDS`, `HTTP_TIMEOUT`, `MAX_PAGE`, `PAGE_SIZE`.

## Politeness
Min 1 s between upstream calls, 8 s timeouts, max 1 retry (never on 429), page cap 50,
Lambda reserved concurrency 2, no caching or storage of data, no direct (non-proxy) fallback.
