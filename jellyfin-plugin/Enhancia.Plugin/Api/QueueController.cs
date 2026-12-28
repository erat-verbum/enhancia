using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Logging;

namespace Enhancia.Plugin.Api;

/// <summary>
/// Authenticated browser proxy for the Enhancia queue context, enqueue and job action endpoints.
/// </summary>
[ApiController]
[Route("Enhancia/Queue")]
[Authorize]
public sealed class QueueController : ControllerBase
{
    private static readonly Regex JobIdPattern = new("^[A-Za-z0-9_-]{1,80}$", RegexOptions.Compiled);
    private readonly IHttpClientFactory _httpClientFactory;
    private readonly ILogger<QueueController> _logger;

    /// <summary>
    /// Initializes a new instance of the <see cref="QueueController"/> class.
    /// </summary>
    /// <param name="httpClientFactory">HTTP client factory.</param>
    /// <param name="logger">Logger.</param>
    public QueueController(IHttpClientFactory httpClientFactory, ILogger<QueueController> logger)
    {
        _httpClientFactory = httpClientFactory;
        _logger = logger;
    }

    /// <summary>
    /// Gets pipelines and active processing status for a Jellyfin item.
    /// </summary>
    /// <param name="itemId">Jellyfin item id.</param>
    /// <param name="cancellationToken">Request cancellation token.</param>
    /// <returns>The proxied JSON response.</returns>
    [HttpGet("{itemId:guid}")]
    public Task<ActionResult> GetContext(Guid itemId, CancellationToken cancellationToken)
    {
        return ProxyAsync(
            HttpMethod.Get,
            $"api/jellyfin/queue/{itemId:N}",
            null,
            cancellationToken);
    }

    /// <summary>
    /// Adds a Jellyfin item (or all MKV episodes for a series/season) to an Enhancia queue.
    /// </summary>
    /// <param name="itemId">Jellyfin item id.</param>
    /// <param name="body">JSON body with pipeline_id and queue.</param>
    /// <param name="cancellationToken">Request cancellation token.</param>
    /// <returns>The proxied JSON response.</returns>
    [HttpPost("{itemId:guid}")]
    public Task<ActionResult> Enqueue(
        Guid itemId,
        [FromBody] JsonElement body,
        CancellationToken cancellationToken)
    {
        if (body.ValueKind != JsonValueKind.Object)
        {
            return Task.FromResult<ActionResult>(
                BadRequest(new { detail = "request body must be a JSON object" }));
        }

        return ProxyAsync(
            HttpMethod.Post,
            $"api/jellyfin/queue/{itemId:N}",
            body.GetRawText(),
            cancellationToken);
    }

    /// <summary>
    /// Cancels an active Enhancia job.
    /// </summary>
    /// <param name="jobId">Enhancia job id.</param>
    /// <param name="cancellationToken">Request cancellation token.</param>
    /// <returns>The proxied JSON response.</returns>
    [HttpPost("Jobs/{jobId}/cancel")]
    public Task<ActionResult> Cancel(string jobId, CancellationToken cancellationToken)
    {
        return ProxyJobAction(jobId, "cancel", cancellationToken);
    }

    /// <summary>
    /// Pauses an active Enhancia job.
    /// </summary>
    /// <param name="jobId">Enhancia job id.</param>
    /// <param name="cancellationToken">Request cancellation token.</param>
    /// <returns>The proxied JSON response.</returns>
    [HttpPost("Jobs/{jobId}/pause")]
    public Task<ActionResult> Pause(string jobId, CancellationToken cancellationToken)
    {
        return ProxyJobAction(jobId, "pause", cancellationToken);
    }

    /// <summary>
    /// Resumes a paused Enhancia job.
    /// </summary>
    /// <param name="jobId">Enhancia job id.</param>
    /// <param name="cancellationToken">Request cancellation token.</param>
    /// <returns>The proxied JSON response.</returns>
    [HttpPost("Jobs/{jobId}/resume")]
    public Task<ActionResult> Resume(string jobId, CancellationToken cancellationToken)
    {
        return ProxyJobAction(jobId, "resume", cancellationToken);
    }

    private Task<ActionResult> ProxyJobAction(
        string jobId,
        string action,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrEmpty(jobId) || !JobIdPattern.IsMatch(jobId))
        {
            return Task.FromResult<ActionResult>(
                BadRequest(new { detail = "job id is invalid" }));
        }

        return ProxyAsync(
            HttpMethod.Post,
            $"api/items/{jobId}/{action}",
            null,
            cancellationToken);
    }

    private async Task<ActionResult> ProxyAsync(
        HttpMethod method,
        string apiPath,
        string? body,
        CancellationToken cancellationToken)
    {
        var configured = EnhanciaPlugin.Instance?.Configuration.EnhanciaUrl;
        if (string.IsNullOrWhiteSpace(configured))
        {
            return StatusCode(
                StatusCodes.Status503ServiceUnavailable,
                new
                {
                    detail = "Enhancia server URL is not configured. Set it in Jellyfin Dashboard → Plugins → Enhancia."
                });
        }

        var baseUrl = configured.Trim().TrimEnd('/');
        if (!Uri.TryCreate(baseUrl, UriKind.Absolute, out var baseUri)
            || (baseUri.Scheme != Uri.UriSchemeHttp && baseUri.Scheme != Uri.UriSchemeHttps)
            || string.IsNullOrEmpty(baseUri.Host)
            || baseUri.Port <= 0
            || baseUri.Query.Length > 0
            || baseUri.Fragment.Length > 0)
        {
            return StatusCode(
                StatusCodes.Status503ServiceUnavailable,
                new { detail = "Enhancia server URL is invalid. Update it in Jellyfin Dashboard → Plugins → Enhancia." });
        }

        using var request = new HttpRequestMessage(
            method,
            $"{baseUrl}/{apiPath}");
        if (body is not null)
        {
            request.Content = new StringContent(body, Encoding.UTF8, "application/json");
        }

        try
        {
            var client = _httpClientFactory.CreateClient();
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            timeout.CancelAfter(TimeSpan.FromSeconds(30));
            using var response = await client.SendAsync(
                request,
                HttpCompletionOption.ResponseHeadersRead,
                timeout.Token);
            var content = await response.Content.ReadAsStringAsync(timeout.Token);
            var mediaType = response.Content.Headers.ContentType?.MediaType ?? "application/json";
            return new ContentResult
            {
                StatusCode = (int)response.StatusCode,
                Content = content,
                ContentType = mediaType
            };
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            return StatusCode(
                StatusCodes.Status504GatewayTimeout,
                new { detail = "Enhancia server did not respond in time." });
        }
        catch (HttpRequestException ex)
        {
            _logger.LogWarning(ex, "Enhancia queue proxy could not reach {BaseUrl}", baseUrl);
            return StatusCode(
                StatusCodes.Status502BadGateway,
                new { detail = $"Could not reach Enhancia server at {baseUrl}." });
        }
    }
}
