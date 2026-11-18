"""
Unit tests for workers/push/ntfy.py against a local aiohttp server that
stands in for ntfy (FR-5.2, FR-5.9, FR-5.10).
"""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from workers.push.ntfy import BACKOFF_SECONDS, NtfyClient

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class FakeNtfy:
    """Answers each POST with the next status in `statuses` (then 200)."""

    def __init__(self, *statuses):
        self.statuses = list(statuses)
        self.requests = []

    async def handle(self, request):
        self.requests.append({"path": request.path, "headers": dict(request.headers),
                              "body": await request.json()})
        status = self.statuses.pop(0) if self.statuses else 200
        return web.json_response({"id": "x"} if status == 200 else {"error": "nope"}, status=status)


@pytest.fixture
async def server():
    servers = []

    async def start(fake):
        app = web.Application()
        app.router.add_post("/", fake.handle)
        srv = TestServer(app)
        await srv.start_server()
        servers.append(srv)
        return str(srv.make_url("/"))

    yield start
    for srv in servers:
        await srv.close()


def _client(url, token="tk_worker"):
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    client = NtfyClient(url, token, sleep=sleep, timeout_seconds=2)
    client.sleeps = sleeps
    return client


async def test_posts_json_to_the_root_with_a_bearer_token(server):
    fake = FakeNtfy()
    client = _client(await server(fake))

    result = await client.publish("watch", "Watchlist: Tyle Road, £1 → £2", "Agent: X", priority=4,
                                  tags=["house"], click="https://www.rightmove.co.uk/properties/1")

    assert result.ok and result.attempts == 1 and result.http_status == 200
    request = fake.requests[0]
    assert request["path"] == "/"
    assert request["headers"]["Authorization"] == "Bearer tk_worker"
    assert request["body"] == {
        "topic": "watch", "title": "Watchlist: Tyle Road, £1 → £2", "message": "Agent: X",
        "priority": 4, "tags": ["house"], "click": "https://www.rightmove.co.uk/properties/1",
    }


async def test_no_token_no_header_and_empty_fields_left_out(server):
    fake = FakeNtfy()
    await _client(await server(fake), token=None).publish("watch", "t", "m")

    assert "Authorization" not in fake.requests[0]["headers"]
    assert fake.requests[0]["body"] == {"topic": "watch", "title": "t", "message": "m", "priority": 3}


async def test_server_error_is_retried_with_backoff(server):
    fake = FakeNtfy(503, 500)
    client = _client(await server(fake))

    result = await client.publish("watch", "t", "m")

    assert result.ok and result.attempts == 3
    assert client.sleeps == list(BACKOFF_SECONDS[:2])


async def test_gives_up_after_three_retries(server):
    fake = FakeNtfy(503, 503, 503, 503, 503)
    client = _client(await server(fake))

    result = await client.publish("watch", "t", "m")

    assert not result.ok and result.retryable
    assert (result.attempts, result.http_status, len(fake.requests)) == (4, 503, 4)
    assert client.sleeps == list(BACKOFF_SECONDS)


async def test_rate_limit_is_retried(server):
    result = await _client(await server(FakeNtfy(429))).publish("watch", "t", "m")
    assert result.ok and result.attempts == 2


@pytest.mark.parametrize("status", [400, 401, 403, 413])
async def test_client_errors_are_not_retried(server, status):
    fake = FakeNtfy(status)
    result = await _client(await server(fake)).publish("watch", "t", "m")

    assert not result.ok and not result.retryable
    assert (result.attempts, result.http_status, len(fake.requests)) == (1, status, 1)
    assert result.error.startswith(f"HTTP {status}")


async def test_unreachable_server_is_retryable_and_never_raises():
    client = _client("http://127.0.0.1:9")    # nothing listens on the discard port

    result = await client.publish("watch", "t", "m")

    assert not result.ok and result.retryable
    assert result.http_status is None and result.attempts == 4
    assert result.error
