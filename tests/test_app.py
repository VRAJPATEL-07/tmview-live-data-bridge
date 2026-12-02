"""Offline tests (no network): routing, TMview requests, parsing, and errors."""
import json
import os
import sys
import types

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import app  # noqa: E402


def call(path, qs=None, method="GET"):
    response = app.lambda_handler(
        {
            "rawPath": path,
            "queryStringParameters": qs,
            "requestContext": {"http": {"method": method}},
        }
    )
    return response["statusCode"], json.loads(response["body"])


class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=None):
        self.status_code = status_code
        self.payload = payload
        self.json_error = json_error
        self.headers = {"content-type": "application/json"}
        self.text = ""

    def json(self):
        if self.json_error:
            raise self.json_error
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeClientError(Exception):
    def __init__(self, response):
        self.response = response

    def __str__(self):
        return "sensitive-error-marker"


class FakeBotoCoreError(Exception):
    pass


class FakeSession:
    def __init__(self, ip_url, post_responses=None, warmup_response=None):
        self.ip_url = ip_url
        self.post_responses = list(post_responses or [FakeResponse(payload={})])
        self.warmup_response = warmup_response or FakeResponse(payload={})
        self.ip_response = FakeResponse(payload={"ip": "198.51.100.10"})
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url == self.ip_url:
            return self.ip_response
        return self.warmup_response

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        response = self.post_responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def install_fake_secrets_manager(monkeypatch, response=None, error=None):
    calls = {}

    class FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeSecretsClient:
        def get_secret_value(self, SecretId):
            calls["secret_id"] = SecretId
            if error is not None:
                raise error
            return response

    def create_client(service_name, config):
        calls["service_name"] = service_name
        calls["config"] = config
        return FakeSecretsClient()

    boto3_module = types.ModuleType("boto3")
    boto3_module.client = create_client
    botocore_module = types.ModuleType("botocore")
    botocore_module.__path__ = []
    config_module = types.ModuleType("botocore.config")
    config_module.Config = FakeConfig
    exceptions_module = types.ModuleType("botocore.exceptions")
    exceptions_module.BotoCoreError = FakeBotoCoreError
    exceptions_module.ClientError = FakeClientError
    monkeypatch.setitem(sys.modules, "boto3", boto3_module)
    monkeypatch.setitem(sys.modules, "botocore", botocore_module)
    monkeypatch.setitem(sys.modules, "botocore.config", config_module)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", exceptions_module)
    return calls, FakeClientError, FakeBotoCoreError


def configure_fake(
    monkeypatch,
    payload=None,
    post_responses=None,
    warmup_response=None,
):
    ip_url = "https://ip-echo.test/"
    session = FakeSession(
        ip_url,
        post_responses=post_responses
        or [FakeResponse(payload=payload if payload is not None else {})],
        warmup_response=warmup_response,
    )
    created_sessions = []

    def new_session(proxy):
        created_sessions.append((proxy, session))
        return session

    monkeypatch.setattr(app, "IP_ECHO_URL", ip_url)
    monkeypatch.setattr(app, "TMVIEW_BASE", "https://www.tmdn.org")
    monkeypatch.setattr(app, "WARMUP_PATH", "/tmview/")
    monkeypatch.setattr(
        app, "SEARCH_PATH", "/tmview/api/search/results?translate=true"
    )
    monkeypatch.setattr(app, "pick_proxy", lambda: "http://proxy.test:8080")
    monkeypatch.setattr(app, "new_session", new_session)
    monkeypatch.setattr(app, "throttle", lambda: None)
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    return session, created_sessions


def test_secrets_manager_json_is_loaded_with_bounded_sdk_config(monkeypatch):
    proxies = "http://user:pass@proxy-1.test:8080,http://user:pass@proxy-2.test:8080"
    calls, _, _ = install_fake_secrets_manager(
        monkeypatch,
        response={"SecretString": json.dumps({"proxy_urls": proxies})},
    )
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setenv("PROXY_URLS", "http://fallback:pass@fallback.test:8080")
    monkeypatch.setattr(app, "_proxies", None)
    monkeypatch.setattr(app, "_proxy_index", 0)

    assert app.load_proxies() == proxies.split(",")
    assert calls["service_name"] == "secretsmanager"
    assert calls["secret_id"] == "tmview-bridge/proxy"
    assert calls["config"].kwargs == {
        "connect_timeout": app.SECRET_CONNECT_TIMEOUT,
        "read_timeout": app.SECRET_READ_TIMEOUT,
        "retries": {"mode": "standard", "total_max_attempts": 1},
    }


def test_plaintext_secret_format_remains_supported(monkeypatch):
    plaintext = (
        "http://user:pass@proxy-1.test:8080\n"
        "http://user:pass@proxy-2.test:8080"
    )
    install_fake_secrets_manager(
        monkeypatch, response={"SecretString": plaintext}
    )
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setattr(app, "_proxies", None)

    assert app.load_proxies() == plaintext.splitlines()


@pytest.mark.parametrize(
    "secret_string",
    [
        '{"proxy_urls":',
        "{}",
        "not-json",
        '{"proxy_urls": ["http://user:pass@proxy.test:8080"]}',
        '{"proxy_urls": ""}',
        '{"proxy_urls": "   "}',
        "[]",
        "",
    ],
)
def test_malformed_or_empty_secret_configuration_is_rejected(
    monkeypatch, secret_string
):
    install_fake_secrets_manager(
        monkeypatch, response={"SecretString": secret_string}
    )
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setattr(app, "_proxies", None)

    with pytest.raises(app.HttpError) as error:
        app.load_proxies()

    assert error.value.status == 503
    if secret_string:
        assert secret_string not in error.value.message


def test_secret_without_secret_string_is_rejected(monkeypatch):
    install_fake_secrets_manager(monkeypatch, response={"SecretBinary": b"data"})
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setattr(app, "_proxies", None)

    with pytest.raises(app.HttpError) as error:
        app.load_proxies()

    assert error.value.status == 503


@pytest.mark.parametrize(
    "proxy_url",
    [
        "ftp://user:pass@proxy.test:8080",
        "http://proxy.test:8080",
        "http://user:pass@proxy.test",
        "http://user:pass@proxy.test:notaport",
        "http://user:pass@proxy.test:8080/path",
        "http://user:pass@proxy.test:8080?token=value",
        "http://user:bad%zz@proxy.test:8080",
    ],
)
def test_invalid_proxy_url_is_rejected(monkeypatch, proxy_url):
    monkeypatch.delenv("PROXY_SECRET_NAME", raising=False)
    monkeypatch.setenv("PROXY_URLS", proxy_url)
    monkeypatch.setattr(app, "_proxies", None)

    with pytest.raises(app.HttpError) as error:
        app.load_proxies()

    assert error.value.status == 503
    assert proxy_url not in error.value.message


def test_missing_secret_fails_closed_without_env_fallback(monkeypatch, caplog):
    install_fake_secrets_manager(
        monkeypatch,
        error=FakeClientError({"Error": {"Code": "ResourceNotFoundException"}}),
    )
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setenv("PROXY_URLS", "http://fallback:pass@fallback.test:8080")
    monkeypatch.setattr(app, "_proxies", None)
    monkeypatch.setattr(
        app,
        "new_session",
        lambda _proxy: pytest.fail("must not create a direct or proxy session"),
    )

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 503
    assert body == {"error": "Configured proxy secret was not found"}
    assert "sensitive-error-marker" not in caplog.text


def test_secrets_manager_errors_are_sanitized_in_api_and_logs(monkeypatch, caplog):
    install_fake_secrets_manager(monkeypatch)
    error = FakeClientError({"Error": {"Code": "AccessDeniedException"}})
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setattr(app, "_proxies", None)

    def raise_error(service_name, config):
        raise error

    fake_boto3 = sys.modules["boto3"]
    monkeypatch.setattr(fake_boto3, "client", raise_error)

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 503
    assert body == {"error": "Unable to retrieve configured proxy secret"}
    assert "sensitive-error-marker" not in body["error"]
    assert "sensitive-error-marker" not in caplog.text


def test_secrets_manager_transport_error_is_sanitized(monkeypatch, caplog):
    install_fake_secrets_manager(
        monkeypatch, error=FakeBotoCoreError("sensitive-error-marker")
    )
    monkeypatch.setenv("PROXY_SECRET_NAME", "tmview-bridge/proxy")
    monkeypatch.setattr(app, "_proxies", None)

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 503
    assert body == {"error": "Unable to retrieve configured proxy secret"}
    assert "sensitive-error-marker" not in body["error"]
    assert "sensitive-error-marker" not in caplog.text


def test_invalid_proxy_error_is_sanitized_in_api_and_logs(monkeypatch, caplog):
    secret_marker = "secret-marker-not-for-logs"
    monkeypatch.delenv("PROXY_SECRET_NAME", raising=False)
    monkeypatch.setenv(
        "PROXY_URLS", f"http://user:{secret_marker}@proxy.test:notaport"
    )
    monkeypatch.setattr(app, "_proxies", None)
    monkeypatch.setattr(
        app,
        "new_session",
        lambda _proxy: pytest.fail("invalid proxy must be rejected before use"),
    )

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 503
    assert secret_marker not in json.dumps(body)
    assert secret_marker not in caplog.text


def sample_payload(page=1):
    return {
        "tradeMarks": [
            {
                "ST13": "CR500002002000163",
                "tmName": "NIKE",
                "tmOffice": "CR",
                "applicationNumber": "2002-000163",
                "tradeMarkStatus": "Registered",
                "niceClass": [9],
                "applicantName": ["NIKE INNOVATE C.V."],
            }
        ],
        "page": page,
        "totalPages": 533,
        "totalResults": 15989,
    }


def test_search_uses_confirmed_request_and_one_proxy_session(monkeypatch):
    session, created = configure_fake(monkeypatch, payload=sample_payload())

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 200
    assert body["page"] == 1
    assert body["total_results"] == 15989
    assert body["total_pages"] == 533
    assert body["count"] == 1
    assert body["results"][0]["name"] == "NIKE"
    assert body["results"][0]["application_number"] == "2002-000163"
    assert body["egress_ip"] == "198.51.100.10"

    assert created == [("http://proxy.test:8080", session)]
    assert [(method, url) for method, url, _ in session.calls] == [
        ("GET", "https://ip-echo.test/"),
        ("GET", "https://www.tmdn.org/tmview/"),
        (
            "POST",
            "https://www.tmdn.org/tmview/api/search/results?translate=true",
        ),
    ]
    post_kwargs = session.calls[-1][2]
    assert [call[2]["timeout"] for call in session.calls] == [
        app.HTTP_TIMEOUT,
        app.HTTP_TIMEOUT,
        app.HTTP_TIMEOUT,
    ]
    assert post_kwargs["json"] == {
        "page": "1",
        "pageSize": "30",
        "criteria": "C",
        "basicSearch": "nike",
        "newPage": True,
    }
    assert post_kwargs["headers"] == {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://www.tmdn.org",
        "Referer": "https://www.tmdn.org/tmview/",
    }


@pytest.mark.parametrize(("client_page", "upstream_page"), [(1, 1), (2, 2)])
def test_page_mapping(client_page, upstream_page, monkeypatch):
    session, _ = configure_fake(
        monkeypatch, payload=sample_payload(page=upstream_page)
    )

    status, body = call(
        "/search", {"q": "nike", "page": str(client_page)}
    )

    assert status == 200
    assert body["page"] == client_page
    post_call = next(call for call in session.calls if call[0] == "POST")
    assert post_call[2]["json"]["page"] == str(client_page)
    assert app.parse_payload(sample_payload(page=upstream_page))[2] == upstream_page


def test_zero_based_upstream_metadata_preserves_public_page(monkeypatch):
    monkeypatch.setattr(app, "UPSTREAM_PAGE_BASE", 0)
    configure_fake(monkeypatch, payload=sample_payload(page=0))

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 200
    assert body["page"] == 1
    assert app.parse_payload(sample_payload(page=0))[2] == 0


def test_unexpected_upstream_page_is_rejected(monkeypatch):
    configure_fake(monkeypatch, payload=sample_payload(page=1))

    status, body = call("/search", {"q": "nike", "page": "2"})

    assert status == 502
    assert body["error"] == "TMview returned an unexpected current page"


def test_parse_empty_records_even_with_nonzero_total():
    payload = {
        "tradeMarks": [],
        "page": 2,
        "totalPages": 8,
        "totalResults": 23,
    }

    records, total, page, total_pages = app.parse_payload(payload)

    assert records == []
    assert total == 23
    assert (page, total_pages) == (2, 8)


def test_missing_optional_record_fields_are_safe():
    mapped = app.map_record({"tmName": "OPTIONAL FIELDS"})

    assert mapped["name"] == "OPTIONAL FIELDS"
    assert mapped["office"] is None
    assert mapped["nice_classes"] == []
    assert mapped["applicant"] is None
    assert mapped["st13"] is None
    assert mapped["source_url"] is None
    assert app.map_record({"niceClass": 4.5})["nice_classes"] == []


def test_pagination_metadata_can_be_absent():
    records, total, page, total_pages = app.parse_payload({"tradeMarks": []})

    assert records == []
    assert total == 0
    assert page is None
    assert total_pages is None


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"foo": 1},
        {"tradeMarks": None},
        {"tradeMarks": "not a list"},
        {"tradeMarks": ["not an object"]},
        {"tradeMarks": [], "page": "not-a-number"},
        {"tradeMarks": [], "totalPages": -1},
    ],
)
def test_malformed_response_shapes_raise_http_error(payload):
    with pytest.raises(app.HttpError) as error:
        app.parse_payload(payload)

    assert error.value.status == 502


def test_non_json_upstream_response_is_a_502(monkeypatch):
    session, _ = configure_fake(
        monkeypatch,
        post_responses=[FakeResponse(json_error=ValueError("not JSON"))],
    )

    with pytest.raises(app.HttpError) as error:
        app.fetch_tmview(session, "nike", 1)

    assert error.value.status == 502


def test_429_is_not_retried(monkeypatch):
    session, _ = configure_fake(
        monkeypatch, post_responses=[FakeResponse(status_code=429)]
    )

    with pytest.raises(app.HttpError) as error:
        app.fetch_tmview(session, "nike", 1)

    assert error.value.status == 429
    assert len([call for call in session.calls if call[0] == "POST"]) == 1


def test_persistent_5xx_retries_only_once(monkeypatch):
    session, _ = configure_fake(
        monkeypatch,
        post_responses=[
            FakeResponse(status_code=503),
            FakeResponse(status_code=503),
        ],
    )

    with pytest.raises(app.HttpError) as error:
        app.fetch_tmview(session, "nike", 1)

    assert error.value.status == 502
    assert len([call for call in session.calls if call[0] == "POST"]) == 2


def test_post_timeout_retries_once_with_bounded_delay(monkeypatch):
    session, _ = configure_fake(
        monkeypatch,
        post_responses=[
            requests.Timeout("sensitive-proxy-marker"),
            FakeResponse(payload=sample_payload()),
        ],
    )
    delays = []
    monkeypatch.setattr(app.time, "sleep", delays.append)

    payload = app.fetch_tmview(session, "nike", 1)

    assert payload == sample_payload()
    assert len([call for call in session.calls if call[0] == "POST"]) == 2
    assert delays == [app.RETRY_DELAY_SECONDS]


def test_failed_warmup_stops_before_search(monkeypatch):
    session, _ = configure_fake(
        monkeypatch, warmup_response=FakeResponse(status_code=503)
    )

    with pytest.raises(app.HttpError) as error:
        app.fetch_tmview(session, "nike", 1)

    assert error.value.status == 502
    assert not [call for call in session.calls if call[0] == "POST"]


def test_health_uses_proxy_and_returns_egress_ip(monkeypatch):
    session, created = configure_fake(monkeypatch)

    status, body = call("/health")

    assert status == 200
    assert body == {"status": "ok", "egress_ip": "198.51.100.10"}
    assert created == [("http://proxy.test:8080", session)]
    assert [call[0] for call in session.calls] == ["GET"]


def test_missing_proxy_configuration_returns_503(monkeypatch):
    monkeypatch.setattr(app, "_proxies", None)
    monkeypatch.delenv("PROXY_URLS", raising=False)
    monkeypatch.delenv("PROXY_SECRET_NAME", raising=False)

    status, body = call("/search", {"q": "nike", "page": "1"})

    assert status == 503
    assert "No proxy configured" in body["error"]


def test_proxy_selection_round_robins_within_process(monkeypatch):
    proxies = ["http://proxy-1.test", "http://proxy-2.test", "http://proxy-3.test"]
    monkeypatch.setattr(app, "_proxies", proxies)
    monkeypatch.setattr(app, "_proxy_index", 0)

    selected = [app.pick_proxy() for _ in range(7)]

    assert selected == proxies + proxies + proxies[:1]


def test_route_validation_and_method_errors():
    assert call("/search")[0] == 400
    assert call("/search", {"q": "nike", "page": "abc"})[0] == 400
    assert call("/search", {"q": "nike", "page": "0"})[0] == 400
    assert call("/search", {"q": "nike"}, method="POST")[0] == 405
    assert call("/nope")[0] == 404


def test_new_session_routes_http_and_https_through_same_proxy():
    session = app.new_session("http://proxy.test:8080")

    assert session.proxies == {
        "http": "http://proxy.test:8080",
        "https": "http://proxy.test:8080",
    }
    session.close()
