using Enhancia.Plugin.Web;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using Microsoft.AspNetCore.Hosting;
using Microsoft.Extensions.DependencyInjection;

namespace Enhancia.Plugin;

/// <summary>
/// Registers plugin services, including the middleware that injects the client script into Jellyfin Web.
/// </summary>
public sealed class EnhanciaServiceRegistrator : IPluginServiceRegistrator
{
    /// <inheritdoc />
    public void RegisterServices(IServiceCollection serviceCollection, IServerApplicationHost applicationHost)
    {
        serviceCollection.AddSingleton<IStartupFilter, EnhanciaStartupFilter>();
    }
}
