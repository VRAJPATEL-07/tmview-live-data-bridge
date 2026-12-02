# TMview Live Data Bridge - Take-Home Submission

## 1. Live Deployment and Example

**AWS Region:** `ap-south-1` (Mumbai)

**Base URL:**
https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/

**Health endpoint:**
https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/health

**Search endpoint:**
https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/search?q=nike&page=1

**Example call:**

```bash
curl "https://234l6s5dsnt2dbmci4a4sfddsa0vwqfg.lambda-url.ap-south-1.on.aws/search?q=nike&page=1"
```

**Sample response:** See `Claw-Submission/sample-search-response.json`. It contains two real records from a successful live search response.

**Health response observed:**

```json
{
  "status": "ok",
  "egress_ip": "198.23.243.226"
}
```

## 2. Technical Write-up

### a. How I found the data endpoint

The TMview page does not contain the trademark search results directly in its initial HTML. The Angular front end loads the results through a separate XHR request.

Using DevTools -> Network -> Fetch/XHR and performing a search for "nike", I identified the following request.

- **Method and URL:** `POST https://www.tmdn.org/tmview/api/search/results?translate=true`
- **Request body:**

```json
{
  "page": "1",
  "pageSize": "30",
  "criteria": "C",
  "basicSearch": "nike",
  "newPage": true
}
```

- **Important headers:** `Content-Type: application/json`, `Accept: application/json`, the TMview website's `Origin` and `Referer`, and a browser-like `User-Agent`.
- **Session handling:** My server performs a warm-up `GET` request to `/tmview/` before sending the search POST, allowing the HTTP session to obtain cookies.
- **Response structure:** The successful response contained `tradeMarks`, `page`, `totalPages`, and `totalResults`.

The public API uses 1-based page numbering. My implementation preserves this behavior and maps the upstream response into a consistent JSON response.

### b. What broke first and how I fixed it

During the first live test, the `/search` endpoint returned HTTP 502 because the TMview warm-up request raised an HTTPError. A subsequent request completed successfully and returned 30 trademark records with pagination metadata.

I also encountered deployment configuration issues involving the IAM `iam:PassRole` permission and the AWS account's Lambda concurrency quota. I resolved the IAM permission issue and removed the reserved-concurrency setting that AWS could not accommodate. The final AWS SAM deployment completed successfully.

### c. Proxy

- **Provider:** Webshare.
- **Configuration:** Proxy URLs are stored in AWS Secrets Manager and loaded by the Lambda function at runtime.
- **Rotation:** The application uses round-robin proxy selection within each warm Lambda execution environment. Separate Lambda environments may independently select the same proxy, so rotation is not globally synchronized.
- **Network behavior:** The IP-echo check and TMview requests use the configured proxy. The application does not fall back to a direct connection if proxy configuration fails.
- **Evidence:** The deployed `/health` endpoint successfully returned the observed proxy egress IP `198.23.243.226`. Proxy connectivity was also tested separately before deployment.

### d. Deployment and secrets

The application is deployed using AWS SAM on AWS Lambda with a public Lambda Function URL in the `ap-south-1` (Mumbai) region.

Proxy credentials are stored in AWS Secrets Manager under the secret name `tmview-bridge/proxy`. The Lambda execution role has permission to read the configured secret. Actual proxy credentials are not stored in the Git repository; `.env` is excluded through `.gitignore`, and `.env.example` contains placeholders only.

The Lambda function uses bounded HTTP timeouts and limited retry behavior. Proxy configuration errors fail closed rather than silently connecting directly.

The Function URL is publicly accessible without authentication so that reviewers can test the endpoints directly.

### e. Limitations and next steps

- **Proxy rotation:** Round-robin selection is local to each warm Lambda execution environment, not globally coordinated. A shared rate limiter using DynamoDB or SQS could provide stronger coordination.
- **Upstream reliability:** TMview's endpoint or WAF behavior may change. Monitoring and alerts for failed requests, unexpected response formats, and challenge pages would improve reliability.
- **Caching:** No result caching is currently implemented. A short-lived cache could reduce repeated upstream requests in a production environment.
- **Access control:** The Lambda Function URL is public and has no authentication or API key. API Gateway with suitable authentication and usage controls would be a production improvement.
- **Data variations:** The response mapping is based on observed TMview records. Some fields may be missing or null in other records, so additional edge-case testing would be useful.
- **Rate limiting:** The current application-level proxy selection and request controls are not a global rate limiter across Lambda environments.

## 3. Repository and Evidence

**GitHub repository:**

https://github.com/VRAJPATEL-07/tmview-live-data-bridge

**Sample response:** `Claw-Submission/sample-search-response.json`

**Evidence screenshots:** `Claw-Submission/evidence/`

The evidence folder contains screenshots documenting proxy connectivity, endpoint discovery, request details, response data, and successful deployment and endpoint testing.