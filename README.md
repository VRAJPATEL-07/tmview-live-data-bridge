# TMview Live Data Bridge

A serverless API that retrieves live trademark search results from TMview through configured Webshare proxies.

## Live Deployment

**AWS Region:** `ap-south-1` (Mumbai)

**Base URL:**

`https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/`

| Endpoint | Method | Purpose |
|---|---|---|
| `/search?q=<term>&page=<n>` | GET | Searches TMview and returns trademark records in a normalized JSON response |
| `/health` | GET | Checks service health and reports the proxy egress IP |

### Example requests

```bash
curl "https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/health"
```

```bash
curl "https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/search?q=nike&page=1"
```

## Project Structure

```text
src/
  app.py                  Lambda handler and application logic
  requirements.txt        Python dependencies

scripts/
  probe.py                TMview request discovery and probe

tests/
  test_app.py             Offline unit tests

samples/                  Sample project data
Claw-Submission/
  sample-search-response.json
  evidence/               Deployment and testing screenshots

template.yaml             AWS SAM infrastructure definition
samconfig.toml            SAM deployment configuration
.env.example              Local environment configuration template
.gitignore                Excluded files and secrets
SUBMISSION.md              Take-home technical write-up
```

## Technology Stack

- Python
- AWS Lambda
- AWS SAM
- AWS Lambda Function URL
- AWS Secrets Manager
- IAM
- Requests
- Pytest

## Local Setup (Windows PowerShell)

Create and activate a virtual environment:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install dependencies:

```powershell
python -m pip install -r src\requirements.txt
python -m pip install pytest
```

Create a local environment file:

```powershell
Copy-Item .env.example .env
```

Add your local proxy configuration to `.env`. Never commit this file or share its credentials.

Load the environment variables:

```powershell
Get-Content .env | ForEach-Object {
    if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
        Set-Item -Path "Env:$($matches[1])" -Value $matches[2]
    }
}
```

Run the probe and local application:

```powershell
python scripts\probe.py nike
python src\app.py nike 1
```

Run the offline test suite:

```powershell
python -m pytest tests\
```

## AWS Deployment

The project uses AWS SAM to build and deploy the Lambda function.

The proxy configuration is stored in AWS Secrets Manager under:

`tmview-bridge/proxy`

The secret must be created and configured before the first deployment. Do not create another secret if it already exists.

Build and deploy:

```powershell
sam build
sam deploy
```

The deployment configuration in `samconfig.toml` specifies the stack name, AWS region, and proxy secret name.

After deployment, use the CloudFormation outputs or the deployed Function URL to test `/health` and `/search`.

## Configuration

The application supports configuration through environment variables, including:

- `PROXY_SECRET_NAME` - AWS Secrets Manager secret name.
- `PROXY_URLS` - Local proxy configuration.
- `TMVIEW_BASE` - TMview base URL.
- `TMVIEW_SEARCH_PATH` - TMview search endpoint.
- `UPSTREAM_PAGE_BASE` - Upstream pagination configuration.
- `MIN_INTERVAL_SECONDS` - Minimum interval between upstream calls.
- `HTTP_TIMEOUT` - HTTP request timeout.
- `MAX_PAGE` - Maximum supported page.
- `PAGE_SIZE` - Number of records requested per page.

## Reliability and Responsible Usage

- Proxy credentials are retrieved from AWS Secrets Manager at runtime.
- The Lambda execution role has permission to read the configured secret.
- Proxy configuration errors fail closed; there is no direct-connection fallback.
- Proxy selection uses round-robin within each warm Lambda execution environment. Rotation is not globally synchronized across separate Lambda environments.
- HTTP requests use bounded timeouts. The Lambda function has a 60-second execution timeout.
- The application has limited retry behavior and does not retry HTTP 429 responses.
- No result caching or persistent storage of trademark search results is implemented.
- The deployed Lambda Function URL is public and does not require authentication.

## Tests and Evidence

The project includes offline unit tests using mocked dependencies, so tests do not need to make live TMview requests.

Evidence screenshots and a compact sample response are available in `Claw-Submission/`.

See [SUBMISSION.md](SUBMISSION.md) for endpoint discovery, implementation decisions, deployment details, limitations, and submission information.

## Repository

GitHub: https://github.com/VRAJPATEL-07/tmview-live-data-bridge