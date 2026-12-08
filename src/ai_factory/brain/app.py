"""The Brain's server: the page, the REST API, `/healthz` and the Factory MCP
at `/mcp` (brain.md, REST API), with the loops as tasks. On start it rolls
back the dispatches it stopped in the middle of.

The page and the API need no token in M2 (m2-plan.md, The Brain in M2): they
listen on `127.0.0.1`. Two guards keep a web page in your browser from using
them: the `Host` header must be the Brain's own, so a DNS rebinding site
gets 400; and a call that changes something must carry `X-AIF-Request: 1`,
which a page on another site can't send without a CORS preflight that the
Brain never allows. `/mcp` needs the factory's `mcp` token instead.
"""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ai_factory.brain import tools
from ai_factory.brain.automations import Missing, Refused
from ai_factory.brain.kick import RETRY_EVERY
from ai_factory.brain.loops import INBOX_EVERY, STATUS_EVERY, Loop, Loops
from ai_factory.brain.page import page
from ai_factory.brain.service import Brain
from ai_factory.clients.brain import REQUEST_HEADER
from ai_factory.clients.brain import Brain as BrainClient
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.provision.registration import registrations

log = logging.getLogger(__name__)

SAFE = frozenset({"GET", "HEAD", "OPTIONS"})
HEALTH_PARTS = ("store", "omnigent", "tracker")
"""What `/healthz` needs to reach; the factory host's being offline is a status."""


def create_app(brain: Brain, *, loops: bool = True) -> FastAPI:
    endpoint = tools.Endpoint(brain)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            rolled = await asyncio.to_thread(brain.dispatcher.reconcile)
        except Exception:
            log.exception("couldn't roll back the dispatches the Brain stopped in")
        else:
            if rolled:
                log.warning("rolled back %d dispatches the Brain stopped in", rolled)
        every = [
            Loop("status", STATUS_EVERY, brain.observe),
            Loop("kick", RETRY_EVERY, brain.kicker.due),
            Loop("inbox", INBOX_EVERY, brain.notices.poll),
        ]
        running = Loops(every if loops else [])
        async with endpoint.run():
            running.start()
            try:
                yield
            finally:
                await running.stop()

    app = FastAPI(
        title=f"{brain.factory}'s Brain",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    host = brain.spec.brain.listen.rsplit(":", 1)[0]
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=sorted({host, "localhost", "127.0.0.1"})
    )

    @app.middleware("http")
    async def requested(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if (
            request.method not in SAFE
            and request.url.path != tools.PATH
            and request.headers.get(REQUEST_HEADER) != "1"
        ):
            detail = f"a call that changes something needs the header {REQUEST_HEADER}: 1"
            return JSONResponse({"detail": detail}, status_code=403)
        return await call_next(request)

    @app.exception_handler(Refused)
    async def refused(_: Request, error: Refused) -> JSONResponse:
        return _error(409, error)

    @app.exception_handler(Missing)
    async def missing(_: Request, error: Missing) -> JSONResponse:
        return _error(404, error)

    @app.exception_handler(AifError)
    async def failed(_: Request, error: AifError) -> JSONResponse:
        return _error(500, error)

    @app.exception_handler(HttpError)
    async def upstream(_: Request, error: HttpError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=502)

    app.router.routes.append(endpoint.route())

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        seen = brain.latest()
        failures = {k: v for k, v in seen.failures.items() if k in HEALTH_PARTS}
        try:
            brain.store.status()
        except Exception as error:
            failures["store"] = f"the store: {error}"
        body: dict[str, Any] = {
            "status": "failing" if failures else "ok",
            "factory": brain.factory,
            "prefix": sys.prefix,
        }
        if failures:
            body["failures"] = failures
        return JSONResponse(body, status_code=503 if failures else 200)

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        return brain.status_json()

    @app.get("/api/status/history")
    def history(since: str | None = None) -> list[dict[str, Any]]:
        when = None
        if since is not None:
            try:
                when = datetime.fromisoformat(since)
            except ValueError:
                raise HTTPException(422, f"since isn't an ISO 8601 time: {since!r}") from None
        return [
            {"status": s.status, "reason": s.reason, "at": s.at.isoformat()}
            for s in brain.store.history(when)
        ]

    @app.get("/api/credentials")
    def credentials() -> list[dict[str, Any]]:
        return brain.credentials_json()

    @app.get("/api/automations")
    def automations() -> list[dict[str, Any]]:
        return [a.json() for a in brain.automations.list()]

    @app.put("/api/automations/{key}/state")
    def switch(key: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        state = body.get("state")
        if not isinstance(state, str):
            raise HTTPException(422, 'send {"state": "active"} or {"state": "paused"}')
        done = brain.automations.switch(key, state).json()
        brain.observe()
        return done

    @app.post("/api/automations/{key}/run", status_code=202)
    def run(key: str) -> dict[str, Any]:
        return dict(brain.automations.run(key))

    @app.post("/api/reload")
    def reload() -> dict[str, Any]:
        brain.reload()
        seen = brain.observe()
        return {"factory": brain.factory, "status": seen.status, "reason": seen.reason}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        spec = brain.spec
        return page(
            brain.status_json(), _others(brain), spec.factory.display_name, spec.factory.timezone
        )

    return app


def _others(brain: Brain) -> list[dict[str, Any]]:
    """The other factories registered on this machine, and their status."""
    paths = brain.config.paths
    out = []
    for found in registrations(paths.home, paths.platform):
        if isinstance(found, AifError) or found.factory == brain.factory:
            continue
        client = BrainClient(found.brain, transport=brain.transports.get("brain"))
        try:
            said = client.status()
            status = f"{said.get('status')}"
        except (HttpError, ValueError):
            status = "down"
        finally:
            client.close()
        out.append({"factory": found.factory, "brain": found.brain, "status": status})
    return out


def _error(status: int, error: AifError) -> JSONResponse:
    detail = error.message + (f"; {error.fix}" if error.fix else "")
    return JSONResponse({"detail": detail}, status_code=status)


def serve(brain: Brain) -> None:
    """Run the Brain on `brain.listen` until it is stopped."""
    import uvicorn

    host, port = brain.spec.brain.listen.rsplit(":", 1)
    uvicorn.run(create_app(brain), host=host, port=int(port), access_log=False, log_level="info")
