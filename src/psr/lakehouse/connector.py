import contextvars
import os
import re
import sys
import textwrap
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.cookiejar import DefaultCookiePolicy
from importlib import metadata

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from psr.lakehouse.exceptions import LakehouseAuthError, LakehouseError

# Set by scoped_token(). A context variable, not an attribute on the connector:
# each thread and asyncio task sees only its own.
_scoped_token: contextvars.ContextVar[str | None] = contextvars.ContextVar("lakehouse_scoped_token", default=None)


class Connector:
    _instance = None

    _is_initialized: bool = False
    _base_url: str
    _session: requests.Session
    _identity: dict | None = None
    _pat: str | None = None
    _require_scoped_token: bool = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @staticmethod
    def _create_session() -> requests.Session:
        """Create a session with keep-alive and retries on transient server errors."""
        session = requests.Session()
        adapter = HTTPAdapter(
            max_retries=Retry(
                total=3,
                backoff_factor=1,
                # 503 is retried because the usual cause is transient. A 503 that
                # persists past the backoff is a server-side misconfiguration and
                # is reported as such rather than as a bad token. 401 and 403 are
                # deliberately absent: a bad token must fail fast. So is 504: it
                # is the server cancelling the query at its statement timeout, so
                # a retry only runs the same query again to fail the same way.
                status_forcelist=[502, 503],
                allowed_methods=["GET", "POST"],
                # A read timeout means the query outlived the caller's timeout:
                # retrying runs it again on the server and multiplies that timeout.
                read=0,
                # Without this, urllib3 also retries any 429 that carries a
                # Retry-After, and sleeps for it: a spent weekly row quota
                # answers with days, so the call hangs instead of raising.
                respect_retry_after_header=False,
                # Once the retries run out, hand back the last response rather
                # than raise "too many 503 error responses": raise_for_status()
                # then reports its status and the server's detail.
                raise_on_status=False,
            )
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        # The API needs no cookie, and with scoped_token() one session serves
        # several people: a cookie set for one would go out with the next.
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        return session

    def initialize(
        self,
        base_url: str | None = None,
        pat: str | None = None,
        require_scoped_token: bool | None = None,
    ):
        """
        Initialize the connector with the API URL and a personal access token.

        Args:
            base_url: API base URL. Defaults to LAKEHOUSE_API_URL environment variable.
            pat: PSR personal access token (`psr_...`). Generate one at
                https://cockpit.psr-inc.com. Prefer leaving this unset and using
                the LAKEHOUSE_PAT environment variable: a token written literally
                into this call is printed in full by any traceback that passes
                through the line, since Python renders the source of every frame.
                Passing a token read from somewhere else - `os.environ`, a secret
                manager - is fine, because the traceback shows the expression
                rather than its value.
            require_scoped_token: For a server acting for several people, each
                with a token of their own. The process then has no token:
                LAKEHOUSE_PAT is not read, and a request made outside
                scoped_token() raises LakehouseAuthError before it is sent. It
                stays on, through the automatic initialize() of a request too,
                until a call passes False.

        Raises:
            LakehouseAuthError: If no token is configured without
                require_scoped_token, if it is rejected, or if its owner holds
                no active Lakehouse plan.
            LakehouseError: If the API URL is missing, the API is unreachable,
                or `pat` is passed with require_scoped_token on.
        """
        # First, so that a failed initialize() does not leave requests going out
        # on a token from an earlier one, nor whoami() naming its owner: the next
        # request initializes again.
        self._is_initialized = False
        self._identity = None
        if require_scoped_token is not None:
            self._require_scoped_token = require_scoped_token
        if self._require_scoped_token and pat:
            raise LakehouseError("pat cannot be used with require_scoped_token: each request brings its own token.")

        # The last URL is kept for the automatic initialize() of a request,
        # which passes none.
        self._base_url = base_url or os.getenv("LAKEHOUSE_API_URL") or getattr(self, "_base_url", None)
        if not self._base_url:
            raise LakehouseError(
                "API base URL not provided. Set LAKEHOUSE_API_URL environment variable or pass base_url parameter."
            )
        self._base_url = self._base_url.rstrip("/")

        if self._require_scoped_token:
            self._pat = None
        else:
            # Stripped: a token read from a file ends in a newline, which requests
            # rejects with an error that prints the whole header, token included.
            self._pat = (pat or os.getenv("LAKEHOUSE_PAT") or "").strip()
            if not self._pat:
                raise LakehouseAuthError(
                    "No personal access token configured, and the PSR Lakehouse requires one. "
                    "Generate a token at https://cockpit.psr-inc.com and set it in the "
                    "LAKEHOUSE_PAT environment variable."
                )
            # Checked here, not left to requests: its error for a bad header quotes the token whole.
            if not re.fullmatch(r"[!-~]+", self._pat):
                raise LakehouseAuthError(
                    "The personal access token is malformed: it holds whitespace, control or non-ASCII "
                    "characters. Copy it again from https://cockpit.psr-inc.com."
                )

        self._session = self._create_session()
        if self._pat:
            # Set on the session rather than per call, so no request can be
            # added later that forgets to carry it.
            self._session.headers["Authorization"] = f"Bearer {self._pat}"

        # Reachability first, with no token involved, so "the API is down" and
        # "your token is bad" cannot be reported as each other.
        try:
            installed = metadata.version("psr-lakehouse")
        except metadata.PackageNotFoundError:
            # Running from a source tree that was never installed.
            installed = "unknown"

        try:
            # The version rides on this one request rather than on every one.
            # It is the only way the API can tell a user who has not set a token
            # from one whose client is too old to send one - the advice differs
            # entirely - and that is a fact about the session, not about each
            # query, so stating it once is enough.
            # With the trailing slash: that is the route, and without it the
            # server answers a 307 to the same path. Behind a load balancer the
            # redirect can name http rather than https, and a client inside a
            # VPC whose egress allows only 443 then hangs on port 80 until every
            # retry has timed out.
            response = self._session.get(
                f"{self._base_url}/health-check/",
                headers={"X-PSR-Lakehouse-Version": installed},
                timeout=10,
            )
            # An error answer is JSON too, and truthy.
            response.raise_for_status()
            if not response.json():
                raise LakehouseError("Health check failed: API returned a non-truthy response.")
        except requests.exceptions.RequestException as e:
            raise LakehouseError(f"Health check failed: Unable to connect to API at {self._base_url}. {e}") from e

        if self._require_scoped_token:
            # No token of its own to check: each request brings one.
            self._is_initialized = True
            return

        # Then the token, once, here. Without this the first failure of a bad
        # token is whichever fetch_dataframe happens to run first, which in a
        # notebook is often minutes of work later.
        # In an empty context, so that it checks the process's own token even
        # when called inside a scoped_token() block.
        self._identity = contextvars.Context().run(self.get, "/query/whoami", _skip_init_check=True)
        # Greeting the person by name is the shortest way to answer the two
        # questions a token raises - is it working, and whose is it. Reading
        # the wrong name here is how someone catches a stale LAKEHOUSE_PAT
        # before a day's analysis is attributed to a colleague.
        name = self._identity.get("full_name") or self._identity.get("email") or "back"
        print(f"Welcome, {name}!", file=sys.stderr)

        self._is_initialized = True

    @contextmanager
    def scoped_token(self, token: str) -> Iterator[None]:
        """Send `token` on every request in this block.

        For a server acting for several people, initialized with
        require_scoped_token=True::

            with connector.scoped_token(token):
                client.fetch_dataframe(...)

        The token is held in a context variable, so concurrent threads and
        asyncio tasks each see only their own, and blocks nest. asyncio tasks,
        `asyncio.to_thread`, anyio's `to_thread` and
        `contextvars.copy_context().run` carry it along. A `threading.Thread`
        or a `ThreadPoolExecutor` does not, so work handed to one raises;
        except on builds where threads inherit their creator's context
        (free-threaded 3.14, or `-X thread_inherit_context=1`). There a pool
        worker keeps the scope it was created in, and sends that person's
        token for whoever uses it later: never hand scoped work to a
        long-lived pool. Consume results inside the block, too: a generator
        paused in it keeps the token for whoever resumes it.

        Raises:
            LakehouseError: If require_scoped_token is off.
            LakehouseAuthError: If `token` is empty or holds whitespace or
                control characters, which requests would quote in its error.
        """
        if not self._require_scoped_token:
            raise LakehouseError("scoped_token() needs initialize(require_scoped_token=True).")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise LakehouseAuthError("The scoped access token is empty or malformed.")
        reset = _scoped_token.set(token)
        try:
            yield
        finally:
            _scoped_token.reset(reset)

    def _scoped(self) -> bool:
        """Whether requests go out on a scoped token rather than the process's."""
        return self._require_scoped_token or _scoped_token.get() is not None

    def _auth_headers(self) -> dict | None:
        """The block's Authorization inside scoped_token(), whatever the mode
        is by then; None outside one, so that the session's own goes."""
        token = _scoped_token.get()
        if token is not None:
            return {"Authorization": f"Bearer {token}"}
        if self._require_scoped_token:
            raise LakehouseAuthError(
                "This request was made outside scoped_token() while require_scoped_token is on, so it was not sent."
            )
        return None

    def whoami(self) -> dict:
        """Return who the token in effect belongs to, and the plan it carries.

        Resolved once at initialize() and held, so this is free to call. It is
        the answer to "am I about to run this as the right person". With
        require_scoped_token it asks the API on each call, for the scoped token.

        Raises:
            LakehouseAuthError: If no token is configured, or, with
                require_scoped_token, if called outside scoped_token().
        """
        if not self._is_initialized:
            self.initialize()
        if self._scoped():
            return self.get("/query/whoami")
        return self._identity or {}

    def usage(self) -> None:
        """Print the account, its plan and how much of the plan's limits are used.

        Unlike whoami(), this asks the API again: rows used move with every
        query, so the figure held since initialize() would be stale by the time
        anyone wants to know how much quota is left.

        Raises:
            LakehouseAuthError: If no token is configured, or, with
                require_scoped_token, if called outside scoped_token().
        """
        if not self._is_initialized:
            self.initialize()
        identity = self.get("/query/whoami")
        # Held for whoami(), unless it belongs to whoever this request is for.
        if not self._scoped():
            self._identity = identity
        print(_format_usage(identity, self._base_url))

    def post(self, endpoint: str, json_body: dict, params: dict | None = None, timeout: int = 600) -> dict:
        """
        Make a POST request to the API.

        Args:
            endpoint: API endpoint path (e.g., "/query/")
            json_body: JSON request body
            params: Optional query parameters
            timeout: Request timeout in seconds (default: 600)

        Returns:
            JSON response as dictionary

        Raises:
            LakehouseAuthError: If the token is missing, rejected or unentitled
            LakehouseError: If the request fails
        """
        if not self._is_initialized:
            self.initialize()

        url = f"{self._base_url}{endpoint}"

        try:
            response = self._request("POST", url, json=json_body, params=params, timeout=timeout)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.HTTPError as e:
            # `from None`: the chained HTTPError repeats the status, reason and
            # URL that _format_http_error already puts in the message, so all it
            # adds to a notebook traceback is two frames of requests internals
            # between the user and the sentence telling them what to do.
            raise self._http_error(e, url) from None
        except requests.exceptions.RequestException as e:
            raise LakehouseError(f"Request to {url} failed: {e}") from e

    def get(self, endpoint: str, params: dict | None = None, _skip_init_check: bool = False) -> dict:
        """
        Make a GET request to the API.

        Args:
            endpoint: API endpoint path (e.g., "/query/whoami")
            params: Optional query parameters
            _skip_init_check: Internal. Set by initialize()'s own probe, which
                runs before _is_initialized is true and must not recurse into it.

        Returns:
            JSON response as dictionary

        Raises:
            LakehouseAuthError: If the token is missing, rejected or unentitled
            LakehouseError: If the request fails
        """
        if not self._is_initialized and not _skip_init_check:
            self.initialize()

        url = f"{self._base_url}{endpoint}"

        try:
            # Longer than the server's 60 s statement timeout, so its 504
            # arrives before the read timeout.
            response = self._request("GET", url, params=params, timeout=90)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.HTTPError as e:
            # `from None`: the chained HTTPError repeats the status, reason and
            # URL that _format_http_error already puts in the message, so all it
            # adds to a notebook traceback is two frames of requests internals
            # between the user and the sentence telling them what to do.
            raise self._http_error(e, url) from None
        except requests.exceptions.RequestException as e:
            raise LakehouseError(f"Request to {url} failed: {e}") from e

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Send a request, waiting out the API's concurrent-query limit.

        That 429 asks to come back in seconds, and failing instead would throw
        away every page a fetch already holds. A spent weekly row quota is a 429
        too, but asks for days: it is returned at once, to be raised.
        """
        for attempt in range(4):
            response = self._session.request(method, url, headers=self._auth_headers(), **kwargs)
            retry_after = response.headers.get("Retry-After", "")
            if attempt == 3 or response.status_code != 429 or not retry_after.isdigit() or int(retry_after) > 30:
                return response
            time.sleep(int(retry_after))

    def _http_error(self, error: requests.exceptions.HTTPError, url: str) -> LakehouseError:
        """Pick the exception class for an HTTP failure.

        401 and 403 become LakehouseAuthError, because what the caller has to
        do about them - get a token, or get a plan - has nothing to do with the
        query they wrote. The server's `detail` is appended as-is: it is a short
        stable sentence by contract, never the upstream identity provider's
        prose, so it is safe to put in a traceback.
        """
        status_code = error.response.status_code

        # Auth failures say one thing and say it once. The status, the URL and
        # the server's own wording all describe the same problem, so repeating
        # them buries the sentence that says what to do about it.
        if status_code == 401 and self._scoped():
            # Not "check LAKEHOUSE_PAT": the token came from whoever this
            # process acts for, not from its environment.
            return LakehouseAuthError("The scoped access token was rejected: it is invalid or has expired.")
        if status_code == 401:
            return LakehouseAuthError(
                "The personal access token was rejected. Check LAKEHOUSE_PAT, or generate "
                "a new token at https://cockpit.psr-inc.com."
            )
        if status_code == 403:
            # Here the server's wording is the whole point: it distinguishes
            # having no account from having no active plan, which send the
            # reader to different places.
            return LakehouseAuthError(f"{self._detail(error)} Check your account at https://cockpit.psr-inc.com.")
        return LakehouseError(self._format_http_error(error, url))

    @staticmethod
    def _detail(error: requests.exceptions.HTTPError) -> str:
        """The server's own sentence, without the status and URL around it."""
        try:
            body = error.response.json()
        except ValueError:
            return f"HTTP {error.response.status_code} {error.response.reason}."
        detail = body.get("detail", body) if isinstance(body, dict) else body
        return str(detail)

    @staticmethod
    def _format_http_error(error: requests.exceptions.HTTPError, url: str) -> str:
        """Format an HTTP error into a concise, readable message."""
        status_code = error.response.status_code
        reason = error.response.reason

        # Try to extract a JSON error detail from the response
        try:
            detail = error.response.json()
            if isinstance(detail, dict) and "detail" in detail:
                detail = detail["detail"]
            return f"HTTP {status_code} {reason} for {url}: {detail}"
        except Exception:
            pass

        return f"HTTP {status_code} {reason} for {url}"


def _format_usage(identity: dict, base_url: str) -> str:
    """Render GET /query/whoami as the block usage() prints."""
    name = identity.get("full_name") or "Unknown"
    subscription = identity.get("subscription")
    if subscription:
        plan = subscription.get("name") or "Unnamed plan"
        if subscription.get("description"):
            plan = f"{plan} ({subscription['description']})"
    else:
        plan = "none"

    lines = [
        "PSR Lakehouse",
        f"  Account   {name} <{identity.get('email')}>",
        f"  Plan      {plan}",
        f"  API       {base_url}",
    ]

    tables = identity.get("tables")
    if tables is not None:
        sources = _group_by_source(tables)
        lines.append(f"  Tables    {len(tables)} available from {len(sources)} sources")
        summary = ", ".join(f"{source} {count}" for source, count in sources.items())
        lines.extend(textwrap.wrap(summary, width=78, initial_indent=" " * 12, subsequent_indent=" " * 12))
        lines.append("            client.list_tables() lists them all")

    limits = identity.get("limits") or {}
    if limits:
        lines.append("")
        lines.append("Limits")
        quota = limits.get("weekly_row_quota")
        used = limits.get("weekly_rows_used") or 0
        if quota is None:
            lines.append(f"  Weekly rows  {used:,} used (no quota)")
        else:
            share = min(used / quota, 1.0) if quota else 1.0
            lines.append(f"  Weekly rows  {_bar(share)} {used:,} / {quota:,} ({share:.0%})")
            lines.append(f"               {max(quota - used, 0):,} left this week")

    return "\n".join(lines)


def _group_by_source(tables: list[str]) -> dict[str, int]:
    """Count tables per data source, the acronym their names start with.

    A plan can reach over a hundred tables, too many to list here. The source
    is the leading capitals before the first word ("ONS" in ONSLoadCurve).
    Names that spell the source differently (CLCenSpot... beside CLCEN...)
    join the longest source they start with, ignoring case.
    """
    prefixes = set()
    for table in tables:
        match = re.match(r"[A-Z]+(?=[A-Z][a-z])", table) or re.match(r"[A-Z][a-z]+", table)
        prefixes.add(match.group(0) if match else table)

    counts: dict[str, int] = {}
    for table in tables:
        source = max((p for p in prefixes if table.lower().startswith(p.lower())), key=len, default=table)
        counts[source] = counts.get(source, 0) + 1
    return dict(sorted(counts.items()))


def _bar(share: float, width: int = 20) -> str:
    # Block characters where the terminal can show them; a Windows console
    # redirected to a cp1252 file cannot, and would raise on print.
    full, empty = "█", "░"
    try:
        (full + empty).encode(sys.stdout.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        full, empty = "#", "-"
    filled = round(share * width)
    return f"[{full * filled}{empty * (width - filled)}]"


connector = Connector()
