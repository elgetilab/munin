"""X-Munin-Auth-Source: retrieval lets only a browser approve an action
(ADR 0007), so the gateway says how it recognised the caller."""
import httpx
import pytest

BROWSER = {"X-Munin-User": "u7", "X-Munin-Email": "user7@example.org"}
RAW = "sk-munin-" + "ab" * 16
BEARER = {"Authorization": f"Bearer {RAW}"}
APPROVE = "/api/chats/c1/actions/act_1/approve"


@pytest.fixture
def seen(client, gw_env, monkeypatch):
    """The requests that reach a fake retrieval."""
    conn = gw_env.get_db()
    conn.execute(
        "INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("key_u7", gw_env.hash_key(RAW), RAW[:16], "u7", "laptop", "2026-12-01T00:00:00+00:00"))
    conn.commit()
    conn.close()

    async def ask_auth(owner):
        return httpx.Response(200, json={"email": "user7@example.org", "name": "User Seven", "role": "user"})
    monkeypatch.setattr(gw_env, "_ask_auth", ask_auth)
    requests: list[httpx.Request] = []

    def handler(request):
        requests.append(request)
        return httpx.Response(202, json={"actions": [], "poll": True})
    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url=gw_env.CLUSTER_TUNNEL, transport=httpx.MockTransport(handler)))
    return requests


@pytest.mark.parametrize("who, source", [(BROWSER, "browser"), (BEARER, "api_key")])
@pytest.mark.parametrize("claimed", [None, "browser", "api_key"])
def test_the_gateway_says_who_asks_whatever_the_client_claims(client, seen, who, source, claimed):
    headers = {**who, **({"X-Munin-Auth-Source": claimed} if claimed else {})}
    assert client.post(APPROVE, headers=headers).status_code == 202
    assert seen[-1].headers.get_list("X-Munin-Auth-Source") == [source]


def test_a_used_up_quota_blocks_no_click(client, gw_env, seen, monkeypatch):
    monkeypatch.setattr(gw_env, "check_rate_limits", lambda caller: {"code": "rate_limited", "message": "used up"})
    for what in ("approve", "reject"):
        path = f"/api/chats/c1/actions/act_1/{what}"
        assert client.post(path, headers=BROWSER).status_code == 202
        assert client.post(path, headers=BEARER).status_code == 429
    for path in ("/api/chats/c1/actions", "/api/chats/c1/actions/act_1/approve/x", "/api/chats/c1/pin"):
        assert client.post(path, headers=BROWSER).status_code == 429, path
    assert len(seen) == 2


@pytest.mark.parametrize("who, expected", [(BROWSER, []), (BEARER, ["true"])])
@pytest.mark.parametrize("claimed", [None, "false"])
def test_an_api_key_chat_on_api_is_never_saved(client, seen, who, expected, claimed):
    # /v1 always marks requests ephemeral; /api/chat/completions with a key
    # must too, or a persona in the body saves a conversation.
    headers = {**who, **({"X-Munin-Ephemeral": claimed} if claimed else {})}
    client.post("/api/chat/completions", headers=headers, json={"persona": "munin", "messages": []})
    assert seen[-1].headers.get_list("X-Munin-Ephemeral") == expected


@pytest.mark.parametrize("method, path, free", [
    ("GET", "collections", True), ("PATCH", "collections/col_1", True), ("PUT", "documents/doc_1/collection", True),
    ("DELETE", "documents/doc_1", True), ("GET", "documents", True),
    ("POST", "documents/upload", False), ("POST", "documents/upload/x/cancel", False),
    ("GET", "documentsx", False), ("GET", "collectionsx", False)])
def test_a_used_up_quota_does_not_block_looking_after_documents(client, gw_env, seen, monkeypatch, method, path, free):
    # Taking a reader away has to work always.
    monkeypatch.setattr(gw_env, "check_rate_limits", lambda caller: {"code": "rate_limited", "message": "used up"})
    assert client.request(method, f"/api/{path}", headers=BROWSER).status_code == (202 if free else 429)
    assert client.request(method, f"/api/{path}", headers=BEARER).status_code == 429
