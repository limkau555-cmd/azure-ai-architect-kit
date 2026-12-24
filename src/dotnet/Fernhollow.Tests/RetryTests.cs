using System.ClientModel;
using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using Fernhollow.Core;
using Microsoft.Extensions.AI;

namespace Fernhollow.Tests;

public class RetryTests
{
    [Fact]
    public async Task Retries_429_and_5xx_with_jittered_exponential_delays()
    {
        var responses = new SequenceHandler(
            new HttpResponseMessage(HttpStatusCode.TooManyRequests),
            new HttpResponseMessage(HttpStatusCode.ServiceUnavailable),
            new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 2, maxDelayMs: 1000, jitter: 0.5);

        using var response = await client.PostAsync("https://example.test", new StringContent("{\"query\":\"test\"}"));

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal(3, responses.Calls);
        Assert.Equal([TimeSpan.FromMilliseconds(250), TimeSpan.FromMilliseconds(500)], delays);
        Assert.Equal(["{\"query\":\"test\"}", "{\"query\":\"test\"}", "{\"query\":\"test\"}"], responses.RequestBodies);
    }

    [Fact]
    public async Task Retry_after_above_the_maximum_wait_returns_the_original_response()
    {
        var throttled = new HttpResponseMessage(HttpStatusCode.TooManyRequests);
        throttled.Headers.RetryAfter = new RetryConditionHeaderValue(TimeSpan.FromSeconds(30));
        var responses = new SequenceHandler(throttled, new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 1, maxDelayMs: 1500, jitter: 0);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.TooManyRequests, response.StatusCode);
        Assert.Equal(1, responses.Calls);
        Assert.Empty(delays);
    }

    [Fact]
    public async Task Retry_after_within_the_limit_is_honored()
    {
        var throttled = new HttpResponseMessage(HttpStatusCode.TooManyRequests);
        throttled.Headers.RetryAfter = new RetryConditionHeaderValue(TimeSpan.FromSeconds(1));
        var responses = new SequenceHandler(throttled, new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 1, maxDelayMs: 1500, jitter: 0);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal(2, responses.Calls);
        Assert.Equal([TimeSpan.FromSeconds(1)], delays);
    }

    [Fact]
    public async Task Retry_after_http_date_above_the_limit_is_not_retried()
    {
        var throttled = new HttpResponseMessage(HttpStatusCode.TooManyRequests);
        throttled.Headers.RetryAfter = new RetryConditionHeaderValue(DateTimeOffset.UtcNow.AddMinutes(2));
        var responses = new SequenceHandler(throttled, new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 1, maxDelayMs: 1000, jitter: 0);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.TooManyRequests, response.StatusCode);
        Assert.Equal(1, responses.Calls);
        Assert.Empty(delays);
    }

    [Fact]
    public async Task Exponential_backoff_is_capped_before_jitter()
    {
        var responses = new SequenceHandler(
            new HttpResponseMessage(HttpStatusCode.ServiceUnavailable),
            new HttpResponseMessage(HttpStatusCode.ServiceUnavailable),
            new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 2, maxDelayMs: 200, jitter: 0.5);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal([TimeSpan.FromMilliseconds(100), TimeSpan.FromMilliseconds(100)], delays);
    }

    [Theory]
    [InlineData(0, 1)]
    [InlineData(2, 3)]
    public async Task Configured_retry_count_limits_transport_calls(int retries, int expectedCalls)
    {
        var settings = Settings.FromEnvironment(name => name switch
        {
            "MAX_RETRIES" => retries.ToString(CultureInfo.InvariantCulture),
            "RETRY_MAX_WAIT_SECONDS" => "0",
            _ => null,
        });
        var responses = new SequenceHandler(Enumerable.Range(0, expectedCalls)
            .Select(_ => new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)).ToArray());
        using var client = HttpRetryHandler.CreateHttpClient(settings, responses);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.ServiceUnavailable, response.StatusCode);
        Assert.Equal(expectedCalls, responses.Calls);
    }

    [Theory]
    [InlineData(0, 1)]
    [InlineData(2, 3)]
    public async Task Factory_model_uses_only_the_configured_retry_count(int retries, int expectedCalls)
    {
        var settings = Settings.FromEnvironment(name => name switch
        {
            "LLM_PROVIDER" => "openai_compatible",
            "LLM_BASE_URL" => "http://localhost:12345/v1",
            "MAX_RETRIES" => retries.ToString(CultureInfo.InvariantCulture),
            "RETRY_MAX_WAIT_SECONDS" => "0",
            _ => null,
        });
        var responses = new SequenceHandler(Enumerable.Range(0, expectedCalls)
            .Select(_ => new HttpResponseMessage(HttpStatusCode.TooManyRequests)).ToArray());
        var (chat, _) = Factory.BuildModels(settings, responses);

        var error = await Assert.ThrowsAsync<ClientResultException>(
            () => chat.GetResponseAsync([new ChatMessage(ChatRole.User, "Hello")]));

        Assert.Equal(429, error.Status);
        Assert.Equal(expectedCalls, responses.Calls);
    }

    [Fact]
    public async Task Does_not_retry_400_responses()
    {
        var responses = new SequenceHandler(
            new HttpResponseMessage(HttpStatusCode.BadRequest),
            new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 3, maxDelayMs: 1000, jitter: 1);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.BadRequest, response.StatusCode);
        Assert.Equal(1, responses.Calls);
        Assert.Empty(delays);
    }

    [Fact]
    public void Settings_control_retry_count_and_backoff_limits()
    {
        var settings = Settings.FromEnvironment(name => name switch
        {
            "MAX_RETRIES" => "5",
            "RETRY_MAX_WAIT_SECONDS" => "2.5",
            _ => null,
        });

        Assert.Equal(5, settings.MaxRetries);
        Assert.Equal(2.5, settings.RetryMaxWaitSeconds);
        var defaults = Settings.FromEnvironment(_ => null);
        Assert.Equal(3, defaults.MaxRetries);
        Assert.Equal(8, defaults.RetryMaxWaitSeconds);
    }

    [Theory]
    [InlineData("MAX_RETRIES", "-1")]
    [InlineData("RETRY_MAX_WAIT_SECONDS", "-1")]
    [InlineData("RETRY_MAX_WAIT_SECONDS", "NaN")]
    [InlineData("RETRY_MAX_WAIT_SECONDS", "Infinity")]
    public void Invalid_retry_settings_are_rejected(string variable, string value) =>
        Assert.Throws<ArgumentOutOfRangeException>(() =>
            Settings.FromEnvironment(name => name == variable ? value : null));

    private static HttpClient Client(
        HttpMessageHandler inner,
        List<TimeSpan> delays,
        int maxRetries,
        int maxDelayMs,
        double jitter) =>
        new(new HttpRetryHandler(
            maxRetries,
            TimeSpan.FromMilliseconds(maxDelayMs),
            inner,
            () => jitter,
            (delay, _) =>
            {
                delays.Add(delay);
                return Task.CompletedTask;
            }));

    private sealed class SequenceHandler(params HttpResponseMessage[] responses) : HttpMessageHandler
    {
        private int _calls;

        public int Calls => _calls;

        public List<string> RequestBodies { get; } = [];

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            if (request.Content is not null)
            {
                RequestBodies.Add(await request.Content.ReadAsStringAsync(cancellationToken));
            }
            return responses[_calls++];
        }
    }
}
