using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace Enhancia.Plugin.Api;

/// <summary>
/// Serves the browser script injected into Jellyfin Web item-detail pages.
/// </summary>
[ApiController]
[Route("Enhancia/Web")]
public sealed class EnhanciaWebController : ControllerBase
{
    private const string ScriptResource = "Enhancia.Plugin.Web.enhancia.js";

    /// <summary>
    /// Returns the Enhancia queue UI script.
    /// </summary>
    /// <returns>The embedded JavaScript file.</returns>
    [HttpGet("enhancia.js")]
    [AllowAnonymous]
    public ActionResult GetClientScript()
    {
        var stream = typeof(EnhanciaWebController).Assembly.GetManifestResourceStream(ScriptResource);
        if (stream is null)
        {
            return NotFound();
        }

        Response.Headers["Cache-Control"] = "no-cache";
        return File(stream, "application/javascript; charset=utf-8");
    }
}
