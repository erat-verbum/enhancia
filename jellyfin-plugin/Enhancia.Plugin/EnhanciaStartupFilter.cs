using Enhancia.Plugin.Web;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;

namespace Enhancia.Plugin;

/// <summary>
/// Adds the Jellyfin Web script injection middleware to the server pipeline.
/// </summary>
public sealed class EnhanciaStartupFilter : IStartupFilter
{
    /// <inheritdoc />
    public Action<IApplicationBuilder> Configure(Action<IApplicationBuilder> next)
    {
        return app =>
        {
            app.UseMiddleware<EnhanciaWebMiddleware>();
            next(app);
        };
    }
}
