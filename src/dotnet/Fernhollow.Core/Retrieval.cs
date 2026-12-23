// Vector stores behind one small interface, like src/fernhollow/retrieval.py:
// - AzureSearchRetriever: Azure AI Search with the Azure.Search.Documents SDK, Entra ID, hybrid search.
// - QdrantRetriever: local Qdrant container for the `local` profile (plain REST).
// - InMemoryRetriever: tests and CI, no network.
using System.Net;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;
using Azure.Core;
using Azure.Search.Documents;
using Azure.Search.Documents.Indexes;
using Azure.Search.Documents.Indexes.Models;
using Azure.Search.Documents.Models;

namespace Fernhollow.Core;

public sealed record Hit(Chunk Chunk, double Score);

public interface IRetriever
{
    Task EnsureIndexAsync(int dimensions, CancellationToken ct = default);

    Task UpsertAsync(IReadOnlyList<Chunk> chunks, IReadOnlyList<ReadOnlyMemory<float>> vectors, CancellationToken ct = default);

    Task<IReadOnlyList<Hit>> SearchAsync(string query, ReadOnlyMemory<float> vector, int k, CancellationToken ct = default);

    Task<long> CountAsync(CancellationToken ct = default);
}

public sealed class InMemoryRetriever : IRetriever
{
    private readonly List<(Chunk Chunk, float[] Vector)> _items = [];

    internal static double Cosine(ReadOnlySpan<float> a, ReadOnlySpan<float> b)
    {
        double dot = 0, na = 0, nb = 0;
        var n = Math.Min(a.Length, b.Length);
        for (var i = 0; i < n; i++)
        {
            dot += (double)a[i] * b[i];
        }
        foreach (var x in a)
        {
            na += (double)x * x;
        }
        foreach (var y in b)
        {
            nb += (double)y * y;
        }
        na = Math.Sqrt(na);
        nb = Math.Sqrt(nb);
        return dot / ((na == 0 ? 1.0 : na) * (nb == 0 ? 1.0 : nb));
    }

    public Task EnsureIndexAsync(int dimensions, CancellationToken ct = default) => Task.CompletedTask;

    public Task UpsertAsync(IReadOnlyList<Chunk> chunks, IReadOnlyList<ReadOnlyMemory<float>> vectors, CancellationToken ct = default)
    {
        if (chunks.Count != vectors.Count)
        {
            throw new ArgumentException("chunks and vectors must have the same length");
        }
        for (var i = 0; i < chunks.Count; i++)
        {
            // Replace in place, so the order stays the same as Python's dict.
            var at = _items.FindIndex(item => item.Chunk.Id == chunks[i].Id);
            var entry = (chunks[i], vectors[i].ToArray());
            if (at >= 0)
            {
                _items[at] = entry;
            }
            else
            {
                _items.Add(entry);
            }
        }
        return Task.CompletedTask;
    }

    public Task<IReadOnlyList<Hit>> SearchAsync(string query, ReadOnlyMemory<float> vector, int k, CancellationToken ct = default)
    {
        IReadOnlyList<Hit> hits = _items
            .Select(item => new Hit(item.Chunk, Cosine(vector.Span, item.Vector)))
            .OrderByDescending(h => h.Score)
            .Take(k)
            .ToList();
        return Task.FromResult(hits);
    }

    public Task<long> CountAsync(CancellationToken ct = default) => Task.FromResult((long)_items.Count);
}

public sealed class QdrantRetriever(string url, string collection, HttpClient? http = null) : IRetriever
{
    private readonly string _url = url.TrimEnd('/');
    private readonly HttpClient _http = http ?? new HttpClient { Timeout = TimeSpan.FromSeconds(30) };

    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
    };

    /// <summary>Same point id as Python's uuid.uuid5(uuid.NAMESPACE_URL, chunk_id).</summary>
    internal static Guid PointId(string chunkId)
    {
        byte[] ns = [0x6b, 0xa7, 0xb8, 0x11, 0x9d, 0xad, 0x11, 0xd1, 0x80, 0xb4, 0x00, 0xc0, 0x4f, 0xd4, 0x30, 0xc8];
        var hash = SHA1.HashData([.. ns, .. Encoding.UTF8.GetBytes(chunkId)]);
        hash[6] = (byte)((hash[6] & 0x0F) | 0x50);
        hash[8] = (byte)((hash[8] & 0x3F) | 0x80);
        return new Guid(hash.AsSpan(0, 16), bigEndian: true);
    }

    public async Task EnsureIndexAsync(int dimensions, CancellationToken ct = default)
    {
        using var existing = await _http.GetAsync($"{_url}/collections/{collection}", ct);
        if (existing.StatusCode == HttpStatusCode.OK)
        {
            return;
        }
        var body = new { vectors = new { size = dimensions, distance = "Cosine" } };
        using var created = await _http.PutAsJsonAsync($"{_url}/collections/{collection}", body, ct);
        created.EnsureSuccessStatusCode();
    }

    public async Task UpsertAsync(IReadOnlyList<Chunk> chunks, IReadOnlyList<ReadOnlyMemory<float>> vectors, CancellationToken ct = default)
    {
        var points = chunks.Select((c, i) => new
        {
            id = PointId(c.Id).ToString(),
            vector = vectors[i].ToArray(),
            payload = c,
        });
        using var response = await _http.PutAsJsonAsync(
            $"{_url}/collections/{collection}/points?wait=true", new { points }, Json, ct);
        response.EnsureSuccessStatusCode();
    }

    public async Task<IReadOnlyList<Hit>> SearchAsync(string query, ReadOnlyMemory<float> vector, int k, CancellationToken ct = default)
    {
        var body = new { vector = vector.ToArray(), limit = k, with_payload = true };
        using var response = await _http.PostAsJsonAsync($"{_url}/collections/{collection}/points/search", body, ct);
        response.EnsureSuccessStatusCode();
        var json = await response.Content.ReadFromJsonAsync<JsonObject>(ct) ?? [];
        return (json["result"]?.AsArray() ?? [])
            .Select(p => new Hit(p!["payload"].Deserialize<Chunk>(Json)!, p["score"]!.GetValue<double>()))
            .ToList();
    }

    public async Task<long> CountAsync(CancellationToken ct = default)
    {
        using var response = await _http.PostAsJsonAsync(
            $"{_url}/collections/{collection}/points/count", new { exact = true }, ct);
        if (response.StatusCode == HttpStatusCode.NotFound)
        {
            return 0;
        }
        response.EnsureSuccessStatusCode();
        var json = await response.Content.ReadFromJsonAsync<JsonObject>(ct);
        return json!["result"]!["count"]!.GetValue<long>();
    }
}

/// <summary>A chunk as stored in the Azure AI Search index (same field names as the Python app).</summary>
public sealed class SearchChunk
{
    [JsonPropertyName("id")] public string Id { get; set; } = "";
    [JsonPropertyName("doc_id")] public string DocId { get; set; } = "";
    [JsonPropertyName("title")] public string Title { get; set; } = "";
    [JsonPropertyName("source")] public string Source { get; set; } = "";
    [JsonPropertyName("section")] public string Section { get; set; } = "";
    [JsonPropertyName("text")] public string Text { get; set; } = "";

    [JsonPropertyName("text_vector")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float[]? TextVector { get; set; }
}

/// <summary>
/// Azure AI Search with the Azure.Search.Documents SDK. Keys are turned off on the service;
/// we sign in with Microsoft Entra ID (managed identity in Azure, your own sign-in on a laptop).
/// The index has the same fields as the one the Python app creates, so both apps can share it.
/// </summary>
public sealed class AzureSearchRetriever : IRetriever
{
    private readonly SearchIndexClient _indexes;
    private readonly SearchClient _search;

    public AzureSearchRetriever(
        Uri endpoint,
        string index,
        TokenCredential credential,
        string mode = "hybrid",
        Settings? settings = null)
        : this(CreateIndexClient(endpoint, credential, settings ?? new Settings()), index, mode)
    {
    }

    private static SearchIndexClient CreateIndexClient(Uri endpoint, TokenCredential credential, Settings settings)
    {
        var options = new SearchClientOptions
        {
            Transport = new Azure.Core.Pipeline.HttpClientTransport(HttpRetryHandler.CreateHttpClient(settings)),
        };
        options.Retry.MaxRetries = 0;
        return new SearchIndexClient(endpoint, credential, options);
    }

    public AzureSearchRetriever(SearchIndexClient indexes, string index, string mode = "hybrid")
    {
        if (mode is not ("hybrid" or "vector" or "keyword"))
        {
            throw new ArgumentException("SEARCH_MODE must be hybrid, vector or keyword");
        }
        _indexes = indexes;
        _search = indexes.GetSearchClient(index);
        Index = index;
        Mode = mode;
    }

    public string Index { get; }

    public string Mode { get; }

    public SearchIndex IndexDefinition(int dimensions)
    {
        var definition = new SearchIndex(Index)
        {
            Fields =
            {
                // The Python app leaves "searchable" at the REST default (true for strings).
                new SearchableField("id") { IsKey = true, IsFilterable = true },
                new SearchableField("doc_id") { IsFilterable = true },
                new SearchableField("source") { IsFilterable = true },
                new SearchableField("title"),
                new SearchableField("section"),
                new SearchableField("text") { AnalyzerName = LexicalAnalyzerName.EnMicrosoft },
                new VectorSearchField("text_vector", dimensions, "default") { IsHidden = true },
            },
            VectorSearch = new VectorSearch
            {
                Algorithms = { new HnswAlgorithmConfiguration("hnsw") },
                Profiles = { new VectorSearchProfile("default", "hnsw") },
            },
        };
        return definition;
    }

    public SearchOptions SearchOptionsFor(ReadOnlyMemory<float> vector, int k)
    {
        var options = new SearchOptions { Size = k };
        foreach (var field in new[] { "id", "doc_id", "title", "source", "section", "text" })
        {
            options.Select.Add(field);
        }
        if (Mode is "hybrid" or "vector")
        {
            options.VectorSearch = new VectorSearchOptions
            {
                Queries = { new VectorizedQuery(vector) { KNearestNeighborsCount = k, Fields = { "text_vector" } } },
            };
        }
        return options;
    }

    /// <summary>Search text: the question for hybrid and keyword, none for vector only.</summary>
    public string? SearchTextFor(string query) => Mode is "hybrid" or "keyword" ? query : null;

    public async Task EnsureIndexAsync(int dimensions, CancellationToken ct = default)
    {
        try
        {
            await _indexes.GetIndexAsync(Index, ct);
        }
        catch (Azure.RequestFailedException err) when (err.Status == 404)
        {
            await _indexes.CreateIndexAsync(IndexDefinition(dimensions), ct);
        }
    }

    public async Task UpsertAsync(IReadOnlyList<Chunk> chunks, IReadOnlyList<ReadOnlyMemory<float>> vectors, CancellationToken ct = default)
    {
        var docs = chunks.Select((c, i) => new SearchChunk
        {
            Id = c.Id,
            DocId = c.DocId,
            Title = c.Title,
            Source = c.Source,
            Section = c.Section,
            Text = c.Text,
            TextVector = vectors[i].ToArray(),
        }).ToList();
        for (var start = 0; start < docs.Count; start += 500)
        {
            var batch = IndexDocumentsBatch.MergeOrUpload(docs.Skip(start).Take(500));
            await _search.IndexDocumentsAsync(batch, new IndexDocumentsOptions { ThrowOnAnyError = true }, ct);
        }
    }

    public async Task<IReadOnlyList<Hit>> SearchAsync(string query, ReadOnlyMemory<float> vector, int k, CancellationToken ct = default)
    {
        var response = await _search.SearchAsync<SearchChunk>(SearchTextFor(query), SearchOptionsFor(vector, k), ct);
        var hits = new List<Hit>();
        await foreach (var result in response.Value.GetResultsAsync().WithCancellation(ct))
        {
            var d = result.Document;
            hits.Add(new Hit(new Chunk(d.Id, d.DocId, d.Title, d.Source, d.Section, d.Text), result.Score ?? 0.0));
        }
        return hits;
    }

    public async Task<long> CountAsync(CancellationToken ct = default)
    {
        try
        {
            return (await _search.GetDocumentCountAsync(ct)).Value;
        }
        catch (Azure.RequestFailedException err) when (err.Status == 404)
        {
            return 0;
        }
    }
}
