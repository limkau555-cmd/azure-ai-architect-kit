"""Vector stores behind one small interface.

- AzureSearchRetriever: Azure AI Search (Foundry IQ), REST API, Entra ID auth, hybrid search.
- QdrantRetriever: local Qdrant container for the `local` profile.
- InMemoryRetriever: tests and CI, no network.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import asdict, dataclass
from typing import Protocol

import httpx

from .chunking import Chunk
from .models import TokenProvider
from .retry import RetryPolicy, request_with_retry


@dataclass
class Hit:
    chunk: Chunk
    score: float


class Retriever(Protocol):
    def ensure_index(self, dimensions: int) -> None: ...

    def upsert(self, chunks: list[Chunk], vectors: list[list[float]]) -> None: ...

    def search(self, query: str, vector: list[float], k: int) -> list[Hit]: ...

    def count(self) -> int: ...


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


class InMemoryRetriever:
    def __init__(self) -> None:
        self._items: list[tuple[Chunk, list[float]]] = []

    def ensure_index(self, dimensions: int) -> None:
        return None

    def upsert(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        by_id = {c.id: (c, v) for c, v in self._items}
        for chunk, vector in zip(chunks, vectors, strict=True):
            by_id[chunk.id] = (chunk, vector)
        self._items = list(by_id.values())

    def search(self, query: str, vector: list[float], k: int) -> list[Hit]:
        scored = [Hit(chunk, _cosine(vector, v)) for chunk, v in self._items]
        scored.sort(key=lambda h: -h.score)
        return scored[:k]

    def count(self) -> int:
        return len(self._items)


class QdrantRetriever:
    def __init__(
        self,
        url: str,
        collection: str,
        http: httpx.Client | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.collection = collection
        self._http = http or httpx.Client(timeout=30.0)
        self._retry_policy = retry_policy or RetryPolicy()

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        return request_with_retry(self._http, method, url, self._retry_policy, **kwargs)

    def ensure_index(self, dimensions: int) -> None:
        response = self._request("GET", f"{self.url}/collections/{self.collection}")
        if response.status_code == 200:
            return
        if response.status_code != 404:
            response.raise_for_status()
        body = {"vectors": {"size": dimensions, "distance": "Cosine"}}
        self._request(
            "PUT", f"{self.url}/collections/{self.collection}", json=body
        ).raise_for_status()

    def upsert(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        points = [
            {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, c.id)), "vector": v, "payload": asdict(c)}
            for c, v in zip(chunks, vectors, strict=True)
        ]
        url = f"{self.url}/collections/{self.collection}/points?wait=true"
        self._request("PUT", url, json={"points": points}).raise_for_status()

    def search(self, query: str, vector: list[float], k: int) -> list[Hit]:
        url = f"{self.url}/collections/{self.collection}/points/search"
        body = {"vector": vector, "limit": k, "with_payload": True}
        response = self._request("POST", url, json=body)
        response.raise_for_status()
        return [Hit(Chunk(**p["payload"]), float(p["score"])) for p in response.json()["result"]]

    def count(self) -> int:
        response = self._request(
            "POST", f"{self.url}/collections/{self.collection}/points/count", json={"exact": True}
        )
        if response.status_code == 404:
            return 0
        response.raise_for_status()
        return int(response.json()["result"]["count"])


class AzureSearchRetriever:
    """Azure AI Search over REST. Keys are turned off on the service; we sign in with Entra ID."""

    SCOPE = "https://search.azure.com/.default"

    def __init__(
        self,
        endpoint: str,
        index: str,
        token_provider: TokenProvider,
        api_version: str = "2024-07-01",
        mode: str = "hybrid",
        http: httpx.Client | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        if mode not in ("hybrid", "vector", "keyword"):
            raise ValueError("SEARCH_MODE must be hybrid, vector or keyword")
        self.endpoint = endpoint.rstrip("/")
        self.index = index
        self.api_version = api_version
        self.mode = mode
        self._token_provider = token_provider
        self._http = http or httpx.Client(timeout=30.0)
        self._retry_policy = retry_policy or RetryPolicy()

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        return request_with_retry(self._http, method, url, self._retry_policy, **kwargs)

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._token_provider()}",
        }

    def _url(self, path: str) -> str:
        return f"{self.endpoint}{path}?api-version={self.api_version}"

    def index_definition(self, dimensions: int) -> dict:
        text = {"type": "Edm.String", "searchable": True, "retrievable": True}
        tag = {"type": "Edm.String", "filterable": True, "retrievable": True}
        return {
            "name": self.index,
            "fields": [
                {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
                {"name": "doc_id", **tag},
                {"name": "source", **tag},
                {"name": "title", **text},
                {"name": "section", **text},
                {"name": "text", **text, "analyzer": "en.microsoft"},
                {
                    "name": "text_vector",
                    "type": "Collection(Edm.Single)",
                    "searchable": True,
                    "retrievable": False,
                    "dimensions": dimensions,
                    "vectorSearchProfile": "default",
                },
            ],
            "vectorSearch": {
                "algorithms": [{"name": "hnsw", "kind": "hnsw"}],
                "profiles": [{"name": "default", "algorithm": "hnsw"}],
            },
        }

    def ensure_index(self, dimensions: int) -> None:
        response = self._request(
            "GET", self._url(f"/indexes/{self.index}"), headers=self._headers()
        )
        if response.status_code == 200:
            return
        if response.status_code != 404:
            response.raise_for_status()
        response = self._request(
            "PUT",
            self._url(f"/indexes/{self.index}"),
            json=self.index_definition(dimensions),
            headers=self._headers(),
        )
        response.raise_for_status()

    def upsert(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        docs = [
            {"@search.action": "mergeOrUpload", **asdict(c), "text_vector": v}
            for c, v in zip(chunks, vectors, strict=True)
        ]
        for start in range(0, len(docs), 500):
            response = self._request(
                "POST",
                self._url(f"/indexes/{self.index}/docs/index"),
                json={"value": docs[start : start + 500]},
                headers=self._headers(),
            )
            response.raise_for_status()

    def search_body(self, query: str, vector: list[float], k: int) -> dict:
        body: dict = {"top": k, "select": "id,doc_id,title,source,section,text"}
        if self.mode in ("hybrid", "keyword"):
            body["search"] = query
        if self.mode in ("hybrid", "vector"):
            body["vectorQueries"] = [
                {"kind": "vector", "vector": vector, "fields": "text_vector", "k": k}
            ]
        return body

    def search(self, query: str, vector: list[float], k: int) -> list[Hit]:
        response = self._request(
            "POST",
            self._url(f"/indexes/{self.index}/docs/search"),
            json=self.search_body(query, vector, k),
            headers=self._headers(),
        )
        response.raise_for_status()
        hits = []
        for doc in response.json().get("value", []):
            chunk = Chunk(
                id=doc["id"],
                doc_id=doc.get("doc_id", ""),
                title=doc.get("title", ""),
                source=doc.get("source", ""),
                section=doc.get("section", ""),
                text=doc.get("text", ""),
            )
            hits.append(Hit(chunk, float(doc.get("@search.score", 0.0))))
        return hits

    def count(self) -> int:
        response = self._request(
            "GET", self._url(f"/indexes/{self.index}/docs/$count"), headers=self._headers()
        )
        if response.status_code == 404:
            return 0
        response.raise_for_status()
        return int(response.text.strip().lstrip("﻿"))
