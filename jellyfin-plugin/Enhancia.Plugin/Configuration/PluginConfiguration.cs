using MediaBrowser.Model.Plugins;

namespace Enhancia.Plugin.Configuration;

/// <summary>
/// Plugin configuration for the Enhancia integration.
/// </summary>
public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>
    /// Gets or sets the base URL of the enhancia-server that the plugin proxies queue requests to.
    /// </summary>
    public string EnhanciaUrl { get; set; } = string.Empty;
}
