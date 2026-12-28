using System.Text;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Net;
using MediaBrowser.Controller.Configuration;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.Logging;

namespace Enhancia.Plugin.Web;

/// <summary>
/// Injects the Enhancia client script into Jellyfin Web's index page without modifying files on disk.
/// </summary>
public sealed class EnhanciaWebMiddleware
{
    private const string ScriptPath = "/Enhancia/Web/enhancia.js";
    private const string ScriptTag = "<script defer src=\"../Enhancia/Web/enhancia.js?v=1.2.0.0\"></script>";
    private readonly RequestDelegate _next;
    private readonly IApplicationPaths _applicationPaths;
    private readonly IServerConfigurationManager _configurationManager;
    private readonly ILogger<EnhanciaWebMiddleware> _logger;

    /// <summary>
    /// Initializes a new instance of the <see cref="EnhanciaWebMiddleware"/> class.
    /// </summary>
    /// <param name="next">Next request delegate.</param>
    /// <param name="applicationPaths">Jellyfin application paths.</param>
    /// <param name="configurationManager">Jellyfin configuration manager.</param>
    /// <param name="logger">Logger.</param>
    public EnhanciaWebMiddleware(
        RequestDelegate next,
        IApplicationPaths applicationPaths,
        IServerConfigurationManager configurationManager,
        ILogger<EnhanciaWebMiddleware> logger)
    {
        _next = next;
        _applicationPaths = applicationPaths;
        _configurationManager = configurationManager;
        _logger = logger;
    }

    /// <summary>
    /// Serves the modified Jellyfin Web index page for item-detail UI injection.
    /// </summary>
    /// <param name="context">HTTP context.</param>
    /// <returns>A task.</returns>
    public async Task InvokeAsync(HttpContext context)
    {
        if (!HttpMethods.IsGet(context.Request.Method) && !HttpMethods.IsHead(context.Request.Method))
        {
            await _next(context);
            return;
        }

        if (!TryGetRelativePath(context.Request.Path, out var relativePath) || !IsWebIndexRequest(relativePath))
        {
            await _next(context);
            return;
        }

        var indexPath = Path.Combine(_applicationPaths.WebPath, "index.html");
        if (!File.Exists(indexPath))
        {
            await _next(context);
            return;
        }

        if (string.IsNullOrWhiteSpace(EnhanciaPlugin.Instance?.Configuration.EnhanciaUrl))
        {
            await _next(context);
            return;
        }

        string html;
        try
        {
            html = await File.ReadAllTextAsync(indexPath, context.RequestAborted);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            _logger.LogWarning(ex, "Enhancia could not read Jellyfin Web index page {Path}", indexPath);
            await _next(context);
            return;
        }

        if (!html.Contains(ScriptPath, StringComparison.OrdinalIgnoreCase))
        {
            var headEnd = html.IndexOf("</head>", StringComparison.OrdinalIgnoreCase);
            html = headEnd >= 0
                ? string.Concat(html.AsSpan(0, headEnd), ScriptTag, html.AsSpan(headEnd))
                : html + ScriptTag;
        }

        var bytes = Encoding.UTF8.GetBytes(html);
        context.Response.StatusCode = StatusCodes.Status200OK;
        context.Response.ContentType = "text/html; charset=utf-8";
        context.Response.Headers["Cache-Control"] = "no-cache";
        context.Response.ContentLength = bytes.Length;
        if (HttpMethods.IsHead(context.Request.Method))
        {
            return;
        }

        await context.Response.Body.WriteAsync(bytes, context.RequestAborted);
    }

    private bool TryGetRelativePath(PathString requestPath, out PathString relativePath)
    {
        var baseUrl = _configurationManager.GetNetworkConfiguration().BaseUrl;
        if (string.IsNullOrEmpty(baseUrl))
        {
            relativePath = requestPath;
            return true;
        }

        return requestPath.StartsWithSegments(
            new PathString(baseUrl),
            StringComparison.OrdinalIgnoreCase,
            out relativePath);
    }

    private static bool IsWebIndexRequest(PathString path)
    {
        var value = (path.Value ?? string.Empty).TrimEnd('/');
        return value.Equals("/web", StringComparison.OrdinalIgnoreCase)
            || value.Equals("/web/index.html", StringComparison.OrdinalIgnoreCase);
    }
}
