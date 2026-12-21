import sys
import time

import pytest
import requests
import responses

from psr.lakehouse.connector import Connector
from psr.lakehouse.exceptions import LakehouseAuthError, LakehouseError

# What GET /query/whoami actually serves: who you are and what you are on.
IDENTITY = {
    "full_name": "Someone",
    "email": "someone@psr-inc.com",
    "subscription": {"id": "a810e62f", "name": "PSR Staff", "description": "Internal access"},
}


def _mock_health_check(base_url):
    """Add a mock health check response for the given base URL."""
    responses.add(
        responses.GET,
        f"{base_url}/health-check/",
        json=True,
        status=200,
    )


def _mock_whoami(base_url, json=IDENTITY, status=200):
    """Add a mock for the authenticated probe initialize() makes."""
    responses.add(
        responses.GET,
        f"{base_url}/query/whoami",
        json=json,
        status=status,
    )


def _mock_startup(base_url):
    """Both calls initialize() makes: reachability, then the token."""
    _mock_health_check(base_url)
    _mock_whoami(base_url)


class TestConnectorInitialization:
    @responses.activate
    def test_initialize_with_base_url(self):
        """Test initialization with explicit base URL."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://custom-api.example.com")
        connector.initialize(base_url="https://custom-api.example.com")

        assert connector._base_url == "https://custom-api.example.com"
        assert connector._is_initialized is True

    @responses.activate
    def test_initialize_strips_trailing_slash(self):
        """Test that trailing slash is stripped from base URL."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://api.example.com")
        connector.initialize(base_url="https://api.example.com/")

        assert connector._base_url == "https://api.example.com"

    @responses.activate
    def test_initialize_from_environment_variable(self, monkeypatch):
        """Test initialization from environment variable."""
        monkeypatch.setenv("LAKEHOUSE_API_URL", "https://env-api.example.com")

        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://env-api.example.com")
        connector.initialize()

        assert connector._base_url == "https://env-api.example.com"

    def test_initialize_raises_error_without_url(self, monkeypatch):
        """Test that initialization raises error when no URL is provided."""
        monkeypatch.delenv("LAKEHOUSE_API_URL", raising=False)

        connector = Connector.__new__(Connector)
        connector._is_initialized = False
        monkeypatch.delattr(connector, "_base_url")

        with pytest.raises(LakehouseError, match="API base URL not provided"):
            connector.initialize()

    @responses.activate
    def test_a_failed_initialize_keeps_its_url_for_the_automatic_retry(self, monkeypatch):
        """With no LAKEHOUSE_API_URL, the URL given to the call that failed is
        the only one there is."""
        monkeypatch.delenv("LAKEHOUSE_API_URL", raising=False)
        connector = Connector.__new__(Connector)
        url = "https://given-api.example.com"

        responses.add(responses.GET, f"{url}/health-check/", status=500)
        with pytest.raises(LakehouseError, match="Health check failed"):
            connector.initialize(url)
        connector._is_initialized = False

        responses.replace(responses.GET, f"{url}/health-check/", json=True)
        _mock_whoami(url)
        responses.add(responses.GET, f"{url}/query/schema", json={})
        assert connector.get("/query/schema") == {}

    @responses.activate
    def test_initialize_health_check_success(self):
        """Test that initialization succeeds when health check returns true."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://api.example.com")
        connector.initialize(base_url="https://api.example.com")

        assert connector._is_initialized is True
        assert len(responses.calls) == 2
        assert responses.calls[0].request.url == "https://api.example.com/health-check/"
        assert "/query/whoami" in responses.calls[1].request.url

    @responses.activate
    def test_initialize_creates_session_with_retries(self):
        """Test that initialization creates a reusable session with retry configuration."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://api.example.com")
        connector.initialize(base_url="https://api.example.com")

        retries = connector._session.get_adapter("https://api.example.com").max_retries
        assert retries.total == 3
        assert retries.backoff_factor == 1
        assert set(retries.status_forcelist) == {502, 503}
        assert set(retries.allowed_methods) == {"GET", "POST"}
        assert retries.respect_retry_after_header is False
        assert retries.raise_on_status is False
        # A query that outlives its timeout is not run again.
        assert retries.read == 0

    @responses.activate
    def test_initialize_health_check_failure_error_status(self):
        """An error body is JSON too, and truthy: the status is what says the API is down."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        responses.add(
            responses.GET,
            "https://api.example.com/health-check/",
            json={"detail": "Service unavailable."},
            status=503,
        )

        with pytest.raises(LakehouseError, match="Health check failed"):
            connector.initialize(base_url="https://api.example.com")

        assert connector._is_initialized is False

    @responses.activate
    def test_initialize_health_check_failure_non_truthy(self):
        """Test that initialization fails when health check returns non-truthy response."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        responses.add(
            responses.GET,
            "https://api.example.com/health-check/",
            json=False,
            status=200,
        )

        with pytest.raises(LakehouseError, match="Health check failed"):
            connector.initialize(base_url="https://api.example.com")

        assert connector._is_initialized is False

    @responses.activate
    def test_initialize_health_check_connection_error(self):
        """Test that initialization fails when health check endpoint is unreachable."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        responses.add(
            responses.GET,
            "https://api.example.com/health-check/",
            body=requests.exceptions.ConnectionError("Connection refused"),
        )

        with pytest.raises(LakehouseError, match="Health check failed"):
            connector.initialize(base_url="https://api.example.com")

        assert connector._is_initialized is False


class TestConnectorRequests:
    @responses.activate
    def test_post_request(self):
        """Test POST request."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://test-api.example.com")
        connector.initialize(base_url="https://test-api.example.com")

        mock_response = {"data": [{"value": 1}], "pagination": {"has_next": False}}

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=mock_response,
            status=200,
        )

        result = connector.post("/query/", {"query_data": ["Model.column"]})

        assert result == mock_response
        assert len(responses.calls) == 3  # health check + whoami + POST

    @responses.activate
    def test_post_request_with_params(self):
        """Test POST request with query parameters."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://test-api.example.com")
        connector.initialize(base_url="https://test-api.example.com")

        mock_response = {"data": [], "pagination": {"has_next": False}}

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=mock_response,
            status=200,
        )

        result = connector.post("/query/", {"query_data": []}, params={"page": 1, "page_size": 100})

        assert result == mock_response
        assert "page=1" in responses.calls[2].request.url
        assert "page_size=100" in responses.calls[2].request.url

    @responses.activate
    def test_get_request(self):
        """Test GET request."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://test-api.example.com")
        connector.initialize(base_url="https://test-api.example.com")

        mock_response = {"CCEESpotPrice": {"table_name": "ccee_spot_price", "columns": []}}

        responses.add(
            responses.GET,
            "https://test-api.example.com/query/schema",
            json=mock_response,
            status=200,
        )

        result = connector.get("/query/schema")

        assert result == mock_response
        assert len(responses.calls) == 3  # health check + whoami + GET

    @responses.activate
    def test_get_request_with_path_parameter(self):
        """Test GET request with path parameter."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://test-api.example.com")
        connector.initialize(base_url="https://test-api.example.com")

        mock_response = {"model_name": "CCEESpotPrice", "table_name": "ccee_spot_price", "columns": []}

        responses.add(
            responses.GET,
            "https://test-api.example.com/query/schema/CCEESpotPrice",
            json=mock_response,
            status=200,
        )

        result = connector.get("/query/schema/CCEESpotPrice")

        assert result == mock_response

    @responses.activate
    def test_post_request_http_error(self):
        """Test POST request handling HTTP errors."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://test-api.example.com")
        connector.initialize(base_url="https://test-api.example.com")

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json={"detail": "Invalid model"},
            status=400,
        )

        with pytest.raises(LakehouseError, match="HTTP"):
            connector.post("/query/", {"query_data": ["InvalidModel.column"]})

    @responses.activate
    def test_get_request_http_error(self):
        """Test GET request handling HTTP errors."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://test-api.example.com")
        connector.initialize(base_url="https://test-api.example.com")

        responses.add(
            responses.GET,
            "https://test-api.example.com/query/schema/InvalidModel",
            json={"detail": "Model not found"},
            status=404,
        )

        with pytest.raises(LakehouseError, match="HTTP"):
            connector.get("/query/schema/InvalidModel")

    @pytest.mark.parametrize("method", ["POST", "GET"])
    @responses.activate
    def test_a_504_is_raised_once_with_the_server_detail(self, method):
        """A 504 is the server cancelling the query at its statement timeout:
        the same query fails the same way, and the detail says how to narrow it."""
        from psr.lakehouse.connector import connector

        responses.add(
            method,
            "https://test-api.example.com/query/",
            json={"detail": "The query took longer than 60 seconds and was cancelled."},
            status=504,
        )

        with pytest.raises(LakehouseError, match="HTTP 504 .* took longer than 60 seconds and was cancelled"):
            connector.post("/query/", {}) if method == "POST" else connector.get("/query/")

        assert len(responses.calls) == 1

    @pytest.mark.parametrize("status", [502, 503])
    @responses.activate
    def test_a_502_or_503_is_still_retried(self, status):
        from psr.lakehouse.connector import connector

        responses.add(responses.POST, "https://test-api.example.com/query/", status=status)
        responses.add(responses.POST, "https://test-api.example.com/query/", json={"data": []}, status=200)

        assert connector.post("/query/", {}) == {"data": []}
        assert len(responses.calls) == 2

    @pytest.mark.parametrize("status", [502, 503])
    @responses.activate
    def test_a_502_or_503_that_persists_carries_the_server_detail(self, status):
        from psr.lakehouse.connector import connector

        responses.add(
            responses.POST, "https://test-api.example.com/query/", json={"detail": "Warming up."}, status=status
        )

        with pytest.raises(LakehouseError, match=f"HTTP {status} .* Warming up"):
            connector.post("/query/", {})

        assert len(responses.calls) == 4  # the first attempt and three retries

    @responses.activate
    def test_only_a_short_429_is_waited_out(self, monkeypatch):
        """The concurrency limit asks for seconds; a spent weekly quota asks for
        days, and must raise rather than hang."""
        from psr.lakehouse.connector import connector

        sleeps = []
        monkeypatch.setattr(time, "sleep", sleeps.append)
        url = "https://test-api.example.com/query/"
        responses.add(responses.POST, url, headers={"Retry-After": "2"}, status=429)
        responses.add(responses.POST, url, json={"data": []}, status=200)
        assert connector.post("/query/", {}) == {"data": []}
        assert sleeps == [2]

        responses.add(
            responses.POST, url, json={"detail": "Quota spent."}, headers={"Retry-After": "86400"}, status=429
        )
        with pytest.raises(LakehouseError, match="Quota spent"):
            connector.post("/query/", {})
        assert sleeps == [2]

    @responses.activate
    def test_auto_initialize_on_post(self, monkeypatch):
        """Test that connector auto-initializes on first POST request."""
        monkeypatch.setenv("LAKEHOUSE_API_URL", "https://auto-init-api.example.com")

        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://auto-init-api.example.com")

        mock_response = {"data": [], "pagination": {"has_next": False}}

        responses.add(
            responses.POST,
            "https://auto-init-api.example.com/query/",
            json=mock_response,
            status=200,
        )

        result = connector.post("/query/", {"query_data": []})

        assert connector._is_initialized is True
        assert result == mock_response

    @responses.activate
    def test_auto_initialize_on_get(self, monkeypatch):
        """Test that connector auto-initializes on first GET request."""
        monkeypatch.setenv("LAKEHOUSE_API_URL", "https://auto-init-api.example.com")

        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://auto-init-api.example.com")

        mock_response = {}

        responses.add(
            responses.GET,
            "https://auto-init-api.example.com/query/schema",
            json=mock_response,
            status=200,
        )

        result = connector.get("/query/schema")

        assert connector._is_initialized is True
        assert result == mock_response


class TestConnectorAuthentication:
    """The PAT the client now carries on every request.

    A token is not mandatory yet: the API is being gated, so a missing one
    warns and carries on until it is. What must hold today is that a token,
    when present, is attached to everything and resolved once at startup, and
    that it never turns up in an error message.
    """

    @responses.activate
    def test_token_is_sent_on_every_request(self, capsys):
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://api.example.com")
        connector.initialize(base_url="https://api.example.com", pat="psr_explicit")

        # Naming the holder is how a stale token gets caught before a day's work
        # is attributed to someone else.
        assert "Welcome, Someone!" in capsys.readouterr().err

        responses.add(
            responses.POST,
            "https://api.example.com/query/",
            json={"data": [], "pagination": {"has_next": False}},
            status=200,
        )
        connector.post("/query/", {"query_data": []})

        # The startup probes included, not just the query.
        for call in responses.calls:
            assert call.request.headers["Authorization"] == "Bearer psr_explicit"

    @responses.activate
    def test_token_falls_back_to_the_environment(self, monkeypatch):
        # Stripped: a token read from a file ends in a newline, which requests would echo whole.
        monkeypatch.setenv("LAKEHOUSE_PAT", "psr_from_env\n")

        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_startup("https://api.example.com")
        connector.initialize(base_url="https://api.example.com")

        assert responses.calls[0].request.headers["Authorization"] == "Bearer psr_from_env"

    @responses.activate
    def test_missing_token_fails_at_initialize(self, monkeypatch):
        """The API refuses every query without a token, so say so on the line
        that set the client up, before any request goes out."""
        monkeypatch.delenv("LAKEHOUSE_PAT", raising=False)

        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        with pytest.raises(LakehouseAuthError, match="LAKEHOUSE_PAT"):
            connector.initialize(base_url="https://api.example.com")

        assert len(responses.calls) == 0

    @responses.activate
    def test_a_rejected_token_fails_at_initialize_without_naming_itself(self):
        """The point of probing at startup: a 401 on the line that set the token
        up, not one an hour into a job. And the message lands in a traceback,
        which lands in a notebook, which gets shared."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_health_check("https://api.example.com")
        _mock_whoami("https://api.example.com", json={"detail": "Invalid token."}, status=401)

        with pytest.raises(LakehouseAuthError, match="rejected") as error:
            connector.initialize(base_url="https://api.example.com", pat="psr_super_secret_value")

        assert "psr_super_secret_value" not in str(error.value)

    @pytest.mark.parametrize("token", ["psr_super_secret\nvalue", "psr_super_secret\u2013value"])
    @responses.activate
    def test_a_malformed_token_fails_at_initialize_without_naming_itself(self, token):
        """requests' own error for a bad header quotes the token whole, and a
        character outside latin-1 escapes as a raw UnicodeEncodeError."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        with pytest.raises(LakehouseAuthError, match="malformed") as error:
            connector.initialize(base_url="https://api.example.com", pat=token)

        assert "super_secret" not in str(error.value)
        assert len(responses.calls) == 0

    @responses.activate
    def test_a_failed_switch_of_token_leaves_nothing_of_the_last_one(self):
        """Not the old owner in whoami() while requests carry the new token:
        the next request initializes again, from the environment (the fixture's
        LAKEHOUSE_API_URL and LAKEHOUSE_PAT)."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False
        _mock_startup("https://api.example.com")
        connector.initialize(base_url="https://api.example.com", pat="psr_first")

        responses.replace(responses.GET, "https://api.example.com/query/whoami", json={"detail": "x"}, status=401)
        with pytest.raises(LakehouseAuthError, match="rejected"):
            connector.initialize(base_url="https://api.example.com", pat="psr_second")

        assert connector._is_initialized is False
        _mock_startup("https://test-api.example.com")
        assert connector.whoami() == IDENTITY
        assert responses.calls[-1].request.headers["Authorization"] == "Bearer psr_test_token"

    @responses.activate
    def test_no_active_plan_reads_differently_from_a_bad_token(self):
        """403 is not 401: the token is fine, the subscription is not, and
        telling someone to check their token sends them to the wrong page."""
        connector = Connector.__new__(Connector)
        connector._is_initialized = False

        _mock_health_check("https://api.example.com")
        _mock_whoami("https://api.example.com", json={"detail": "No active plan."}, status=403)

        # The server's own sentence survives: it is what distinguishes a lapsed
        # plan from having no account at all.
        with pytest.raises(LakehouseAuthError, match="No active plan"):
            connector.initialize(base_url="https://api.example.com", pat="psr_valid")


class TestConnectorUsage:
    @responses.activate
    def test_usage_refetches_and_prints_limits(self, capsys, monkeypatch):
        """Rows used move with every query, so usage() asks again rather than
        reporting what initialize() saw."""
        from psr.lakehouse.connector import connector

        monkeypatch.setattr(connector, "_pat", "psr_test_token")
        connector._identity = {**IDENTITY, "limits": {"weekly_row_quota": 1000, "weekly_rows_used": 0}}
        _mock_whoami(
            "https://test-api.example.com",
            json={
                **IDENTITY,
                "tables": ["CCEESpotPrice", "CCEEAgentProfile", "ONSLoadCurve"],
                "limits": {"weekly_row_quota": 1000, "weekly_rows_used": 250, "max_concurrent_queries": 4},
            },
        )

        connector.usage()

        out = capsys.readouterr().out
        assert "Someone <someone@psr-inc.com>" in out
        assert "PSR Staff (Internal access)" in out
        assert "3 available from 2 sources" in out
        assert "CCEE 2, ONS 1" in out
        assert "CCEESpotPrice" not in out
        assert "250 / 1,000 (25%)" in out
        assert "750 left this week" in out
        assert "oncurrent" not in out
        assert connector._identity["limits"]["weekly_rows_used"] == 250

    def test_format_usage_without_plan_or_quota(self):
        from psr.lakehouse.connector import _format_usage

        out = _format_usage(
            {
                "full_name": "Someone",
                "email": "someone@psr-inc.com",
                "subscription": None,
                "limits": {"weekly_row_quota": None, "weekly_rows_used": 12},
            },
            "https://api.example.com",
        )

        assert "Plan      none" in out
        assert "12 used (no quota)" in out

    def test_group_by_source(self):
        from psr.lakehouse.connector import _group_by_source

        assert _group_by_source(
            [
                "ONSEnergyBalanceSubsystem",
                "ONSLoadCurve",
                "CLCENPowerPlant",
                "CLCenSpotPriceNodeQuarterHourly",
                "DcideCompiledCurve",
            ]
        ) == {"CLCEN": 2, "Dcide": 1, "ONS": 2}


class TestScopedToken:
    """A server acting for several people: no token of its own, each request on
    the token of whoever it is for.

    What must hold: a request goes out only inside scoped_token(), with that
    block's token; concurrent callers never see each other's; and the default
    mode, one token for the process, is untouched.
    """

    URL = "https://test-api.example.com"

    def _server(self, monkeypatch):
        """Initialize as the MCP server does, with a LAKEHOUSE_PAT around that must be ignored."""
        from psr.lakehouse.connector import connector

        monkeypatch.setenv("LAKEHOUSE_PAT", "psr_from_env")
        _mock_health_check(self.URL)
        connector.initialize(self.URL, require_scoped_token=True)
        responses.calls.reset()
        return connector

    def _sent(self):
        return [call.request.headers.get("Authorization") for call in responses.calls]

    @responses.activate
    def test_initialize_needs_no_token_and_holds_none(self, monkeypatch, capsys):
        connector = self._server(monkeypatch)

        assert connector._is_initialized
        assert connector._pat is None
        assert "Authorization" not in connector._session.headers
        # No whoami probe: there is nobody to greet.
        assert "Welcome" not in capsys.readouterr().err

    @responses.activate
    def test_nothing_goes_out_outside_a_scope(self, monkeypatch, capsys):
        connector = self._server(monkeypatch)

        for call in (
            lambda: connector.get("/query/schema"),
            lambda: connector.post("/query/", {}),
            connector.whoami,
            connector.usage,
        ):
            with pytest.raises(LakehouseAuthError, match="outside scoped_token"):
                call()
        assert len(responses.calls) == 0

    @responses.activate
    def test_a_scope_sends_its_token_and_nested_scopes_restore_the_outer_one(self, monkeypatch):
        from psr.lakehouse.connector import _scoped_token

        connector = self._server(monkeypatch)
        responses.add(responses.GET, f"{self.URL}/query/schema", json={})
        responses.add(responses.POST, f"{self.URL}/query/", json={})

        with connector.scoped_token("psr_outer"):
            with connector.scoped_token("psr_inner"):
                connector.get("/query/schema")
            connector.post("/query/", {})

        assert self._sent() == ["Bearer psr_inner", "Bearer psr_outer"]
        assert _scoped_token.get() is None

    @responses.activate
    def test_the_scope_ends_with_the_block_even_when_it_raises(self, monkeypatch):
        connector = self._server(monkeypatch)

        with pytest.raises(RuntimeError), connector.scoped_token("psr_alice"):
            raise RuntimeError
        with pytest.raises(LakehouseAuthError, match="outside scoped_token"):
            connector.get("/query/schema")
        assert len(responses.calls) == 0

    @responses.activate
    def test_concurrent_threads_each_send_their_own_token(self, monkeypatch):
        """Both scopes are open before either request is built, and both
        requests are in flight together."""
        import contextvars
        import threading

        connector = self._server(monkeypatch)
        both_scoped = threading.Barrier(2, timeout=5)
        both_in_flight = threading.Barrier(2, timeout=5)
        seen = {}

        def answer(request):
            both_in_flight.wait()
            seen[request.url.rsplit("/", 1)[1]] = request.headers["Authorization"]
            return 200, {}, "{}"

        for who in ("psr_alice", "psr_bob"):
            responses.add_callback(responses.GET, f"{self.URL}/query/{who}", callback=answer)

        def caller(who):
            with connector.scoped_token(who):
                both_scoped.wait()
                connector.get(f"/query/{who}")

        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(caller, who))
            for who in ("psr_alice", "psr_bob")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert seen == {"psr_alice": "Bearer psr_alice", "psr_bob": "Bearer psr_bob"}

    @responses.activate
    def test_concurrent_asyncio_tasks_each_send_their_own_token(self, monkeypatch):
        import asyncio

        connector = self._server(monkeypatch)
        responses.add(responses.GET, f"{self.URL}/query/schema", json={})

        async def caller(who, barrier):
            with connector.scoped_token(who):
                for _ in range(3):
                    await barrier.wait()
                    connector.get("/query/schema", params={"who": who})

        async def main():
            barrier = asyncio.Barrier(2)
            await asyncio.gather(caller("psr_alice", barrier), caller("psr_bob", barrier))

        asyncio.run(main())

        sent = [(c.request.url.rsplit("=", 1)[1], c.request.headers["Authorization"]) for c in responses.calls]
        assert len(sent) == 6
        assert all(header == f"Bearer {who}" for who, header in sent)
        # Interleaved, not one caller after the other.
        assert {who for who, _ in sent[:2]} == {"psr_alice", "psr_bob"}

    @pytest.mark.parametrize("scope_in_worker", [False, True])
    @responses.activate
    def test_anyio_worker_threads_each_send_their_own_token(self, monkeypatch, scope_in_worker):
        """How an MCP server runs a tool: in anyio's thread pool, with the scope
        opened around the hand-off or inside the worker. The pool's threads,
        reused afterwards, keep nothing that lets an unscoped call through."""
        anyio = pytest.importorskip("anyio")
        import threading

        connector = self._server(monkeypatch)
        both_scoped = threading.Barrier(2, timeout=5)
        both_in_flight = threading.Barrier(2, timeout=5)
        seen = {}

        def answer(request):
            both_in_flight.wait()
            seen[request.url.rsplit("/", 1)[1]] = request.headers["Authorization"]
            return 200, {}, "{}"

        for who in ("psr_alice", "psr_bob"):
            responses.add_callback(responses.GET, f"{self.URL}/query/{who}", callback=answer)

        def work(who):
            if scope_in_worker:
                with connector.scoped_token(who):
                    both_scoped.wait()
                    connector.get(f"/query/{who}")
            else:
                both_scoped.wait()
                connector.get(f"/query/{who}")

        async def caller(who):
            if scope_in_worker:
                await anyio.to_thread.run_sync(work, who)
            else:
                with connector.scoped_token(who):
                    await anyio.to_thread.run_sync(work, who)

        async def main():
            async with anyio.create_task_group() as group:
                group.start_soon(caller, "psr_alice")
                group.start_soon(caller, "psr_bob")
            with pytest.raises(LakehouseAuthError, match="outside scoped_token"):
                await anyio.to_thread.run_sync(connector.get, "/query/schema")

        anyio.run(main)

        assert seen == {"psr_alice": "Bearer psr_alice", "psr_bob": "Bearer psr_bob"}
        assert len(responses.calls) == 2

    @pytest.mark.skipif(getattr(sys.flags, "thread_inherit_context", 0), reason="threads inherit context")
    @responses.activate
    def test_work_handed_to_a_plain_thread_pool_raises(self, monkeypatch):
        """A ThreadPoolExecutor does not carry the scope; with no token of the
        process's own to fall back to, the request is refused."""
        from concurrent.futures import ThreadPoolExecutor

        connector = self._server(monkeypatch)

        with connector.scoped_token("psr_alice"), ThreadPoolExecutor(1) as pool:
            with pytest.raises(LakehouseAuthError, match="outside scoped_token"):
                pool.submit(connector.get, "/query/schema").result()
        assert len(responses.calls) == 0

    @responses.activate
    def test_whoami_and_usage_answer_for_the_scoped_token(self, monkeypatch, capsys):
        """get_model_name() reads the table names from whoami(), so it must be
        the plan of whoever the request is for, asked each time and never kept."""
        connector = self._server(monkeypatch)
        alice = {**IDENTITY, "full_name": "Alice", "email": "alice@example.com"}
        _mock_whoami(self.URL, json=alice)

        with connector.scoped_token("psr_alice"):
            assert connector.whoami() == alice
            connector.usage()

        assert "Alice <alice@example.com>" in capsys.readouterr().out
        assert self._sent() == ["Bearer psr_alice"] * 2
        assert connector._identity is None

    @responses.activate
    def test_a_waited_out_429_retries_with_the_scoped_token(self, monkeypatch):
        import time

        connector = self._server(monkeypatch)
        monkeypatch.setattr(time, "sleep", lambda seconds: None)
        for _ in range(3):
            responses.add(responses.POST, f"{self.URL}/query/", headers={"Retry-After": "2"}, status=429)
        responses.add(responses.POST, f"{self.URL}/query/", json={})

        with connector.scoped_token("psr_alice"):
            connector.post("/query/", {})

        # Three waits, then the last attempt, on the same token.
        assert self._sent() == ["Bearer psr_alice"] * 4

    @responses.activate
    def test_a_cookie_set_for_one_caller_never_goes_out_with_another(self, monkeypatch):
        connector = self._server(monkeypatch)
        responses.add(responses.GET, f"{self.URL}/query/schema", json={}, headers={"Set-Cookie": "session=alice"})

        with connector.scoped_token("psr_alice"):
            connector.get("/query/schema")
        with connector.scoped_token("psr_bob"):
            connector.get("/query/schema")

        assert [call.request.headers.get("Cookie") for call in responses.calls] == [None, None]

    @pytest.mark.parametrize("token", [None, "", " ", "psr_a b", "psr_a\r\nX-Evil: 1", 42])
    @responses.activate
    def test_a_missing_or_malformed_token_is_refused_without_quoting_it(self, monkeypatch, token):
        connector = self._server(monkeypatch)

        with pytest.raises(LakehouseAuthError, match="empty or malformed") as error, connector.scoped_token(token):
            pass

        assert "psr_a" not in str(error.value)

    def test_scoped_token_needs_require_scoped_token(self):
        """In the default mode the process's own token goes on every request;
        a scope there would mix two people in one process."""
        from psr.lakehouse.connector import connector

        with pytest.raises(LakehouseError, match="require_scoped_token"), connector.scoped_token("psr_alice"):
            pass

    @pytest.mark.parametrize("require_scoped_token", [True, None])
    @responses.activate
    def test_a_pat_with_scoped_mode_is_refused_rather_than_dropped(self, monkeypatch, require_scoped_token):
        connector = self._server(monkeypatch)

        with pytest.raises(LakehouseError, match="pat cannot be used"):
            connector.initialize(self.URL, pat="psr_explicit", require_scoped_token=require_scoped_token)
        assert connector._require_scoped_token is True
        assert len(responses.calls) == 0

    @responses.activate
    def test_inside_a_block_its_token_wins_even_once_the_mode_is_off(self, monkeypatch):
        connector = self._server(monkeypatch)
        alice = {**IDENTITY, "full_name": "Alice"}
        responses.add(responses.GET, f"{self.URL}/query/schema", json={})
        _mock_startup(self.URL)  # the process's identity, for initialize()'s probe
        _mock_whoami(self.URL, json=alice)  # then alice's, for whoami() in the block

        with connector.scoped_token("psr_alice"):
            # Its probe checks the new PAT, not the block's token.
            connector.initialize(self.URL, pat="psr_process", require_scoped_token=False)
            connector.get("/query/schema")
            assert connector.whoami() == alice
            responses.replace(responses.GET, f"{self.URL}/query/schema", status=401)
            with pytest.raises(LakehouseAuthError, match="scoped access token was rejected"):
                connector.get("/query/schema")
        responses.replace(responses.GET, f"{self.URL}/query/schema", json={})
        connector.get("/query/schema")

        assert connector.whoami() == IDENTITY
        # Health check and probe, then the block's three, then the process's.
        assert self._sent() == ["Bearer psr_process"] * 2 + ["Bearer psr_alice"] * 3 + ["Bearer psr_process"]

    @responses.activate
    def test_only_an_explicit_false_restores_the_default_mode(self, monkeypatch):
        connector = self._server(monkeypatch)

        _mock_health_check(self.URL)
        connector.initialize(self.URL)
        assert connector._require_scoped_token is True
        assert connector._pat is None

        responses.calls.reset()
        _mock_whoami(self.URL)
        connector.initialize(self.URL, pat="psr_explicit", require_scoped_token=False)
        responses.add(responses.GET, f"{self.URL}/query/schema", json={})
        connector.get("/query/schema")

        # Health check, whoami probe, query.
        assert self._sent() == ["Bearer psr_explicit"] * 3

    def test_a_cognito_access_token_goes_only_in_the_bearer_header(self, monkeypatch, caplog):
        """A real socket, so urllib3's own logging runs. A Cognito access token
        is a JWT of 1-2 KB in base64url: accepted as is, sent as the Bearer
        header and nowhere else, and kept out of the logs and of the message
        and repr of the errors a 401, 403 or 500 become."""
        import base64
        import json
        import logging
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from psr.lakehouse.connector import connector

        def segment(raw):
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

        claims = {"sub": "0f6c", "cognito:groups": ["analysts"] * 40, "scope": "aws.cognito.signin.user.admin"}
        jwt = ".".join(
            [segment(b'{"kid":"abc","alg":"RS256"}'), segment(json.dumps(claims).encode()), segment(bytes(range(256)))]
        )
        assert 1024 < len(jwt) < 2048

        received = []
        statuses = iter([200, 401, 403, 500])

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, dict(self.headers), body))
                status = next(statuses)
                payload = json.dumps({"detail": "No active plan."} if status == 403 else {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setattr(connector, "_base_url", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setattr(connector, "_require_scoped_token", True)
        connector._session = connector._create_session()
        caplog.set_level(logging.DEBUG)

        errors = []
        try:
            with connector.scoped_token(jwt):
                connector.post("/query/", {"query_data": []})
                for _ in range(3):
                    with pytest.raises(LakehouseError) as error:
                        connector.post("/query/", {"query_data": []})
                    errors.append(error.value)
        finally:
            server.shutdown()
            server.server_close()

        for path, headers, body in received:
            assert headers["Authorization"] == f"Bearer {jwt}"
            others = {name: value for name, value in headers.items() if name != "Authorization"}
            assert jwt not in path + json.dumps(others) + body.decode()
        # A 401 is still a LakehouseAuthError, which is still a LakehouseError.
        assert [type(e) for e in errors] == [LakehouseAuthError, LakehouseAuthError, LakehouseError]
        assert "expired" in str(errors[0])
        for e in errors:
            assert jwt not in str(e) + repr(e)
        assert any("urllib3" in record.name for record in caplog.records)
        assert jwt not in caplog.text

    @responses.activate
    def test_a_failed_initialize_keeps_scoped_mode_through_the_automatic_retry(self, monkeypatch):
        """The API is down when the server starts. The first request retries
        initialize() on its own; it must stay in scoped mode rather than pick up
        a LAKEHOUSE_PAT and send every caller's query as its owner."""
        from psr.lakehouse.connector import connector

        monkeypatch.setenv("LAKEHOUSE_PAT", "psr_from_env")
        responses.add(responses.GET, f"{self.URL}/health-check/", status=500)
        with pytest.raises(LakehouseError, match="Health check failed"):
            connector.initialize(self.URL, require_scoped_token=True)
        monkeypatch.setattr(connector, "_is_initialized", False)

        responses.replace(responses.GET, f"{self.URL}/health-check/", json=True)
        _mock_whoami(self.URL)
        responses.add(responses.POST, f"{self.URL}/query/", json={})
        with connector.scoped_token("psr_alice"):
            connector.post("/query/", {})

        assert responses.calls[-1].request.headers["Authorization"] == "Bearer psr_alice"
        assert connector._require_scoped_token is True
