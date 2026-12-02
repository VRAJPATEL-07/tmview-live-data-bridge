# Take-Home Submission: TMview Live Data Bridge

**Candidate:** Vraj <LAST NAME> · <COLLEGE> · Submitted <DATE/TIME IST>

> **Fill in every `<<...>>` from your own test runs before sending. Delete this box.**
> Nothing below is claimed as done unless you have actually done it. Honesty is scored.

## 1. Live URLs
- Health: `<<https://xxxx.lambda-url.ap-south-1.on.aws/health>>`
- Search: `<<https://xxxx.lambda-url.ap-south-1.on.aws/search?q=nike&page=1>>`
- Code: `<<GitHub link>>`

Example call: `curl "<<BASE>>/search?q=nike&page=1"`

```json
<<paste the real JSON from your run, trimmed to 2 results if long>>
```
Health: `<<{"status":"ok","egress_ip":"..."}>>`

## 2. Write-up

### a. How I found the data endpoint
The page HTML contains no results; the Angular front end loads them with a separate XHR.
In DevTools → Network → Fetch/XHR, searching "nike" shows:

- **Method/URL:** `POST https://www.tmdn.org/tmview/api/search/results`
- **Body (JSON):** `{"page":"1","pageSize":"30","criteria":"C","basicSearch":"nike"}`
  (`criteria` must be uppercase `C`; other values return 400. Paging changes only `page`.)
- **Key headers:** `Content-Type: application/json`, `Accept: application/json`, `Origin` and `Referer` = `https://www.tmdn.org/tmview/`, browser-like `User-Agent`.
- **Cookies/token:** `<<list the cookies you saw set by the first page load, or "none required">>`
- **Observed in my own Network tab:** `<<confirm status, response keys, whether page is 0- or 1-based>>`

My server makes exactly this: a warm-up `GET /tmview/` (to obtain session cookies), then the POST above, over one proxy.

### b. What broke first and how I fixed it
`<<Describe what REALLY happened, e.g. "direct call from Lambda returned HTML challenge / 403 / empty", "400 because criteria lowercase", "page was 0-based". Keep to what you observed.>>`

### c. Proxy
- **Provider:** `<<e.g. Webshare / Decodo trial>>`, residential/ISP IPs so the exit is not an AWS datacenter IP.
- **Rotation:** one proxy chosen at random from the configured pool (or the provider's rotating gateway) per request; IP-echo and TMview calls share that same proxy, and there is no direct fallback.
- **Evidence:** direct from Lambda: `<<result>>`. Via proxy: `<<result>>`. `/health` egress IPs on 3 calls: `<<ip1, ip2, ip3>>`; Lambda's own IP would be `<<AWS range>>`.

### d. Deployment and secrets
AWS SAM: Lambda (Python 3.13) with a Function URL, in `<<region>>`. Proxy credentials are in AWS Secrets Manager and read at runtime by an IAM policy scoped to that one secret; none are in the repo (`.env` is git-ignored, `.env.example` has placeholders). Reserved concurrency 2 and a 1 s minimum gap between upstream calls limit load on TMview. The URL stays up until `<<date>>` (5+ days).

### e. Limitations / next steps
- Field mapping verified against `<<N>>` real responses only; unusual records may have null fields.
- The per-container throttle is not global across Lambda containers; I'd use DynamoDB/SQS rate limiting.
- TMview's WAF or endpoint could change without notice; I'd add monitoring and an alert on non-JSON/challenge responses.
- No result caching (by requirement); a short cache would be the first thing I'd add in production.
- Function URL is public with no auth/API key; I'd put API Gateway + usage plan in front.
- `<<anything else not done or flaky>>`

---
## Email to send (reply to the original thread)
**To:** aditya@clawlaw.in, claw.lawyers@gmail.com
**Subject:** Take-Home Submission — Vraj <LAST NAME>, <COLLEGE>

Hi Team Claw,

Please find my Round 1 submission:

1. Live endpoints
   - /health: <<URL>>
   - /search: <<URL>> (example: `?q=nike&page=1`; JSON in the attached write-up)
2. Code: <<GitHub link>>
3. Write-up: attached (<=1.5 pages).

The service will stay live until <<date>>. I have noted in section (e) what is not done or limited.

Thanks,
Vraj <LAST NAME>
<<phone>> · <<email>>
