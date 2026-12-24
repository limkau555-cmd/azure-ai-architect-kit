"""Chat and embedding clients.

Every real provider here speaks the OpenAI-compatible REST shape
(`/chat/completions` and `/embeddings`):

- Microsoft Foundry: `https://<resource>.openai.azure.com/openai/v1`, signed in with
  Microsoft Entra ID (managed identity in Azure, your own sign-in on a laptop). No API keys.
- Ollama or Foundry Local: `http://localhost:<port>/v1`, no auth.

We call the REST API with httpx instead of an SDK on purpose: the code is short, easy to
read, easy to test with a fake transport, and it does not break when an SDK changes its
major version. See docs/architecture/adr/0003-models-over-plain-rest.md.

The stub clients need no network. CI uses them to run tests and the evaluation.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from .retry import RetryPolicy, request_with_retry

Message = dict[str, str]
TokenProvider = Callable[[], str]


@dataclass
class ChatResult:
    text: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)


class ChatModel(Protocol):
    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.0,
        response_format: dict | None = None,
    ) -> ChatResult: ...


class Embedder(Protocol):
    dimensions: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class EntraTokenProvider:
    """Gets and caches a Microsoft Entra ID access token for one scope.

    In Container Apps, DefaultAzureCredential uses the user-assigned managed identity
    named by the AZURE_CLIENT_ID environment variable. On a laptop it uses your
    `azd auth login` or `az login` session.
    """

    def __init__(self, scope: str, credential: object | None = None) -> None:
        self._scope = scope
        self._credential = credential
        self._token: str = ""
        self._expires_on: float = 0.0

    def __call__(self) -> str:
        if self._token and time.time() < self._expires_on - 300:
            return self._token
        if self._credential is None:
            from azure.identity import DefaultAzureCredential  # imported late: optional dep

            self._credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        token = self._credential.get_token(self._scope)  # type: ignore[attr-defined]
        self._token = token.token
        self._expires_on = float(token.expires_on)
        return self._token


class OpenAICompatibleClient:
    """Chat and embeddings over any OpenAI-compatible endpoint."""

    def __init__(
        self,
        base_url: str,
        chat_model: str,
        embedding_model: str,
        dimensions: int,
        token_provider: TokenProvider | None = None,
        http: httpx.Client | None = None,
        timeout: float = 60.0,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.chat_model = chat_model
        self.embedding_model = embedding_model
        self.dimensions = dimensions
        self._token_provider = token_provider
        self._http = http or httpx.Client(timeout=timeout)
        self._retry_policy = retry_policy or RetryPolicy()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._token_provider is not None:
            headers["Authorization"] = f"Bearer {self._token_provider()}"
        return headers

    def _post(self, path: str, body: dict) -> dict:
        response = request_with_retry(
            self._http,
            "POST",
            f"{self.base_url}{path}",
            self._retry_policy,
            json=body,
            headers=self._headers(),
        )
        if response.status_code >= 400:
            raise ModelError(
                f"{path} returned {response.status_code}: {response.text[:300]}",
                status_code=response.status_code,
            )
        return response.json()

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.0,
        response_format: dict | None = None,
    ) -> ChatResult:
        body: dict = {"model": self.chat_model, "messages": messages}
        # Structured outputs (module 02): {"type": "json_schema", "json_schema": {...}}.
        if response_format:
            body["response_format"] = response_format
        # Some reasoning models only accept the default temperature, so we send it only
        # when the caller asks for something other than the default.
        if temperature:
            body["temperature"] = temperature
        data = self._post("/chat/completions", body)
        text = data["choices"][0]["message"].get("content") or ""
        return ChatResult(
            text=text, model=data.get("model", self.chat_model), usage=data.get("usage", {})
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        data = self._post("/embeddings", {"model": self.embedding_model, "input": texts})
        items = sorted(data["data"], key=lambda item: item["index"])
        return [item["embedding"] for item in items]


class ModelError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


# --------------------------------------------------------------------------------------
# Stubs: deterministic, no network. Good enough to test the plumbing and the evaluation
# harness. They are NOT a measure of answer quality.
# --------------------------------------------------------------------------------------

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "our",
        "should",
        "the",
        "to",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    ]
)


def tokenize(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1]


class HashEmbedder:
    """Bag-of-words hashing embedder. Similar words give similar vectors; no meaning."""

    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        for word in tokenize(text):
            digest = hashlib.md5(word.encode(), usedforsecurity=False).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimensions
            vec[index] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class StubChat:
    """Extractive 'model': answers with the source sentences that best match the question.

    It follows the same contract as the real system prompt: cite sources as [n], and say
    it does not know when the sources do not cover the question.
    """

    model = "stub-extractive"

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.0,
        response_format: dict | None = None,
    ) -> ChatResult:
        # The stub has no structured output mode: response_format is ignored on purpose,
        # so code that asks for JSON must still handle plain text (see module 02).
        user = messages[-1]["content"]
        sources, _, question = user.rpartition("\n\nQuestion:")
        q_words = set(tokenize(question))
        best: list[tuple[int, int, str]] = []
        for number, body in re.findall(r"\[(\d+)\][^\n]*\n(.*?)(?=\n\[\d+\]|\Z)", sources, re.S):
            for sentence in re.split(r"(?<=[.!?])\s+", body.strip()):
                overlap = len(q_words & set(tokenize(sentence)))
                if overlap:
                    best.append((overlap, int(number), sentence.strip()))
        if not best:
            return ChatResult(text=NO_ANSWER, model=self.model)
        best.sort(key=lambda item: -item[0])
        top = best[:2]
        text = " ".join(f"{sentence} [{number}]" for _, number, sentence in top)
        return ChatResult(text=text, model=self.model)


NO_ANSWER = "I don't know. The Fernhollow documents I can search do not cover that question."
