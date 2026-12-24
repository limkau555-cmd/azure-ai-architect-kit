"""The REST clients are tested with a fake HTTP transport: no network, no Azure."""

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from fernhollow.chunking import Chunk
from fernhollow.config import Settings
from fernhollow.factory import build_models, build_retriever
from fernhollow.models import ModelError, OpenAICompatibleClient
from fernhollow.retrieval import AzureSearchRetriever, QdrantRetriever
from fernhollow.retry import RetryPolicy


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_chat_sends_bearer_token_and_parses_reply():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"model": "chat", "choices": [{"message": {"content": "Hi [1]"}}], "usage": {}},
        )

    client = OpenAICompatibleClient(
        "https://x.openai.azure.com/openai/v1",
        "chat",
        "embedding",
        1536,
        token_provider=lambda: "token123",
        http=_client(handler),
    )
    result = client.complete([{"role": "user", "content": "hello"}])
    assert result.text == "Hi [1]"
    assert seen["url"] == "https://x.openai.azure.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer token123"
    assert seen["body"]["model"] == "chat"
    assert "temperature" not in seen["body"]


def test_local_client_sends_no_auth_and_orders_embeddings():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "Authorization" not in request.headers
        return httpx.Response(
            200, json={"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]}
        )

    client = OpenAICompatibleClient(
        "http://localhost:11434/v1", "llama", "nomic", 1, http=_client(handler)
    )
    assert client.embed(["a", "b"]) == [[1.0], [2.0]]


def test_model_errors_keep_the_status_code():
    client = OpenAICompatibleClient(
        "http://x/v1",
        "m",
        "e",
        1,
        http=_client(lambda r: httpx.Response(429, text="slow down")),
        retry_policy=RetryPolicy(max_retries=0),
    )
    with pytest.raises(ModelError) as err:
        client.complete([{"role": "user", "content": "hi"}])
    assert err.value.status_code == 429


def test_azure_search_hybrid_body_and_parsing():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer t"
        assert "api-version=2024-07-01" in str(request.url)
        body = json.loads(request.content)
        assert body["search"] == "oil change"
        assert body["vectorQueries"][0]["fields"] == "text_vector"
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "@search.score": 0.03,
                        "id": "a-000",
                        "doc_id": "a",
                        "title": "A",
                        "source": "a.md",
                        "section": "S",
                        "text": "t",
                    }
                ]
            },
        )

    retriever = AzureSearchRetriever(
        "https://s.search.windows.net", "idx", lambda: "t", http=_client(handler)
    )
    hits = retriever.search("oil change", [0.1, 0.2], 3)
    assert hits[0].chunk.doc_id == "a"
    assert hits[0].score == pytest.approx(0.03)


def test_azure_search_vector_mode_has_no_text_query():
    retriever = AzureSearchRetriever("https://s", "idx", lambda: "t", mode="vector")
    body = retriever.search_body("q", [0.1], 2)
    assert "search" not in body and body["vectorQueries"]


def test_azure_search_index_definition_uses_dimensions():
    retriever = AzureSearchRetriever("https://s", "idx", lambda: "t")
    fields = {f["name"]: f for f in retriever.index_definition(768)["fields"]}
    assert fields["text_vector"]["dimensions"] == 768
    assert fields["id"]["key"] is True


def test_qdrant_upsert_uses_stable_uuids():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"result": {}})

    retriever = QdrantRetriever("http://q:6333", "c", http=_client(handler))
    chunk = Chunk("a-000", "a", "A", "a.md", "", "t")
    retriever.upsert([chunk], [[0.1]])
    retriever.upsert([chunk], [[0.1]])
    assert bodies[0]["points"][0]["id"] == bodies[1]["points"][0]["id"]


def test_chat_sends_response_format_only_when_asked():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = OpenAICompatibleClient(
        "http://localhost:11434/v1", "llama", "nomic", 1, http=_client(handler)
    )
    schema = {"type": "json_schema", "json_schema": {"name": "a", "strict": True, "schema": {}}}
    client.complete([{"role": "user", "content": "hi"}])
    client.complete([{"role": "user", "content": "hi"}], response_format=schema)
    assert "response_format" not in bodies[0]
    assert bodies[1]["response_format"] == schema


def test_model_retries_transient_responses_with_capped_backoff(monkeypatch):
    calls = []
    waits = []
    monkeypatch.setattr("fernhollow.retry.time.sleep", waits.append)
    monkeypatch.setattr("fernhollow.retry.random.uniform", lambda low, high: high)

    def handler(request):
        calls.append(request)
        if len(calls) <= 3:
            return httpx.Response(500 if len(calls) < 3 else 429)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    client = OpenAICompatibleClient(
        "http://x/v1",
        "m",
        "e",
        1,
        http=_client(handler),
        retry_policy=RetryPolicy(max_retries=3, max_wait_seconds=0.75),
    )
    assert client.embed(["text"]) == [[1.0]]
    assert len(calls) == 4
    assert waits == [0.5, 0.75, 0.75]


@pytest.mark.parametrize("kind", ["model", "azure", "qdrant"])
def test_clients_honor_retry_after_and_preserve_requests(kind, monkeypatch):
    requests = []
    waits = []
    monkeypatch.setattr("fernhollow.retry.time.sleep", waits.append)

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        if kind == "model":
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        if kind == "azure":
            return httpx.Response(200, json={"value": []})
        return httpx.Response(200, json={"result": []})

    http = _client(handler)
    if kind == "model":
        client = OpenAICompatibleClient("http://x/v1", "m", "e", 1, http=http)
        assert client.complete([{"role": "user", "content": "hi"}]).text == "ok"
    elif kind == "azure":
        assert (
            AzureSearchRetriever("https://s", "idx", lambda: "t", http=http).search("q", [0.1], 1)
            == []
        )
    else:
        assert QdrantRetriever("http://q", "idx", http=http).search("q", [0.1], 1) == []
    assert waits == [2]
    assert requests[0].method == requests[1].method
    assert requests[0].url == requests[1].url
    assert requests[0].content == requests[1].content


def test_retry_after_date_and_excessive_wait(monkeypatch):
    waits = []
    monkeypatch.setattr("fernhollow.retry.time.sleep", waits.append)
    calls = []
    date = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": date})
        return httpx.Response(429, headers={"Retry-After": "100"})

    client = OpenAICompatibleClient(
        "http://x/v1",
        "m",
        "e",
        1,
        http=_client(handler),
        retry_policy=RetryPolicy(max_retries=3, max_wait_seconds=40),
    )
    with pytest.raises(ModelError) as err:
        client.complete([{"role": "user", "content": "hi"}])
    assert err.value.status_code == 429
    assert len(calls) == 2
    assert len(waits) == 1 and 0 < waits[0] <= 30


def test_model_retries_stop_at_configured_limit(monkeypatch):
    calls = []
    waits = []
    monkeypatch.setattr("fernhollow.retry.time.sleep", waits.append)
    monkeypatch.setattr("fernhollow.retry.random.uniform", lambda low, high: high)

    def handler(request):
        calls.append(request)
        return httpx.Response(503, headers={"Retry-After": "invalid"}, text="unavailable")

    client = OpenAICompatibleClient(
        "http://x/v1",
        "m",
        "e",
        1,
        http=_client(handler),
        retry_policy=RetryPolicy(max_retries=2, max_wait_seconds=1),
    )
    with pytest.raises(ModelError) as err:
        client.complete([{"role": "user", "content": "hi"}])
    assert err.value.status_code == 503
    assert len(calls) == 3
    assert waits == [0.5, 1]


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_non_transient_model_errors_are_not_retried(status, monkeypatch):
    calls = []
    monkeypatch.setattr("fernhollow.retry.time.sleep", lambda _: pytest.fail("unexpected retry"))

    def handler(request):
        calls.append(request)
        return httpx.Response(status, text="failure")

    client = OpenAICompatibleClient("http://x/v1", "m", "e", 1, http=_client(handler))
    with pytest.raises(ModelError) as err:
        client.complete([{"role": "user", "content": "hi"}])
    assert err.value.status_code == status
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["azure", "qdrant"])
def test_search_index_does_not_create_after_retries_fail(kind, monkeypatch):
    calls = []
    monkeypatch.setattr("fernhollow.retry.time.sleep", lambda _: None)

    def handler(request):
        calls.append(request.method)
        return httpx.Response(503)

    http = _client(handler)
    policy = RetryPolicy(max_retries=2)
    retriever = (
        AzureSearchRetriever("https://s", "idx", lambda: "t", http=http, retry_policy=policy)
        if kind == "azure"
        else QdrantRetriever("http://q", "idx", http=http, retry_policy=policy)
    )
    with pytest.raises(httpx.HTTPStatusError):
        retriever.ensure_index(1)
    assert calls == ["GET", "GET", "GET"]


def test_retry_settings_reach_factory_clients(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("SEARCH_PROVIDER", "qdrant")
    monkeypatch.setenv("MAX_RETRIES", "0")
    monkeypatch.setenv("RETRY_MAX_WAIT_SECONDS", "1.5")
    settings = Settings.from_env()
    model, _ = build_models(settings)
    retriever = build_retriever(settings)
    assert model._retry_policy == RetryPolicy(0, 1.5)
    assert retriever._retry_policy == RetryPolicy(0, 1.5)
    monkeypatch.setenv("MAX_RETRIES", "-1")
    with pytest.raises(ValueError, match="MAX_RETRIES"):
        Settings.from_env()
