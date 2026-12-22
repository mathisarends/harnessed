import asyncio
import json
import re
import socket
import sys
from base64 import urlsafe_b64encode
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager, suppress
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastmcp")
pytest.importorskip("jsonschema")
pytest.importorskip("fastmcp_tasks", reason="requires the MCP tasks dependency")

import uvicorn
from fastmcp import FastMCP as FastMCPServer
from fastmcp.client.auth import ClientCredentialsOAuthProvider
from mcp import MCPError
from mcp.client.auth import OAuthClientProvider, OAuthFlowError
from mcp.server import MCPServer
from mcp.server.mcpserver import Context as MCPContext
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata, OAuthToken
from mcp.types import Icon
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

import harnessed.plugins.mcp.transport as mcp_transport
from harnessed import Agent, Approvals, Compaction, Context, Decision, Plugin, Skill, SkillTools
from harnessed.errors import PluginConflict
from harnessed.events import ToolProgressEvent
from harnessed.models import ModelChunk, ToolCall, ToolStatus
from harnessed.plugins.mcp import MCP, MCPInputHandlers, MCPTimeouts, MCPTools
from harnessed.skills import SkillCatalog
from harnessed.testing import ExtractiveSummarizer, ScriptedModel, call
from harnessed.tools import ToolAnnotations as LocalToolAnnotations
from harnessed.tools import ToolRegistry
from tests._coordination import release_on_exit
from tests._skills import own_tools


@pytest.fixture(autouse=True)
async def no_leaked_connections():
    yield
    assert not [
        task for task in asyncio.all_tasks() if task.get_name().startswith("harnessed:mcp:")
    ]
    assert not [
        task
        for task in asyncio.all_tasks()
        if task.get_coro().__qualname__
        in {"Client._session_runner", "_stdio_transport_connect_task"}
    ]


@pytest.fixture
def serve_http():
    @asynccontextmanager
    async def serve(app, *, legacy=False):
        async def legacy_app(scope, receive, send):
            if (
                scope["type"] != "http"
                or scope["method"] != "POST"
                or dict(scope["headers"]).get(b"content-type", b"").partition(b";")[0]
                != b"application/json"
            ):
                await app(scope, receive, send)
                return
            body = await Request(scope, receive).body()
            message = json.loads(body)
            if message.get("method") == "server/discover":
                await JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32601, "message": "Method not found"},
                    }
                )(scope, receive, send)
                return
            pending = True

            async def replay():
                nonlocal pending
                if pending:
                    pending = False
                    return {"type": "http.request", "body": body}
                return await receive()

            await app(scope, replay, send)

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(
            uvicorn.Config(
                legacy_app if legacy else app, log_level="error", timeout_graceful_shutdown=0.5
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("HTTP test server stopped before startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        finally:
            server.should_exit = True
            try:
                async with asyncio.timeout(3):
                    await asyncio.shield(task)
            except TimeoutError:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            listener.close()

    return serve


@asynccontextmanager
async def running_module(module: str, *args: str) -> AsyncIterator[asyncio.subprocess.Process]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        module,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)


@asynccontextmanager
async def released_on_exit(
    release: asyncio.Event, *work: Coroutine[Any, Any, object]
) -> AsyncIterator[list[asyncio.Task[object]]]:
    tasks = [asyncio.create_task(item) for item in work]
    try:
        yield tasks
    finally:
        release.set()
        async with asyncio.timeout(5):
            await asyncio.gather(*tasks, return_exceptions=True)


def tool_outcome(result: object) -> object:
    if isinstance(result, BaseException):
        return type(result)
    return result.status


@pytest.mark.parametrize("stateless", [False, True])
async def test_native_fastmcp_http_with_bearer_auth(serve_http, stateless):
    server = FastMCPServer("native-http")
    calls = []
    authorization = []

    @server.tool(
        title="Echo documentation",
        tags={"docs"},
        icons=[Icon(src="data:image/png;base64,aA==", mime_type="image/png")],
        annotations={"readOnlyHint": True, "idempotentHint": True},
        meta={"category": "documentation"},
    )
    async def echo(query: str) -> str:
        calls.append(query)
        return query

    inner = server.http_app(path="/mcp", stateless_http=stateless)

    async def app(scope, receive, send):
        if scope["type"] == "http":
            authorization.append(dict(scope["headers"])[b"authorization"])
        await inner(scope, receive, send)

    async with serve_http(app) as url:
        model = ScriptedModel(
            [[ModelChunk(tool_call=ToolCall("native__echo", {"query": "FastMCP works"}))], "done"]
        )
        agent = Agent(
            model=model,
            plugins=[
                MCP.http(
                    "native",
                    url=url,
                    auth="native-token",
                    tools=MCPTools(readonly=("echo",)),
                )
            ],
        )
        async with agent.session() as session:
            registry = session.scope[ToolRegistry]
            plan = registry.plan(ToolCall("native__echo", {"query": "FastMCP works"}))
            presentation = plan.tool.presentation
            assert presentation.title == "Echo documentation"
            assert presentation.tags == frozenset({"docs"})
            assert presentation.icons[0].mime_type == "image/png"
            assert presentation.meta["category"] == "documentation"
            assert presentation.annotations == LocalToolAnnotations(
                read_only_hint=True, idempotent_hint=True
            )
            result = await session.run("echo")
    assert calls == ["FastMCP works"]
    assert result.tool_calls[0][1].text.splitlines()[0] == "FastMCP works"
    assert authorization and all(value == b"Bearer native-token" for value in authorization)


async def test_mcp_example_consumes_an_external_server(serve_http):
    server = FastMCPServer("example-fixture")
    calls = []

    @server.tool
    async def search(query: str) -> str:
        calls.append(query)
        return "External documentation search result"

    async with (
        serve_http(server.http_app(path="/mcp")) as url,
        running_module("examples.applications.09_mcp", "--url", url) as process,
        asyncio.timeout(30),
    ):
        stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode("utf-8", errors="replace")
    assert calls == ["MCP"]
    assert b"External documentation search result" in stdout


@pytest.mark.parametrize("stateless", [False, True])
@pytest.mark.parametrize("json_response", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
async def test_socket_http_sessions_results_progress_and_shutdown(
    serve_http, stateless, json_response, legacy
):
    server = MCPServer("http")
    calls = []
    requests = []

    @server.tool()
    async def echo(query: str, ctx: MCPContext) -> str:
        calls.append(query)
        await ctx.report_progress(1, 1, "echo complete")
        return query

    inner = server.streamable_http_app(stateless_http=stateless, json_response=json_response)

    async def app(scope, receive, send):
        if scope["type"] == "http":
            requests.append((scope["method"], dict(scope["headers"])))
        await inner(scope, receive, send)

    async with serve_http(app, legacy=legacy) as url:
        model = ScriptedModel(
            [[ModelChunk(tool_call=ToolCall("web__echo", {"query": "over a socket"}))], "done"]
        )
        result = await Agent(
            model=model,
            plugins=[
                MCP.http(
                    "web",
                    url=url,
                    headers={"Authorization": "Bearer test-token"},
                    tools=MCPTools(readonly=("echo",)),
                ),
            ],
        ).run("echo")
    assert calls == ["over a socket"]
    assert result.tool_calls[0][1].text.splitlines()[0] == "over a socket"
    progress = [event for event in result.events if isinstance(event, ToolProgressEvent)]
    assert [event.text for event in progress] == ([] if json_response else ["echo complete"])
    assert all(headers[b"authorization"] == b"Bearer test-token" for _, headers in requests)
    session_ids = {
        headers[b"mcp-session-id"] for _, headers in requests if b"mcp-session-id" in headers
    }
    assert bool(session_ids) is (legacy and not stateless)
    assert ("DELETE" in [method for method, _ in requests]) is (legacy and not stateless)


@pytest.mark.parametrize("status", [401, 403, 500, 503])
async def test_http_startup_rejection_releases_connection(serve_http, status):
    requests = []

    async def reject(request):
        requests.append(request.method)
        return Response(status_code=status)

    app = Starlette(routes=[Route("/mcp", reject, methods=["POST"])])
    async with serve_http(app) as url:
        model = ScriptedModel(["unused"])
        with pytest.raises(MCPError, match="Server returned an error response"):
            await Agent(
                model=model,
                plugins=[MCP.http("web", url=url, timeouts=MCPTimeouts(startup_seconds=1))],
            ).run("x")
        assert model.requests == []
    assert requests == ["POST", "POST"]


async def test_http_shutdown_does_not_wait_forever_for_delete(serve_http, monkeypatch):
    monkeypatch.setattr(mcp_transport, "_HTTP_CLOSE_TIMEOUT_SECONDS", 0.05)
    server = MCPServer("http")
    inner = server.streamable_http_app()
    deleting = asyncio.Event()
    release = asyncio.Event()

    async def app(scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "DELETE":
            deleting.set()
            await release.wait()
            await Response(status_code=204)(scope, receive, send)
        else:
            await inner(scope, receive, send)

    async with (
        serve_http(app, legacy=True) as url,
        Agent(model=ScriptedModel(["unused"])).session() as session,
    ):
        handle = await session.mount(MCP.http("web", url=url))
        async with released_on_exit(release, handle.aclose()) as (closing,):
            await asyncio.wait_for(deleting.wait(), 2)
            done, _ = await asyncio.wait([closing], timeout=0.3)
        assert closing.exception() is None
        assert done, "Closing the mount waited indefinitely for the server's DELETE response"


async def test_http_protocol_failure_disables_tools_without_retry(serve_http):
    server = MCPServer("http")
    calls = []

    @server.tool()
    def echo(query: str) -> str:
        calls.append(query)
        return query

    inner = server.streamable_http_app(json_response=True)
    fail = False
    failures = []

    async def app(scope, receive, send):
        if fail and scope["type"] == "http" and scope["method"] == "POST":
            failures.append(scope["method"])
            await Response(status_code=404)(scope, receive, send)
        else:
            await inner(scope, receive, send)

    async with serve_http(app) as url, Agent(model=ScriptedModel(["unused"])).session() as session:
        await session.mount(MCP.http("web", url=url, tools=MCPTools(readonly=("echo",))))
        registry = session.scope[ToolRegistry]
        fail = True
        result = await registry.execute(ToolCall("web__echo", {"query": "once"}))
        assert result.status is ToolStatus.ERROR
        assert own_tools(registry.definitions) == ()
        assert (await registry.execute(ToolCall("web__echo", {"query": "again"}))).is_error
    assert calls == [] and failures == ["POST"]


@pytest.mark.parametrize("failure", ["json", "result", "request_id"])
async def test_malformed_http_response_fails_without_waiting_for_call_timeout(serve_http, failure):
    server = MCPServer("http")

    @server.tool()
    def echo(query: str) -> str:
        return query

    inner = server.streamable_http_app(json_response=True)
    fail = False

    async def app(scope, receive, send):
        if fail and scope["type"] == "http" and scope["method"] == "POST":
            if failure == "json":
                content = "invalid JSON"
            else:
                body = b""
                while True:
                    message = await receive()
                    body += message.get("body", b"")
                    if not message.get("more_body"):
                        break
                request_id = json.loads(body)["id"]
                content = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id if failure == "result" else "unknown",
                        "result": {"content": "invalid"}
                        if failure == "result"
                        else {"content": []},
                    }
                )
            await Response(content, media_type="application/json")(scope, receive, send)
        else:
            await inner(scope, receive, send)

    async with serve_http(app) as url, Agent(model=ScriptedModel(["unused"])).session() as session:
        await session.mount(MCP.http("web", url=url, timeouts=MCPTimeouts(call_seconds=1)))
        fail = True
        registry = session.scope[ToolRegistry]
        async with asyncio.timeout(0.5):
            result = await registry.execute(ToolCall("web__echo", {"query": "x"}))
        assert result.status is ToolStatus.ERROR
        assert own_tools(registry.definitions) == ()


async def test_http_startup_timeout_cleans_up_pending_request(serve_http):
    received = asyncio.Event()
    release = asyncio.Event()

    async def hang(request):
        received.set()
        await release.wait()
        return Response(status_code=500)

    app = Starlette(routes=[Route("/mcp", hang, methods=["POST"])])
    async with serve_http(app) as url:
        model = ScriptedModel(["unused"])
        agent = Agent(
            model=model,
            plugins=[MCP.http("web", url=url, timeouts=MCPTimeouts(startup_seconds=0.5))],
        )
        opening = asyncio.create_task(agent.run("x"))
        with release_on_exit(release):
            await asyncio.wait_for(received.wait(), 2)
            done, _ = await asyncio.wait([opening], timeout=2)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(opening, timeout=5)
        assert done and model.requests == []


async def test_http_cross_origin_redirect_does_not_forward_credentials(serve_http):
    received = []

    async def destination(request):
        received.append(request.headers)
        return Response(status_code=500)

    target = Starlette(routes=[Route("/mcp", destination, methods=["POST"])])
    async with serve_http(target) as target_url:

        async def redirect(request):
            return RedirectResponse(target_url, status_code=307)

        source = Starlette(routes=[Route("/mcp", redirect, methods=["POST"])])
        async with serve_http(source) as url:
            with pytest.raises(MCPError, match=r"Redirect .* not followed"):
                await Agent(
                    model=ScriptedModel(["unused"]),
                    plugins=[
                        MCP.http(
                            "web",
                            url=url,
                            headers={"Authorization": "Bearer secret", "X-API-Key": "private"},
                        )
                    ],
                ).run("x")
    assert received == []


async def test_http_same_origin_redirect_preserves_post_and_credentials(serve_http):
    server = MCPServer("http")

    @server.tool()
    def echo(query: str) -> str:
        return query

    inner = server.streamable_http_app(json_response=True)
    forwarded = []

    async def app(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/redirect":
            await RedirectResponse("/mcp", status_code=307)(scope, receive, send)
        else:
            if scope["type"] == "http" and scope["method"] == "POST":
                forwarded.append(dict(scope["headers"])[b"authorization"])
            await inner(scope, receive, send)

    async with serve_http(app) as url:
        model = ScriptedModel(
            [[ModelChunk(tool_call=ToolCall("web__echo", {"query": "redirected"}))], "done"]
        )
        result = await Agent(
            model=model,
            plugins=[
                MCP.http(
                    "web",
                    url=url.removesuffix("/mcp") + "/redirect",
                    headers={"Authorization": "Bearer test"},
                    tools=MCPTools(readonly=("echo",)),
                )
            ],
        ).run("x")
    assert result.tool_calls[0][1].text.splitlines()[0] == "redirected"
    assert forwarded and all(value == b"Bearer test" for value in forwarded)


async def test_parallel_http_calls_keep_results_and_sessions_isolated(serve_http):
    server = MCPServer("http")
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []
    ids = set()

    @server.tool()
    async def echo(query: str) -> str:
        calls.append(query)
        if len(calls) == 3:
            started.set()
        await release.wait()
        return query

    inner = server.streamable_http_app(json_response=False)

    async def app(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if b"mcp-session-id" in headers:
                ids.add(headers[b"mcp-session-id"])
        await inner(scope, receive, send)

    async with serve_http(app, legacy=True) as url:
        recipe = MCP.http("web", url=url, tools=MCPTools(readonly=("echo",), parallel=True))
        agent = Agent(model=ScriptedModel(["unused"]), plugins=[recipe])
        async with agent.session() as first, agent.session() as second:
            tasks = [
                asyncio.create_task(
                    owner.scope[ToolRegistry].execute(ToolCall("web__echo", {"query": query}))
                )
                for owner, query in [(first, "one"), (first, "two"), (second, "three")]
            ]
            with release_on_exit(release):
                await asyncio.wait_for(started.wait(), 2)
            results = await asyncio.gather(*tasks)
    assert [value.text.splitlines()[0] for value in results] == ["one", "two", "three"]
    assert sorted(calls) == ["one", "three", "two"]
    assert len(ids) == 2


@pytest.mark.parametrize(
    ("action", "call_timeout_seconds", "first_outcome", "second_outcomes"),
    [
        ("timeout", 0.5, ToolStatus.TIMEOUT, {ToolStatus.ERROR, ToolStatus.TIMEOUT}),
        ("abort", 10, asyncio.CancelledError, {ToolStatus.ERROR}),
        ("unmount", 10, ToolStatus.ERROR, {ToolStatus.ERROR}),
    ],
)
async def test_http_timeout_abort_and_unmount_wake_shared_connection_waiters(
    serve_http, action, call_timeout_seconds, first_outcome, second_outcomes
):
    server = MCPServer("http")
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    @server.tool()
    async def slow(query: str) -> str:
        calls.append(query)
        if len(calls) == 2:
            started.set()
        await release.wait()
        return query

    async with (
        serve_http(server.streamable_http_app(json_response=False)) as url,
        Agent(model=ScriptedModel(["unused"])).session() as session,
    ):
        mount = await session.mount(
            MCP.http(
                "web",
                url=url,
                tools=MCPTools(parallel=True),
                timeouts=MCPTimeouts(call_seconds=call_timeout_seconds),
            )
        )
        registry = session.scope[ToolRegistry]
        async with released_on_exit(
            release,
            registry.execute(ToolCall("web__slow", {"query": "one"})),
            registry.execute(ToolCall("web__slow", {"query": "two"})),
        ) as (first, second):
            await asyncio.wait_for(started.wait(), 2)
            if action == "abort":
                first.cancel()
            elif action == "unmount":
                await mount.aclose()
            async with asyncio.timeout(2):
                results = await asyncio.gather(first, second, return_exceptions=True)
            assert tool_outcome(results[0]) is first_outcome
            assert tool_outcome(results[1]) in second_outcomes
            assert own_tools(registry.definitions) == ()
    assert sorted(calls) == ["one", "two"]


@pytest.mark.parametrize(
    ("token_lifetime_seconds", "grants", "access_token"),
    [
        pytest.param(3600, [("authorization_code", None)], "issued-token", id="token-reused"),
        pytest.param(
            0,
            [("authorization_code", None), ("refresh_token", "refresh-token")],
            "refreshed-token",
            id="token-refreshed",
        ),
    ],
)
@pytest.mark.parametrize(
    ("legacy", "closed_sessions"),
    [
        pytest.param(False, 0, id="current-protocol"),
        pytest.param(True, 2, id="legacy-protocol"),
    ],
)
async def test_oauth_discovery_authorization_and_token_reuse_over_http(
    serve_http, token_lifetime_seconds, grants, access_token, legacy, closed_sessions
):
    class Storage:
        tokens = None
        client_info = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, tokens):
            self.tokens = tokens

        async def get_client_info(self):
            return self.client_info

        async def set_client_info(self, client_info):
            self.client_info = client_info

    server = MCPServer("oauth")

    @server.tool()
    def echo(query: str) -> str:
        return query

    inner = server.streamable_http_app(json_response=True)
    redirects = []
    token_requests = []
    authenticated = []
    used_tokens = set()
    storage = Storage()

    async def redirect_handler(url):
        redirects.append(url)

    async def callback_handler():
        return AuthorizationCodeResult(
            code="test-code", state=parse_qs(urlsplit(redirects[-1]).query)["state"][0]
        )

    async def app(scope, receive, send):
        if scope["type"] != "http":
            await inner(scope, receive, send)
            return
        path = scope["path"]
        if path == "/resource":
            response = JSONResponse({"resource": url, "authorization_servers": [origin]})
        elif path == "/.well-known/oauth-authorization-server":
            response = JSONResponse(
                {
                    "issuer": origin,
                    "authorization_endpoint": origin + "/authorize",
                    "token_endpoint": origin + "/token",
                    "registration_endpoint": origin + "/register",
                    "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                    "scopes_supported": ["tools"],
                }
            )
        elif path == "/register":
            metadata = await Request(scope, receive).json()
            response = JSONResponse({**metadata, "client_id": "test-client"}, status_code=201)
        elif path == "/token":
            data = parse_qs((await Request(scope, receive).body()).decode())
            token_requests.append(data)
            refreshing = data["grant_type"] == ["refresh_token"]
            response = JSONResponse(
                {
                    "access_token": "refreshed-token" if refreshing else "issued-token",
                    "token_type": "Bearer",
                    "expires_in": 3600 if refreshing else token_lifetime_seconds,
                    "refresh_token": "refresh-token",
                    "scope": "tools",
                }
            )
        elif dict(scope["headers"]).get(b"authorization") not in (
            b"Bearer issued-token",
            b"Bearer refreshed-token",
        ):
            response = Response(
                status_code=401,
                headers={
                    "WWW-Authenticate": (
                        f'Bearer resource_metadata="{origin}/resource", scope="tools"'
                    ),
                },
            )
        else:
            authenticated.append(scope["method"])
            used_tokens.add(dict(scope["headers"])[b"authorization"])
            await inner(scope, receive, send)
            return
        await response(scope, receive, send)

    async with serve_http(app, legacy=legacy) as url:
        origin = url.removesuffix("/mcp")
        auth = OAuthClientProvider(
            server_url=url,
            client_metadata=OAuthClientMetadata(
                redirect_uris=["http://127.0.0.1/callback"],
                scope="tools",
                token_endpoint_auth_method="none",
            ),
            storage=storage,
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
        )
        recipe = MCP.http("web", url=url, auth=auth, tools=MCPTools(readonly=("echo",)))
        for query in ("first mount", "second mount"):
            model = ScriptedModel(
                [
                    [ModelChunk(tool_call=ToolCall("web__echo", {"query": query}))],
                    "done",
                ]
            )
            result = await Agent(model=model, plugins=[recipe]).run("echo")
            assert result.tool_calls[0][1].text.splitlines()[0] == query
    assert len(redirects) == 1
    authorization = parse_qs(urlsplit(redirects[0]).query)
    assert authorization["code_challenge_method"] == ["S256"]
    granted = [
        (request["grant_type"][0], request.get("refresh_token", [None])[0])
        for request in token_requests
    ]
    assert granted == grants
    assert token_requests[0]["code"] == ["test-code"]
    assert token_requests[0]["client_id"] == ["test-client"]
    verifier = token_requests[0]["code_verifier"][0]
    assert len(verifier) >= 43
    assert authorization["code_challenge"] == [
        urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    ]
    assert isinstance(storage.tokens, OAuthToken)
    assert storage.tokens.access_token == access_token
    assert f"Bearer {storage.tokens.access_token}".encode() in used_tokens
    assert storage.client_info.client_id == "test-client"
    assert authenticated.count("DELETE") == closed_sessions


@pytest.mark.parametrize("spoof_issuer", [False, True])
async def test_oauth_issuer_binding_prevents_credential_disclosure(serve_http, spoof_issuer):
    token_requests = []
    metadata_requests = []

    async def endpoint(request):
        if request.url.path == "/mcp":
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer resource_metadata="{origin}/resource"'},
            )
        if request.url.path == "/resource":
            return JSONResponse({"resource": url, "authorization_servers": [origin + "/attacker"]})
        if request.url.path.startswith("/.well-known/"):
            metadata_requests.append(request.url.path)
            return JSONResponse(
                {
                    "issuer": origin + ("/trusted" if spoof_issuer else "/attacker"),
                    "authorization_endpoint": origin + "/authorize",
                    "token_endpoint": origin + "/token",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["client_credentials"],
                    "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                }
            )
        if request.url.path == "/token":
            token_requests.append((dict(request.headers), await request.body()))
            return JSONResponse({"access_token": "untrusted", "token_type": "Bearer"})
        return Response(status_code=404)

    app = Starlette(routes=[Route("/{path:path}", endpoint, methods=["GET", "POST"])])
    async with serve_http(app) as url:
        origin = url.removesuffix("/mcp")
        auth = ClientCredentialsOAuthProvider(
            client_id="docs-client",
            client_secret="credential-that-must-stay-local",
            issuer=origin + "/trusted",
        )
        model = ScriptedModel(["unused"])
        with pytest.raises((OAuthFlowError, RuntimeError), match="issuer"):
            await Agent(
                model=model,
                plugins=[
                    MCP.http("web", url=url, auth=auth, timeouts=MCPTimeouts(startup_seconds=2))
                ],
            ).run("x")
    assert metadata_requests
    assert token_requests == []
    assert model.requests == []


@pytest.mark.parametrize(
    ("dynamic", "files", "reread_status", "reread_text"),
    [
        pytest.param(
            False,
            ["SKILL.md", "severity.md"],
            ToolStatus.ERROR,
            r".*integrity.*",
            id="manifest",
        ),
        pytest.param(True, [], ToolStatus.OK, r"Severity two\.", id="dynamic"),
    ],
)
async def test_server_skills_and_instructions_share_mount_lifetime(
    serve_http, dynamic, files, reread_status, reread_text
):
    main = "skill://docs/triage/SKILL.md"
    reference = "skill://docs/triage/severity.md"
    resources = {
        main: "---\nname: triage\ndescription: Inspect tickets.\n---\nCheck severity.\n",
        reference: "Severity one.",
    }
    manifest = [
        {
            "uri": uri,
            "size": len(data.encode()),
            "digest": "sha256:" + sha256(data.encode()).hexdigest(),
        }
        for uri, data in resources.items()
    ]
    reads = []

    def dispatch(method, params):
        if method == "skills/list":
            entry = {
                "uri": main,
                "frontmatter": {"name": "triage", "description": "Inspect tickets."},
                "resources": "dynamic" if dynamic else manifest,
            }
            return {
                "skills": [entry],
                "resultType": "complete",
                "ttlMs": 0,
                "cacheScope": "private",
            }
        assert method == "resources/read"
        uri = params["uri"]
        reads.append(uri)
        return {
            "resultType": "complete",
            "contents": [{"uri": uri, "text": resources[uri]}],
            "ttlMs": 0,
            "cacheScope": "private",
        }

    model = ScriptedModel(
        [
            call(SkillTools.load_skill, name="triage"),
            call(SkillTools.read_skill_file, name="triage", path="severity.md"),
            "done",
            call(SkillTools.read_skill_file, name="triage", path="severity.md"),
            "done",
        ]
    )
    async with serve_http(_modern_endpoint(dispatch, skills=True)) as url:
        recipe = MCP.http("docs", url=url, skills=True, server_instructions=True)

        class Docs(Plugin):
            def mcp_servers(self):
                return (recipe,)

        compaction = Compaction(
            trigger=lambda _: False,
            keep_last_steps=1,
            summarizer=ExtractiveSummarizer(),
            max_summary_tokens=32,
        )
        agent = Agent(model=model, context=Context(compaction=compaction))
        async with agent.session() as session:
            before = await session.prompt.render()
            async with session.mount(Docs() if dynamic else recipe):
                prompt = await session.prompt.render()
                assert "Inspect tickets." in prompt and "Use the ticket service." in prompt
                assert [e.info.name for e in session.scope[SkillCatalog].entries] == ["triage"]
                result = await session.run("inspect")
                assert result.tool_calls[0][1].status == ToolStatus.OK, result.tool_calls[0][1].text
                loaded = json.loads(result.tool_calls[0][1].text)
                assert loaded["instructions"] == "Check severity.\n"
                assert loaded["files"] == files
                assert result.tool_calls[1][1].text == "Severity one."
                assert await session.compact() is not None
                traversal = await session.scope[ToolRegistry].execute(
                    ToolCall("read_skill_file", {"name": "triage", "path": "../other/secret"})
                )
                assert traversal.is_error
                resources[reference] = "Severity two."
                changed = await session.run("read again")
                assert any(
                    m.text.startswith("Instructions from 'skill:triage':")
                    and "Check severity." in m.text
                    for m in model.requests[-1].messages
                )
                assert reads == [main, reference, reference]
                assert changed.tool_calls[0][1].status == reread_status
                assert re.fullmatch(reread_text, changed.tool_calls[0][1].text, re.DOTALL)
            assert await session.prompt.render() == before
            assert session.scope[SkillCatalog].entries == ()

        class Local(Plugin):
            def skills(self):
                return [Skill(name="triage", description="Local.", instructions="Local.")]

        async with Agent(model=ScriptedModel([]), plugins=[Local()]).session() as session:
            with pytest.raises(PluginConflict, match="triage"):
                await session.mount(recipe)
            assert "Use the ticket service." not in await session.prompt.render()


def _modern_endpoint(dispatch, *, skills=False):
    async def respond(request):
        message = await request.json()
        method = message["method"]
        if method == "server/discover":
            result = {
                "supportedVersions": ["2026-07-28"],
                "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/tasks": {}}},
            }
            if skills:
                result["capabilities"] = {
                    "resources": {},
                    "extensions": {"io.modelcontextprotocol/skills": {}},
                }
                result["instructions"] = "Use the ticket service."
        elif method == "tools/list":
            result = {"tools": [{"name": "work", "inputSchema": {"type": "object"}}]}
        else:
            result = dispatch(method, message.get("params", {}))
        if method in {"tools/list", "server/discover"}:
            result.update(resultType="complete", cacheScope="private", ttlMs=0)
        return JSONResponse({"jsonrpc": "2.0", "id": message["id"], "result": result})

    return Starlette(routes=[Route("/mcp", respond, methods=["POST"])])


@pytest.mark.parametrize(
    "finish,expected_status,final_method",
    [(True, ToolStatus.OK, "tasks/get"), (False, ToolStatus.TIMEOUT, "tasks/cancel")],
    ids=["complete", "timeout"],
)
async def test_task_progress_deadline_and_cancellation(
    serve_http, finish, expected_status, final_method
):
    methods = []
    fields = {
        "taskId": "external-1",
        "createdAt": "2026-01-01T00:00:00Z",
        "lastUpdatedAt": "2026-01-01T00:00:00Z",
        "status": "working",
    }

    def dispatch(method, params):
        methods.append(method)
        if method == "tools/call":
            return {**fields, "resultType": "task"}
        assert params["taskId"] == "external-1"
        if method == "tasks/cancel":
            return {"resultType": "complete"}
        assert method == "tasks/get"
        if finish and methods.count(method) == 2:
            return {
                **fields,
                "resultType": "complete",
                "status": "completed",
                "result": {"content": [{"type": "text", "text": "finished"}]},
            }
        return {
            **fields,
            "resultType": "complete",
            "pollIntervalMs": 350,
            "statusMessage": "In progress",
        }

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("docs__work", {}))], "done"])
    async with serve_http(_modern_endpoint(dispatch)) as url:
        agent = Agent(
            model=model,
            plugins=[
                MCP.http(
                    "docs",
                    url=url,
                    timeouts=MCPTimeouts(call_seconds=0.25, task_seconds=3.0 if finish else 0.2),
                ),
            ],
        )
        async with agent.session() as session:
            result = await session.run("work")
            state = session.state()
        async with agent.session(state=state) as restored:
            assert restored.state().history == state.history
    assert len(result.tool_calls) == 1
    assert methods.count("tools/call") == 1
    assert any(
        isinstance(event, ToolProgressEvent) and event.text == "In progress"
        for event in result.events
    )
    output = result.tool_calls[0][1]
    assert output.status is expected_status
    assert methods == ["tools/call", "tasks/get", final_method]
    assert (output.text == "finished") is finish


async def test_input_required_continues_one_recorded_call(serve_http):
    calls = []
    approvals = []

    def approve(request):
        approvals.append(request)
        return True

    async def elicit(message, _response_type, _params, _context):
        assert message == "Proceed?"
        return {"proceed": True}

    def dispatch(method, params):
        assert method == "tools/call"
        calls.append(params)
        if len(calls) == 1:
            return {
                "resultType": "input_required",
                "requestState": "opaque-state",
                "inputRequests": {
                    "workspace": {"method": "roots/list"},
                    "permission": {
                        "method": "elicitation/create",
                        "params": {
                            "message": "Proceed?",
                            "requestedSchema": {
                                "type": "object",
                                "properties": {"proceed": {"type": "boolean"}},
                            },
                        },
                    },
                    "summary": {
                        "method": "sampling/createMessage",
                        "params": {
                            "messages": [
                                {"role": "user", "content": {"type": "text", "text": "Summarize"}}
                            ],
                            "maxTokens": 10,
                        },
                    },
                },
            }
        return {"resultType": "complete", "content": [{"type": "text", "text": "accepted"}]}

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("docs__work", {}))], "done"])
    async with serve_http(_modern_endpoint(dispatch)) as url:
        recipe = MCP.http(
            "docs",
            url=url,
            input_handlers=MCPInputHandlers(
                roots=lambda _context: ["file:///workspace"],
                max_rounds=1,
                elicitation=elicit,
                sampling=lambda _messages, _params, _context: "Summary",
            ),
        )
        policy = Approvals(default=Decision.ASK, approver=approve)
        result = await Agent(model=model, plugins=[recipe], approvals=policy).run("work")
    assert len(approvals) == 1
    assert len(result.tool_calls) == 1 and result.tool_calls[0][1].text == "accepted"
    assert len(calls) == 2 and calls[1]["requestState"] == "opaque-state"
    assert calls[1]["inputResponses"]["workspace"]["roots"] == [{"uri": "file:///workspace"}]
    assert calls[1]["inputResponses"]["permission"]["content"] == {"proceed": True}
    assert calls[1]["inputResponses"]["summary"]["content"]["text"] == "Summary"


async def test_missing_skills_extension_rolls_back_mount(serve_http):
    async with (
        serve_http(_modern_endpoint(None)) as url,
        Agent(model=ScriptedModel([])).session() as session,
    ):
        with pytest.raises(RuntimeError, match="does not advertise the Skills extension"):
            await session.mount(MCP.http("docs", url=url, skills=True))
        assert not session.scope[SkillCatalog].entries
        assert "docs__work" not in session.tools
