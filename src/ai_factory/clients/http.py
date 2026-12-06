"""One httpx setup for every REST client: timeouts, retries, and tokens kept out
of errors and logs.

Each client is created lazily, and asks for its token only when a request needs
one, so a command that makes no calls needs no login. Every token a client is
given is registered with `SECRETS`, and `redact` removes registered values and
anything shaped like a token from every message aif shows or logs.
"""

import email.utils
import logging
import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx

log = logging.getLogger("ai_factory.http")

REDACTED = "[redacted]"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
RETRIES = 4
"""Retries after the first attempt."""
MAX_WAIT = 60.0
"""The longest wait between two attempts, whatever Retry-After asks for."""

IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
RETRY_STATUSES = frozenset({429, 502, 503, 504})

_PATTERNS = (
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        "",
    ),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})"), ""),
    (re.compile(r"\b(?:dapi|dose)[A-Za-z0-9-]{16,}"), ""),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), ""),
    (re.compile(r"\b(Bearer|Basic) [A-Za-z0-9._~+/=-]{8,}", re.I), r"\1 "),
)


class Secrets:
    """The secrets this process holds, so that no message shows one."""

    MIN_LENGTH = 8

    def __init__(self) -> None:
        self._values: set[str] = set()

    def add(self, value: str) -> str:
        """Remember a secret, and return it."""
        if len(value) >= self.MIN_LENGTH:
            self._values.add(value)
        return value

    def redact(self, text: str) -> str:
        for value in sorted(self._values, key=len, reverse=True):
            text = text.replace(value, REDACTED)
        for pattern, keep in _PATTERNS:
            text = pattern.sub(keep + REDACTED, text)
        return text


SECRETS = Secrets()


def redact(text: str) -> str:
    """The text without any secret this process knows of, or anything shaped like one."""
    return SECRETS.redact(text)


REDACTED_LOGGERS = frozenset({"ai_factory", "httpx", "httpcore"})
"""The loggers, with their children, whose records are redacted as they are made.
(A logger's filters don't see its children's records, so a record factory does
this.)"""


def _redacting(make: Callable[..., logging.LogRecord]) -> Callable[..., logging.LogRecord]:
    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make(*args, **kwargs)
        if record.name.partition(".")[0] in REDACTED_LOGGERS:
            try:
                message = record.getMessage()
            except (TypeError, ValueError):
                return record
            clean = redact(message)
            if clean != message:
                record.msg, record.args = clean, None
        return record

    factory.redacting = True  # type: ignore[attr-defined]
    return factory


if not getattr(logging.getLogRecordFactory(), "redacting", False):
    logging.setLogRecordFactory(_redacting(logging.getLogRecordFactory()))


class HttpError(Exception):
    """A call that failed: its service, method and path, its status (None when
    it never got a response), and what the service said, redacted."""

    def __init__(
        self,
        service: str,
        method: str,
        path: str,
        status: int | None,
        detail: str,
        *,
        code: str | None = None,
    ) -> None:
        self.service = service
        self.method = method
        self.path = path
        self.status = status
        self.detail = redact(detail)
        self.code = code
        super().__init__(str(self))

    def __str__(self) -> str:
        if self.status is None:
            return f"{self.service}: {self.method} {self.path} failed: {self.detail}"
        said = f": {self.detail}" if self.detail else ""
        return f"{self.service}: {self.method} {self.path} returned {self.status}{said}"


TokenSource = Callable[[], str]
"""Returns a token when a request needs one."""
RetryIf = Callable[[httpx.Response], bool]
"""Whether a failed response is worth another try, beyond the usual statuses."""


def once(source: TokenSource) -> TokenSource:
    """A token source that asks `source` the first time only."""
    token: list[str] = []

    def get() -> str:
        if not token:
            token.append(SECRETS.add(source()))
        return token[0]

    return get


def no_cookies() -> CookieJar:
    """A cookie jar that keeps nothing: a session cookie would win over a token.
    (httpx keeps a jar it is given as it is, but copies an `httpx.Cookies` into a
    plain jar, which would lose the policy.)"""
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


class Client:
    """An httpx client for one service.

    `request` retries:
    - 429, 502, 503 and 504, and whatever `retry_if` accepts;
    - 500 for idempotent methods only;
    - a connection that couldn't be made, for any method, and other transport
      errors for idempotent methods only.
    It honours Retry-After, up to `MAX_WAIT`, and raises HttpError for any
    status of 400 or more that isn't in `allow`. A DELETE that gets 404 when
    tried again is done: the attempt before deleted it, though its answer
    didn't come back.
    """

    def __init__(
        self,
        service: str,
        base_url: str,
        *,
        token: TokenSource | None = None,
        headers: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout = TIMEOUT,
        retries: int = RETRIES,
        retry_if: RetryIf | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.service = service
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._headers = dict(headers or {})
        self._transport = transport
        self._timeout = timeout
        self._retries = retries
        self._retry_if = retry_if
        self._sleep = sleep
        self._client: httpx.Client | None = None

    @property
    def http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                base_url=self.base_url,
                headers=self._headers,
                transport=self._transport,
                timeout=self._timeout,
                cookies=no_cookies(),
                follow_redirects=False,
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, str] | None = None,
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
        headers: Mapping[str, str] | None = None,
        allow: Collection[int] = (),
        retry_if: RetryIf | None = None,
        auth: bool = True,
    ) -> httpx.Response:
        """Send a request, retrying as the class says. `path` is relative to the
        base URL, or a full URL (as in a Link header). `auth=False` sends no token."""
        method = method.upper()
        shown = _shown_path(path)
        sent = dict(headers or {})
        if auth and self._token is not None:
            sent["Authorization"] = f"Bearer {SECRETS.add(self._token())}"
        attempt = 0
        while True:
            try:
                response = self.http.request(
                    method,
                    path,
                    params=_params(params),
                    json=json,
                    data=data,
                    files=files,
                    headers=sent,
                )
            except httpx.TransportError as error:
                connect = isinstance(error, httpx.ConnectError | httpx.ConnectTimeout)
                if attempt < self._retries and (connect or method in IDEMPOTENT):
                    attempt += 1
                    self._wait(method, shown, _backoff(attempt), str(error) or type(error).__name__)
                    continue
                raise HttpError(
                    self.service, method, shown, None, _transport_detail(error)
                ) from None
            log.debug("%s: %s %s returned %d", self.service, method, shown, response.status_code)
            if response.status_code < 400 or response.status_code in allow:
                return response
            if response.status_code == 404 and method == "DELETE" and attempt > 0:
                return response
            if attempt < self._retries and self._retryable(method, response, retry_if):
                attempt += 1
                delay = _retry_after(response) or _backoff(attempt)
                self._wait(method, shown, delay, f"{response.status_code}")
                continue
            detail, code = _detail(response)
            raise HttpError(self.service, method, shown, response.status_code, detail, code=code)

    def _retryable(self, method: str, response: httpx.Response, retry_if: RetryIf | None) -> bool:
        status = response.status_code
        if status in RETRY_STATUSES or (status == 500 and method in IDEMPOTENT):
            return True
        return any(check is not None and check(response) for check in (retry_if, self._retry_if))

    def _wait(self, method: str, path: str, delay: float, why: str) -> None:
        delay = min(delay, MAX_WAIT)
        log.info("%s: %s %s: %s; trying again in %.0fs", self.service, method, path, why, delay)
        self._sleep(delay)


def json_object(response: httpx.Response) -> dict[str, Any]:
    """The response's JSON object; an empty one for a response with no body."""
    if not response.content:
        return {}
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object from {response.request.url.path}")
    return data


def json_objects(items: Any) -> list[dict[str, Any]]:
    """A JSON list of objects, checked."""
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("expected a JSON list of objects")
    return items


def _params(params: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if params is None:
        return None
    return {key: value for key, value in params.items() if value is not None}


def _shown_path(path: str) -> str:
    """The path without its query, which may carry a code or a filter."""
    return httpx.URL(path).path or "/"


def _backoff(attempt: int) -> float:
    return float(min(2 ** (attempt - 1), 30))


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    if value.strip().isdigit():
        return max(float(value), 1.0)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max((when - datetime.now(UTC)).total_seconds(), 1.0)


def _transport_detail(error: httpx.TransportError) -> str:
    if isinstance(error, httpx.ConnectError | httpx.ConnectTimeout):
        return f"can't connect to {error.request.url.scheme}://{error.request.url.netloc.decode()}"
    if isinstance(error, httpx.TimeoutException):
        return "timed out"
    return str(error) or type(error).__name__


def _detail(response: httpx.Response) -> tuple[str, str | None]:
    """What the service said, and its error code if it gave one."""
    try:
        data = response.json()
    except ValueError:
        return response.text.strip()[:500], None
    if not isinstance(data, dict):
        return str(data)[:500], None
    error = data.get("error")
    if isinstance(error, dict):
        return str(error.get("message", "")), _str(error.get("code"))
    message = _first(data, ("message", "detail", "error_description", "error"))
    code = _str(data.get("error_code")) or _str(data.get("code"))
    errors = data.get("errors")
    if isinstance(errors, list) and errors:
        message = "; ".join(_strings([message, *(_error_text(e) for e in errors)]))
    return message, code


def _first(data: Mapping[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = data.get(key)
        if value:
            return value if isinstance(value, str) else str(value)
    return ""


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        return _first(error, ("message", "code", "field"))
    return str(error)


def _strings(values: Iterable[str]) -> list[str]:
    return [value for value in values if value]


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) else None
