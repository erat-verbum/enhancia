using Enhancia.Plugin.Api;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Enhancia.Plugin;

/// <summary>
/// Finishes interrupted rename-original deliveries after a Jellyfin crash or power loss.
/// </summary>
public sealed class EnhanciaStartupRecovery : IHostedService
{
    private readonly IServiceProvider _services;
    private readonly IHostApplicationLifetime _lifetime;
    private readonly ILogger<EnhanciaStartupRecovery> _logger;

    /// <summary>
    /// Initializes a new instance of the <see cref="EnhanciaStartupRecovery"/> class.
    /// </summary>
    /// <param name="services">Application service provider.</param>
    /// <param name="lifetime">Application lifetime.</param>
    /// <param name="logger">Logger.</param>
    public EnhanciaStartupRecovery(
        IServiceProvider services,
        IHostApplicationLifetime lifetime,
        ILogger<EnhanciaStartupRecovery> logger)
    {
        _services = services;
        _lifetime = lifetime;
        _logger = logger;
    }

    /// <inheritdoc />
    public Task StartAsync(CancellationToken cancellationToken)
    {
        _ = Task.Run(() => RunRecoveryAsync(cancellationToken), CancellationToken.None);
        return Task.CompletedTask;
    }

    /// <inheritdoc />
    public Task StopAsync(CancellationToken cancellationToken)
    {
        return Task.CompletedTask;
    }

    private async Task RunRecoveryAsync(CancellationToken cancellationToken)
    {
        try
        {
            // Wait for Jellyfin to finish starting its library manager before touching items.
            var deadline = DateTime.UtcNow + TimeSpan.FromSeconds(90);
            while (!_lifetime.ApplicationStarted.IsCancellationRequested
                && DateTime.UtcNow < deadline
                && !cancellationToken.IsCancellationRequested)
            {
                await Task.Delay(200, cancellationToken);
            }

            for (var attempt = 0; attempt < 5 && !cancellationToken.IsCancellationRequested; attempt++)
            {
                var controller = ActivatorUtilities.CreateInstance<EnhanciaController>(_services);
                if (controller.RecoverPendingUploads() == 0)
                {
                    return;
                }

                await Task.Delay(TimeSpan.FromSeconds(2), cancellationToken);
            }

            _logger.LogError("Enhancia startup recovery left pending uploads unresolved");
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Enhancia startup recovery failed");
        }
    }
}
