"""The Factory MCP server at `/mcp` (protocol.md, Factory MCP tools; m2-plan.md,
D7 and D8): the `mcp` SDK's Streamable HTTP, stateless, answering in JSON.

Each call needs the factory's `mcp` token as a bearer token, which `aif apply`
puts in the bundles. A tool runs its work in a worker thread, since the
clients are synchronous, and returns its result as structured content and as
JSON text. A refusal is a tool error, `{error, message}`.
"""

import asyncio
import hmac
import inspect
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from ai_factory.brain.service import Brain
from ai_factory.brain.work import ToolError, dumps
from ai_factory.render.bundle import MCP_TOKEN_ENV

PATH = "/mcp"

Handler = Callable[..., Awaitable[CallToolResult]]

Session = Annotated[str, Field(description="Your own session id.")]
ItemKey = Annotated[str | int, Field(description="The item's key, such as #42.")]


class Option(BaseModel):
    key: str = Field(description="A short key, such as `split`.")
    label: str = Field(description="What choosing it means, in a few words.")
    effect: str = Field(
        description="`resume` (back to the previous state), a target state, "
        "`drop` (close it) or `hold` (keep it blocked)."
    )


class Child(BaseModel):
    title: str
    prd: str
    depends_on: list[str | int] = Field(default=[], description="Items it waits on.")


def server(brain: Brain) -> FastMCP:
    """The Factory MCP server, its tools calling the Brain's work."""
    host = brain.spec.brain.listen.rsplit(":", 1)[0]
    logging.getLogger("mcp").setLevel(logging.WARNING)
    mcp = FastMCP(
        f"{brain.factory} factory",
        stateless_http=True,
        json_response=True,
        streamable_http_path=PATH,
        transport_security=TransportSecuritySettings(
            allowed_hosts=sorted({f"{name}:*" for name in (host, "localhost", "127.0.0.1")}),
        ),
    )

    def tool(fn: Handler) -> Handler:
        """A tool, described by its docstring without the indent."""
        mcp.tool(description=inspect.cleandoc(fn.__doc__ or ""))(fn)
        return fn

    async def call(name: str, session_id: str, **args: Any) -> CallToolResult:
        try:
            out = await asyncio.to_thread(brain.work.call, name, session_id, **args)
        except ToolError as error:
            return _result(error.json(), error=True)
        return _result(out)

    @tool
    async def factory_survey(
        session_id: Session,
        mode: Annotated[
            str, Field(description="Your automation's: tick, clarify, release, janitor.")
        ],
    ) -> CallToolResult:
        """Survey the factory for your automation's mode: applies what is due,
        then returns `go`, `reason`, `notices` and `actions`."""
        return await call("factory_survey", session_id, mode=mode)

    @tool
    async def factory_dispatch(session_id: Session, action_id: str) -> CallToolResult:
        """Start one action of your survey: claims the item and starts its
        worker. Returns `claim_id`, `session_id` and `title`."""
        return await call("factory_dispatch", session_id, action_id=action_id)

    @tool
    async def factory_claim(
        session_id: Session,
        item: ItemKey,
        lane: Annotated[str, Field(description="`clarify` or `release`.")],
    ) -> CallToolResult:
        """Claim an item for your own run. Returns `claim_id` and `state`."""
        return await call("factory_claim", session_id, item=item, lane=lane)

    @tool
    async def factory_unclaim(session_id: Session, claim_id: str, reason: str) -> CallToolResult:
        """Let go of your claim when you can't go on: the item returns to its
        state before the claim. Returns `state`."""
        return await call("factory_unclaim", session_id, claim_id=claim_id, reason=reason)

    @tool
    async def factory_get(session_id: Session, item: ItemKey) -> CallToolResult:
        """Read an item: its state, PRD, PR, head and CI, verdicts per check,
        open escalation, live claim, attempts and recent history."""
        return await call("factory_get", session_id, item=item)

    @tool
    async def factory_transition(
        session_id: Session,
        item: ItemKey,
        to: Annotated[str, Field(description="The state to move it to, such as in-review.")],
        note: Annotated[str, Field(description="One line on what you did.")],
        pr: Annotated[int | str | None, Field(description="The PR's number.")] = None,
    ) -> CallToolResult:
        """Move your item along one of your role's edges, ending your claim.
        `building → in-review` needs the open PR, closing the item, CI green."""
        return await call("factory_transition", session_id, item=item, to=to, note=note, pr=pr)

    @tool
    async def factory_verdict(
        session_id: Session,
        item: ItemKey,
        check: Annotated[str, Field(description="The check's key, from your first message.")],
        sha: Annotated[str, Field(description="The head SHA you judged.")],
        verdict: Annotated[str, Field(description="`pass`, `changes` or `fail`.")],
        summary: str,
        findings: list[str] | None = None,
    ) -> CallToolResult:
        """Record your check's verdict on one PR head, ending your claim; the
        item moves on when its stage is complete. Returns `state`."""
        return await call(
            "factory_verdict",
            session_id,
            item=item,
            check=check,
            sha=sha,
            verdict=verdict,
            summary=summary,
            findings=findings or [],
        )

    @tool
    async def factory_escalate(
        session_id: Session,
        item: ItemKey,
        question: str,
        options: Annotated[list[Option], Field(description="Two or three options.")],
        default: Annotated[
            str, Field(description="The option's key that applies at the deadline.")
        ],
        deadline: Annotated[
            str | None, Field(description="A duration such as 4h, or a time; at most 23h.")
        ] = None,
    ) -> CallToolResult:
        """Block the item on a question for the owner. Returns `escalation_id`
        and `deadline`; then ask the owner."""
        return await call(
            "factory_escalate",
            session_id,
            item=item,
            question=question,
            options=[o.model_dump() for o in options],
            default=default,
            deadline=deadline,
        )

    @tool
    async def factory_answer(
        session_id: Session,
        escalation_id: str,
        option: Annotated[str, Field(description="The chosen option's key.")],
        note: str | None = None,
    ) -> CallToolResult:
        """Apply the owner's answer to your escalation. Returns `state`."""
        return await call(
            "factory_answer", session_id, escalation_id=escalation_id, option=option, note=note
        )

    @tool
    async def factory_propose(
        session_id: Session,
        title: str,
        prd: str,
        source: Annotated[
            str, Field(description="human, conversation, scout, roadmap, goal or factory.")
        ],
        dedup_key: Annotated[str, Field(description="The same key for the same finding.")],
        evidence: list[str] | None = None,
        parent: ItemKey | None = None,
        confirmed: bool = False,
        depends_on: list[str | int] | None = None,
    ) -> CallToolResult:
        """File a new item, in the state intake routing gives. Returns `item`
        and `created`, or `duplicate_of`."""
        return await call(
            "factory_propose",
            session_id,
            title=title,
            prd=prd,
            source=source,
            dedup_key=dedup_key,
            evidence=evidence or [],
            parent=parent,
            confirmed=confirmed,
            depends_on=depends_on or [],
        )

    @tool
    async def factory_ready(
        session_id: Session,
        item: ItemKey,
        prd: str,
        children: list[Child] | None = None,
    ) -> CallToolResult:
        """Replace the item's body with its PRD and make it `ready`; with
        children, they are made `ready` and the item becomes an epic."""
        kids = [c.model_dump() for c in children or []]
        return await call("factory_ready", session_id, item=item, prd=prd, children=kids)

    return mcp


def _result(out: dict[str, Any], *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=dumps(out))],
        structuredContent=json.loads(dumps(out)),
        isError=error,
    )


class Bearer:
    """Lets a request through with the factory's `mcp` token; 401 otherwise."""

    def __init__(self, app: ASGIApp, token: Callable[[], str | None]) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            want = self.token()
            given = ""
            for name, value in scope.get("headers", []):
                if name == b"authorization":
                    given = value.decode("latin-1")
            scheme, _, token = given.partition(" ")
            if not want or scheme.lower() != "bearer" or not hmac.compare_digest(token, want):
                response = JSONResponse(
                    {"detail": "the Factory MCP needs the factory's mcp token"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class Endpoint:
    """`/mcp`'s app. A session manager runs once, so each start of the
    Brain's server makes the MCP server afresh."""

    def __init__(self, brain: Brain) -> None:
        self.brain = brain
        self.manager: StreamableHTTPSessionManager | None = None

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        mcp = server(self.brain)
        mcp.streamable_http_app()
        manager = mcp.session_manager
        async with manager.run():
            self.manager = manager
            try:
                yield
            finally:
                self.manager = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.manager is None:
            response = JSONResponse({"detail": "the Factory MCP isn't running"}, status_code=503)
            await response(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)

    def route(self) -> Route:
        """`/mcp`, behind the bearer token."""
        brain = self.brain
        return Route(PATH, endpoint=Bearer(self, lambda: brain.config.env.get(MCP_TOKEN_ENV)))
