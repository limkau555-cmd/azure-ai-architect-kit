// Settings, read once from environment variables. Same names and defaults as
// src/fernhollow/config.py, so one .env file or azd environment drives both APIs.
using System.Globalization;

namespace Fernhollow.Core;

public sealed record Settings
{
    public static readonly string[] LlmProviders = ["azure", "openai_compatible", "stub"];
    public static readonly string[] SearchProviders = ["azure", "qdrant", "memory"];

    public string Profile { get; init; } = "local";
    public string LlmProvider { get; init; } = "stub";
    public string SearchProvider { get; init; } = "memory";
    public string AzureOpenAiEndpoint { get; init; } = "";
    public string AzureAiTokenScope { get; init; } = "https://ai.azure.com/.default";
    public string ChatDeployment { get; init; } = "chat";
    public string EmbeddingDeployment { get; init; } = "embedding";
    public string LlmBaseUrl { get; init; } = "http://localhost:11434/v1";
    public string LocalChatModel { get; init; } = "llama3.2:3b";
    public string LocalEmbeddingModel { get; init; } = "nomic-embed-text";
    public int EmbeddingDimensions { get; init; } = 256;
    public string SearchEndpoint { get; init; } = "";
    public string SearchIndex { get; init; } = "fernhollow-docs";
    public string SearchMode { get; init; } = "hybrid";
    public string QdrantUrl { get; init; } = "http://localhost:6333";
    public int TopK { get; init; } = 4;
    public double? MinScore { get; init; }
    public bool IngestOnStartup { get; init; } = true;
    public string DataDir { get; init; } = "data/docs";
    public int MaxQuestionChars { get; init; } = 2000;
    public int MaxRetries { get; init; } = 3;
    public double RetryMaxWaitSeconds { get; init; } = 8;

    /// <summary>
    /// A relative DATA_DIR is looked up from the current folder and then its parents, because
    /// `dotnet run --project ...` starts the app in the project folder, not the repository root.
    /// </summary>
    public static string ResolveDataDir(string dataDir)
    {
        if (Path.IsPathRooted(dataDir) || Directory.Exists(dataDir))
        {
            return dataDir;
        }
        for (var dir = new DirectoryInfo(Directory.GetCurrentDirectory()); dir is not null; dir = dir.Parent)
        {
            var candidate = Path.Combine(dir.FullName, dataDir);
            if (Directory.Exists(candidate))
            {
                return candidate;
            }
        }
        return dataDir;
    }

    public static Settings FromEnvironment(Func<string, string?>? getenv = null)
    {
        getenv ??= Environment.GetEnvironmentVariable;
        string Env(string name, string fallback = "") => (getenv(name) ?? fallback).Trim();
        bool EnvBool(string name, bool fallback) =>
            Env(name, fallback ? "true" : "false").ToLowerInvariant() is "1" or "true" or "yes" or "on";

        var llm = Env("LLM_PROVIDER", "stub");
        var search = Env("SEARCH_PROVIDER", "memory");
        if (!LlmProviders.Contains(llm))
        {
            throw new ArgumentException($"LLM_PROVIDER must be one of {string.Join(", ", LlmProviders)}, got '{llm}'");
        }
        if (!SearchProviders.Contains(search))
        {
            throw new ArgumentException($"SEARCH_PROVIDER must be one of {string.Join(", ", SearchProviders)}, got '{search}'");
        }
        var defaultDims = llm switch { "stub" => "256", "azure" => "1536", _ => "768" };
        var minScore = Env("MIN_RETRIEVAL_SCORE");
        var maxRetries = int.Parse(Env("MAX_RETRIES", "3"), CultureInfo.InvariantCulture);
        var maxWaitSeconds = double.Parse(Env("RETRY_MAX_WAIT_SECONDS", "8"), CultureInfo.InvariantCulture);
        if (maxRetries < 0)
        {
            throw new ArgumentOutOfRangeException("MAX_RETRIES", "MAX_RETRIES must be non-negative.");
        }
        if (!double.IsFinite(maxWaitSeconds) || maxWaitSeconds < 0 || maxWaitSeconds > TimeSpan.MaxValue.TotalSeconds)
        {
            throw new ArgumentOutOfRangeException("RETRY_MAX_WAIT_SECONDS", "RETRY_MAX_WAIT_SECONDS must be a non-negative finite duration.");
        }
        return new Settings
        {
            Profile = Env("DEPLOYMENT_PROFILE", "local"),
            LlmProvider = llm,
            SearchProvider = search,
            AzureOpenAiEndpoint = Env("AZURE_OPENAI_ENDPOINT").TrimEnd('/'),
            AzureAiTokenScope = Env("AZURE_AI_TOKEN_SCOPE", "https://ai.azure.com/.default"),
            ChatDeployment = Env("AZURE_AI_CHAT_DEPLOYMENT", "chat"),
            EmbeddingDeployment = Env("AZURE_AI_EMBEDDING_DEPLOYMENT", "embedding"),
            LlmBaseUrl = Env("LLM_BASE_URL", "http://localhost:11434/v1").TrimEnd('/'),
            LocalChatModel = Env("LOCAL_CHAT_MODEL", "llama3.2:3b"),
            LocalEmbeddingModel = Env("LOCAL_EMBEDDING_MODEL", "nomic-embed-text"),
            EmbeddingDimensions = int.Parse(Env("EMBEDDING_DIMENSIONS", defaultDims), CultureInfo.InvariantCulture),
            SearchEndpoint = Env("AZURE_SEARCH_ENDPOINT").TrimEnd('/'),
            SearchIndex = Env("AZURE_SEARCH_INDEX", "fernhollow-docs"),
            SearchMode = Env("SEARCH_MODE", "hybrid"),
            QdrantUrl = Env("QDRANT_URL", "http://localhost:6333").TrimEnd('/'),
            TopK = int.Parse(Env("TOP_K", "4"), CultureInfo.InvariantCulture),
            MinScore = minScore.Length > 0 ? double.Parse(minScore, CultureInfo.InvariantCulture) : null,
            IngestOnStartup = EnvBool("INGEST_ON_STARTUP", search == "memory"),
            DataDir = ResolveDataDir(Env("DATA_DIR", "data/docs")),
            MaxQuestionChars = int.Parse(Env("MAX_QUESTION_CHARS", "2000"), CultureInfo.InvariantCulture),
            MaxRetries = maxRetries,
            RetryMaxWaitSeconds = maxWaitSeconds,
        };
    }
}
