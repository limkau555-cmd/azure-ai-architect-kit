// Build the right clients for the current profile, from Settings (like src/fernhollow/factory.py).
// Every real model goes through Microsoft.Extensions.AI (IChatClient, IEmbeddingGenerator), so
// swapping a provider changes this file only.
using System.ClientModel;
using System.ClientModel.Primitives;
using Azure.Core;
using Azure.Identity;
using Microsoft.Extensions.AI;
using OpenAI;

namespace Fernhollow.Core;

public static class Factory
{
    public const string SearchScope = "https://search.azure.com/.default";

    /// <summary>
    /// In Container Apps, DefaultAzureCredential uses the user-assigned managed identity named by
    /// AZURE_CLIENT_ID. On a laptop it uses your `azd auth login` or `az login` session.
    /// </summary>
    public static TokenCredential Credential() =>
        new DefaultAzureCredential(new DefaultAzureCredentialOptions { ExcludeInteractiveBrowserCredential = true });

    public static (IChatClient Chat, IEmbeddingGenerator<string, Embedding<float>> Embedder) BuildModels(Settings settings) =>
        BuildModels(settings, null);

    internal static (IChatClient Chat, IEmbeddingGenerator<string, Embedding<float>> Embedder) BuildModels(
        Settings settings, HttpMessageHandler? transport)
    {
        if (settings.LlmProvider == "stub")
        {
            return (new StubChatClient(), new HashEmbeddingGenerator(settings.EmbeddingDimensions));
        }
        OpenAIClient client;
        string chatModel, embeddingModel;
        if (settings.LlmProvider == "azure")
        {
            if (settings.AzureOpenAiEndpoint.Length == 0)
            {
                throw new ArgumentException("AZURE_OPENAI_ENDPOINT is required when LLM_PROVIDER=azure");
            }
            // The Azure OpenAI v1 API with a Microsoft Entra token. No API keys.
            // This is the pattern Learn shows for the v1 API ("API version lifecycle", 2026-05-13),
            // including the OPENAI001 suppression: the token-policy constructor is still marked
            // for evaluation in the OpenAI package.
            var tokens = new BearerTokenPolicy(Credential(), settings.AzureAiTokenScope);
#pragma warning disable OPENAI001
            client = new OpenAIClient(tokens, ModelOptions(settings, new Uri($"{settings.AzureOpenAiEndpoint}/openai/v1"), transport));
#pragma warning restore OPENAI001
            (chatModel, embeddingModel) = (settings.ChatDeployment, settings.EmbeddingDeployment);
        }
        else
        {
            // Ollama or Foundry Local: no auth. The client needs a credential object, so it gets a placeholder.
            client = new OpenAIClient(
                new ApiKeyCredential("not-used-by-local-servers"),
                ModelOptions(settings, new Uri(settings.LlmBaseUrl), transport));
            (chatModel, embeddingModel) = (settings.LocalChatModel, settings.LocalEmbeddingModel);
        }
        var chat = client.GetChatClient(chatModel).AsIChatClient();
        var embedder = client.GetEmbeddingClient(embeddingModel)
            .AsIEmbeddingGenerator(settings.EmbeddingDimensions);
        return (chat, embedder);
    }

    private static OpenAIClientOptions ModelOptions(Settings settings, Uri endpoint, HttpMessageHandler? transport) => new()
    {
        Endpoint = endpoint,
        Transport = new System.ClientModel.Primitives.HttpClientPipelineTransport(HttpRetryHandler.CreateHttpClient(settings, transport)),
        RetryPolicy = new System.ClientModel.Primitives.ClientRetryPolicy(0),
    };

    public static IRetriever BuildRetriever(Settings settings)
    {
        switch (settings.SearchProvider)
        {
            case "memory":
                return new InMemoryRetriever();
            case "qdrant":
                var http = HttpRetryHandler.CreateHttpClient(settings);
                http.Timeout = TimeSpan.FromSeconds(30);
                return new QdrantRetriever(settings.QdrantUrl, settings.SearchIndex, http);
            default:
                if (settings.SearchEndpoint.Length == 0)
                {
                    throw new ArgumentException("AZURE_SEARCH_ENDPOINT is required when SEARCH_PROVIDER=azure");
                }
                return new AzureSearchRetriever(
                    new Uri(settings.SearchEndpoint),
                    settings.SearchIndex,
                    Credential(),
                    settings.SearchMode,
                    settings);
        }
    }

    public static RagService BuildService(Settings settings)
    {
        var (chat, embedder) = BuildModels(settings);
        return new RagService(chat, embedder, BuildRetriever(settings), settings.TopK, settings.MinScore, settings.MaxQuestionChars);
    }
}
