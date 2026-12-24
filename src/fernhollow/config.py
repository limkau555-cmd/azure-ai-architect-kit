"""Settings, read once from environment variables.

The same code runs in every profile. Only these values change:

- local:  LLM_PROVIDER=openai_compatible (Ollama), SEARCH_PROVIDER=qdrant
- free:   LLM_PROVIDER=openai_compatible (Ollama), SEARCH_PROVIDER=azure (AI Search Free)
- payg:   LLM_PROVIDER=azure, SEARCH_PROVIDER=azure
- secure: same as payg, but every Azure endpoint is private
- full:   same as payg, with production-sized defaults
- stub:   LLM_PROVIDER=stub, SEARCH_PROVIDER=memory (tests and CI, no network)

Mix and match is allowed: for example your own Azure OpenAI deployment
(LLM_PROVIDER=azure) with a local Qdrant index (SEARCH_PROVIDER=qdrant).
Put the values in a .env file (see .env.example) or set them in the environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .retry import RetryPolicy

LLM_PROVIDERS = ("azure", "openai_compatible", "stub")
SEARCH_PROVIDERS = ("azure", "qdrant", "memory")


def load_env_file(path: str | os.PathLike[str] = ".env", override: bool = False) -> list[str]:
    """Load KEY=value lines from a .env file into os.environ. Returns the keys it set.

    Use it to point the kit at your own resources without azd. Values already set in the
    environment win unless override=True. Lines starting with # and blank lines are skipped;
    surrounding quotes are removed. No variable expansion.
    """
    file = Path(path)
    if not file.is_file():
        return []
    loaded = []
    for raw in file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and (override or key not in os.environ):
            os.environ[key] = value
            loaded.append(key)
    return loaded


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env(name, "true" if default else "false").lower()
    return value in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    profile: str
    llm_provider: str
    search_provider: str
    # Azure (payg and secure profiles)
    azure_openai_endpoint: str
    azure_ai_token_scope: str
    chat_deployment: str
    embedding_deployment: str
    # OpenAI-compatible local server (Ollama or Foundry Local)
    llm_base_url: str
    local_chat_model: str
    local_embedding_model: str
    # Retrieval
    embedding_dimensions: int
    search_endpoint: str
    search_index: str
    search_api_version: str
    search_mode: str
    qdrant_url: str
    top_k: int
    min_score: float | None
    # Behaviour
    ingest_on_startup: bool
    data_dir: str
    max_question_chars: int
    retry_policy: RetryPolicy

    @classmethod
    def from_env(cls) -> Settings:
        llm_provider = _env("LLM_PROVIDER", "stub")
        search_provider = _env("SEARCH_PROVIDER", "memory")
        if llm_provider not in LLM_PROVIDERS:
            raise ValueError(f"LLM_PROVIDER must be one of {LLM_PROVIDERS}, got '{llm_provider}'")
        if search_provider not in SEARCH_PROVIDERS:
            raise ValueError(
                f"SEARCH_PROVIDER must be one of {SEARCH_PROVIDERS}, got '{search_provider}'"
            )
        default_dims = "1536" if llm_provider == "azure" else "768"
        if llm_provider == "stub":
            default_dims = "256"
        min_score_raw = _env("MIN_RETRIEVAL_SCORE")
        return cls(
            profile=_env("DEPLOYMENT_PROFILE", "local"),
            llm_provider=llm_provider,
            search_provider=search_provider,
            azure_openai_endpoint=_env("AZURE_OPENAI_ENDPOINT").rstrip("/"),
            azure_ai_token_scope=_env("AZURE_AI_TOKEN_SCOPE", "https://ai.azure.com/.default"),
            chat_deployment=_env("AZURE_AI_CHAT_DEPLOYMENT", "chat"),
            embedding_deployment=_env("AZURE_AI_EMBEDDING_DEPLOYMENT", "embedding"),
            llm_base_url=_env("LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/"),
            local_chat_model=_env("LOCAL_CHAT_MODEL", "llama3.2:3b"),
            local_embedding_model=_env("LOCAL_EMBEDDING_MODEL", "nomic-embed-text"),
            embedding_dimensions=int(_env("EMBEDDING_DIMENSIONS", default_dims)),
            search_endpoint=_env("AZURE_SEARCH_ENDPOINT").rstrip("/"),
            search_index=_env("AZURE_SEARCH_INDEX", "fernhollow-docs"),
            search_api_version=_env("AZURE_SEARCH_API_VERSION", "2024-07-01"),
            search_mode=_env("SEARCH_MODE", "hybrid"),
            qdrant_url=_env("QDRANT_URL", "http://localhost:6333").rstrip("/"),
            top_k=int(_env("TOP_K", "4")),
            min_score=float(min_score_raw) if min_score_raw else None,
            ingest_on_startup=_env_bool("INGEST_ON_STARTUP", search_provider == "memory"),
            data_dir=_env("DATA_DIR", "data/docs"),
            max_question_chars=int(_env("MAX_QUESTION_CHARS", "2000")),
            retry_policy=RetryPolicy(
                max_retries=int(_env("MAX_RETRIES", "3")),
                max_wait_seconds=float(_env("RETRY_MAX_WAIT_SECONDS", "8")),
            ),
        )
