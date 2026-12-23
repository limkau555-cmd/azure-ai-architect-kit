using System.Net;
using System.Net.Http.Headers;
using Fernhollow.Core;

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
        using var client = Client(responses, delays, maxRetries: 2, baseDelayMs: 200, maxDelayMs: 1000, jitter: 0.5);

        using var response = await client.PostAsync("https://example.test", new StringContent("{\"query\":\"test\"}"));

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal(3, responses.Calls);
        Assert.Equal([TimeSpan.FromMilliseconds(150), TimeSpan.FromMilliseconds(300)], delays);
        Assert.Equal(["{\"query\":\"test\"}", "{\"query\":\"test\"}", "{\"query\":\"test\"}"], responses.RequestBodies);
    }

    [Fact]
    public async Task Retry_after_is_honored_and_capped_by_the_maximum_wait()
    {
        var throttled = new HttpResponseMessage(HttpStatusCode.TooManyRequests);
        throttled.Headers.RetryAfter = new RetryConditionHeaderValue(TimeSpan.FromSeconds(30));
        var responses = new SequenceHandler(throttled, new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 1, baseDelayMs: 100, maxDelayMs: 1500, jitter: 0);

        using var response = await client.GetAsync("https://example.test");

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal([TimeSpan.FromMilliseconds(1500)], delays);
    }

    [Fact]
    public async Task Does_not_retry_400_responses()
    {
        var responses = new SequenceHandler(
            new HttpResponseMessage(HttpStatusCode.BadRequest),
            new HttpResponseMessage(HttpStatusCode.OK));
        var delays = new List<TimeSpan>();
        using var client = Client(responses, delays, maxRetries: 3, baseDelayMs: 100, maxDelayMs: 1000, jitter: 1);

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
            "HTTP_MAX_RETRIES" => "5",
            "HTTP_RETRY_BASE_DELAY_MS" => "125",
            "HTTP_RETRY_MAX_DELAY_MS" => "2500",
            _ => null,
        });

        Assert.Equal(5, settings.HttpMaxRetries);
        Assert.Equal(125, settings.HttpRetryBaseDelayMs);
        Assert.Equal(2500, settings.HttpRetryMaxDelayMs);
    }

    private static HttpClient Client(
        HttpMessageHandler inner,
        List<TimeSpan> delays,
        int maxRetries,
        int baseDelayMs,
        int maxDelayMs,
        double jitter) =>
        new(new HttpRetryHandler(
            maxRetries,
            TimeSpan.FromMilliseconds(baseDelayMs),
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
