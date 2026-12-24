"""Build the right clients for the current profile, from Settings."""

from __future__ import annotations

from .config import Settings
from .models import EntraTokenProvider, HashEmbedder, OpenAICompatibleClient, StubChat
from .rag import RagService
from .retrieval import AzureSearchRetriever, InMemoryRetriever, QdrantRetriever


def build_models(settings: Settings):
    """Return (chat, embedder)."""
    if settings.llm_provider == "stub":
        return StubChat(), HashEmbedder(settings.embedding_dimensions)
    if settings.llm_provider == "azure":
        if not settings.azure_openai_endpoint:
            raise ValueError("AZURE_OPENAI_ENDPOINT is required when LLM_PROVIDER=azure")
        client = OpenAICompatibleClient(
            base_url=f"{settings.azure_openai_endpoint}/openai/v1",
            chat_model=settings.chat_deployment,
            embedding_model=settings.embedding_deployment,
            dimensions=settings.embedding_dimensions,
            token_provider=EntraTokenProvider(settings.azure_ai_token_scope),
            retry_policy=settings.retry_policy,
        )
        return client, client
    client = OpenAICompatibleClient(
        base_url=settings.llm_base_url,
        chat_model=settings.local_chat_model,
        embedding_model=settings.local_embedding_model,
        dimensions=settings.embedding_dimensions,
        retry_policy=settings.retry_policy,
    )
    return client, client


def build_retriever(settings: Settings):
    if settings.search_provider == "memory":
        return InMemoryRetriever()
    if settings.search_provider == "qdrant":
        return QdrantRetriever(
            settings.qdrant_url, settings.search_index, retry_policy=settings.retry_policy
        )
    if not settings.search_endpoint:
        raise ValueError("AZURE_SEARCH_ENDPOINT is required when SEARCH_PROVIDER=azure")
    return AzureSearchRetriever(
        endpoint=settings.search_endpoint,
        index=settings.search_index,
        token_provider=EntraTokenProvider(AzureSearchRetriever.SCOPE),
        api_version=settings.search_api_version,
        mode=settings.search_mode,
        retry_policy=settings.retry_policy,
    )


def build_service(settings: Settings) -> RagService:
    chat, embedder = build_models(settings)
    return RagService(
        chat=chat,
        embedder=embedder,
        retriever=build_retriever(settings),
        top_k=settings.top_k,
        min_score=settings.min_score,
        max_question_chars=settings.max_question_chars,
    )
