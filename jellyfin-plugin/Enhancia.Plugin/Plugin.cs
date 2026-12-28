using Enhancia.Plugin.Configuration;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;

namespace Enhancia.Plugin;

/// <summary>
/// Jellyfin plugin entry point for the Enhancia server integration.
/// </summary>
public class EnhanciaPlugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    private static readonly Guid PluginId = Guid.Parse("7c4f3e0a-2b8d-4d6c-9c69-1e8a5d2f6b41");

    /// <summary>
    /// Initializes a new instance of the <see cref="EnhanciaPlugin"/> class.
    /// </summary>
    /// <param name="applicationPaths">Jellyfin application paths.</param>
    /// <param name="xmlSerializer">Jellyfin XML serializer.</param>
    public EnhanciaPlugin(IApplicationPaths applicationPaths, IXmlSerializer xmlSerializer)
        : base(applicationPaths, xmlSerializer)
    {
        Instance = this;
    }

    /// <summary>
    /// Gets the current plugin instance.
    /// </summary>
    public static EnhanciaPlugin? Instance { get; private set; }

    /// <inheritdoc />
    public override string Name => "Enhancia";

    /// <inheritdoc />
    public override string Description => "Delivers rendered media versions and adds queue, pause/resume and cancel controls with live status to Jellyfin item pages.";

    /// <inheritdoc />
    public override Guid Id => PluginId;

    /// <inheritdoc />
    public IEnumerable<PluginPageInfo> GetPages()
    {
        return new[]
        {
            new PluginPageInfo
            {
                Name = "Enhancia",
                DisplayName = "Enhancia",
                EmbeddedResourcePath = "Enhancia.Plugin.Configuration.config.html"
            }
        };
    }
}
