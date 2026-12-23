using System.Net;
using System.Net.Http.Headers;

namespace Fernhollow.Core;

internal sealed class HttpRetryHandler : DelegatingHandler
{
    private readonly int _maxRetries;
    private readonly TimeSpan _baseDelay;
    private readonly TimeSpan _maxDelay;
    private readonly Func<double> _jitter;
    private readonly Func<TimeSpan, CancellationToken, Task> _delayAsync;

    public HttpRetryHandler(
        int maxRetries,
        TimeSpan baseDelay,
        TimeSpan maxDelay,
        HttpMessageHandler? innerHandler = null,
        Func<double>? jitter = null,
        Func<TimeSpan, CancellationToken, Task>? delayAsync = null)
        : base(innerHandler ?? new HttpClientHandler())
    {
        if (maxRetries < 0)
        {
            throw new ArgumentOutOfRangeException(nameof(maxRetries), "Retry count cannot be negative.");
        }
        if (baseDelay <= TimeSpan.Zero)
        {
            throw new ArgumentOutOfRangeException(nameof(baseDelay), "Base delay must be positive.");
        }
        if (maxDelay < TimeSpan.Zero)
        {
            throw new ArgumentOutOfRangeException(nameof(maxDelay), "Maximum delay cannot be negative.");
        }
        _maxRetries = maxRetries;
        _baseDelay = baseDelay;
        _maxDelay = maxDelay;
        _jitter = jitter ?? Random.Shared.NextDouble;
        _delayAsync = delayAsync ?? Task.Delay;
    }

    public static HttpClient CreateHttpClient(Settings settings) =>
        new(new HttpRetryHandler(
            settings.HttpMaxRetries,
            TimeSpan.FromMilliseconds(settings.HttpRetryBaseDelayMs),
            TimeSpan.FromMilliseconds(settings.HttpRetryMaxDelayMs)));

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var content = request.Content is null
            ? null
            : await request.Content.ReadAsByteArrayAsync(cancellationToken);

        for (var attempt = 0; ; attempt++)
        {
            using var outgoing = CloneRequest(request, content);
            var response = await base.SendAsync(outgoing, cancellationToken);
            if (!IsRetryable(response.StatusCode) || attempt >= _maxRetries)
            {
                return response;
            }

            var delay = RetryDelay(attempt, response.Headers.RetryAfter);
            response.Dispose();
            if (delay > TimeSpan.Zero)
            {
                await _delayAsync(delay, cancellationToken);
            }
        }
    }

    private TimeSpan RetryDelay(int retryNumber, RetryConditionHeaderValue? retryAfter)
    {
        if (retryAfter is not null)
        {
            var requestedDelay = retryAfter.Delta
                ?? (retryAfter.Date is { } date ? date - DateTimeOffset.UtcNow : TimeSpan.Zero);
            return Clamp(requestedDelay);
        }

        var exponentialTicks = _baseDelay.Ticks * Math.Pow(2, retryNumber);
        var jitterFactor = 0.5 + Math.Clamp(_jitter(), 0, 1) * 0.5;
        var jitteredTicks = exponentialTicks * jitterFactor;
        return jitteredTicks >= _maxDelay.Ticks
            ? _maxDelay
            : TimeSpan.FromTicks(Math.Max(0, (long)jitteredTicks));
    }

    private TimeSpan Clamp(TimeSpan delay) =>
        TimeSpan.FromTicks(Math.Clamp(delay.Ticks, 0, _maxDelay.Ticks));

    private static bool IsRetryable(HttpStatusCode status) =>
        status == HttpStatusCode.TooManyRequests || (int)status >= 500 && (int)status <= 599;

    private static HttpRequestMessage CloneRequest(HttpRequestMessage request, byte[]? content)
    {
        var clone = new HttpRequestMessage(request.Method, request.RequestUri)
        {
            Version = request.Version,
            VersionPolicy = request.VersionPolicy,
        };
        foreach (var header in request.Headers)
        {
            clone.Headers.TryAddWithoutValidation(header.Key, header.Value);
        }
        if (content is not null)
        {
            clone.Content = new ByteArrayContent(content);
            if (request.Content is not null)
            {
                foreach (var header in request.Content.Headers)
                {
                    clone.Content.Headers.TryAddWithoutValidation(header.Key, header.Value);
                }
            }
        }
        return clone;
    }
}
