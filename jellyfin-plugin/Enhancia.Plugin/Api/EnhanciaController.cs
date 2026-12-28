using System.Buffers;
using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using MediaBrowser.Common.Api;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Logging;

namespace Enhancia.Plugin.Api;

/// <summary>
/// Endpoints consumed by enhancia-server: upload a rendered version beside an existing item
/// (optionally renaming the original as a separate version), and a lightweight authenticated ping.
/// </summary>
[ApiController]
[Route("Enhancia")]
[Authorize(Policy = Policies.RequiresElevation)]
public sealed class EnhanciaController : ControllerBase
{
    private const int MaxFilenameBytes = 220;
    private static readonly Regex UploadIdPattern = new("^[A-Za-z0-9_-]{1,80}$", RegexOptions.Compiled);
    private static readonly object UploadGateLock = new();
    private static readonly Dictionary<string, UploadGate> UploadGates = new(
        OperatingSystem.IsWindows() || OperatingSystem.IsMacOS()
            ? StringComparer.OrdinalIgnoreCase
            : StringComparer.Ordinal);
    private readonly ILibraryManager _libraryManager;
    private readonly ILibraryMonitor _libraryMonitor;
    private readonly IApplicationPaths _applicationPaths;
    private readonly ILogger<EnhanciaController> _logger;

    /// <summary>
    /// Initializes a new instance of the <see cref="EnhanciaController"/> class.
    /// </summary>
    /// <param name="libraryManager">Jellyfin library manager.</param>
    /// <param name="libraryMonitor">Jellyfin library monitor.</param>
    /// <param name="applicationPaths">Jellyfin application paths.</param>
    /// <param name="logger">Logger.</param>
    public EnhanciaController(
        ILibraryManager libraryManager,
        ILibraryMonitor libraryMonitor,
        IApplicationPaths applicationPaths,
        ILogger<EnhanciaController> logger)
    {
        _libraryManager = libraryManager;
        _libraryMonitor = libraryMonitor;
        _applicationPaths = applicationPaths;
        _logger = logger;
    }

    private sealed class UploadConflictException : Exception
    {
        public UploadConflictException(string message)
            : base(message)
        {
        }
    }

    private sealed class UploadGate
    {
        public SemaphoreSlim Semaphore { get; } = new(1, 1);

        public int Users { get; set; }
    }

    private sealed record CompletedUpload(string Path, string? OriginalPath, Guid? ItemId);

    private sealed record UploadIndex(
        Guid OriginalItemId,
        Guid ItemId,
        string Directory,
        string Path,
        string? OriginalPath,
        string? RequestedOriginalFilename);

    private sealed record ItemMigration(
        BaseItem NewItem,
        Guid NewItemId,
        Guid AlternateId,
        string OldMetadataPath,
        string NewMetadataPath,
        bool MetadataMoved);

    /// <summary>
    /// Returns plugin availability, version and supported features.
    /// </summary>
    /// <returns>Plugin status.</returns>
    [HttpGet("Ping")]
    public ActionResult<object> Ping()
    {
        var version = typeof(EnhanciaController).Assembly.GetName().Version?.ToString() ?? "1.2.0.0";
        return Ok(new
        {
            status = "ok",
            version,
            features = new[] { "rename-original", "queue-ui" }
        });
    }

    /// <summary>
    /// Uploads a rendered MKV beside the original Jellyfin item file as another version.
    /// When originalFilename is supplied, the source file is renamed to that name and the
    /// uploaded result takes its place, preserving the Jellyfin item metadata.
    /// </summary>
    /// <param name="itemId">Jellyfin item id of the source media.</param>
    /// <param name="filename">Desired plain MKV filename for the enhanced version.</param>
    /// <param name="uploadId">Stable idempotency key for retries.</param>
    /// <param name="originalFilename">Optional plain MKV filename for the renamed original.</param>
    /// <param name="cancellationToken">Request cancellation token.</param>
    /// <returns>The created or already-existing final path(s).</returns>
    [HttpPost("Upload/{itemId:guid}")]
    [DisableRequestSizeLimit]
    public async Task<ActionResult> Upload(
        [FromRoute] Guid itemId,
        [FromQuery] string? filename,
        [FromQuery] string? uploadId,
        [FromQuery] string? originalFilename,
        CancellationToken cancellationToken)
    {
        if (!TryValidateFilename(filename, out var cleanFilename, out var filenameError))
        {
            return BadRequest(new { error = filenameError });
        }

        var renameOriginal = originalFilename is not null;
        if (renameOriginal)
        {
            if (!TryValidateFilename(originalFilename, out _, out var originalError))
            {
                return BadRequest(new { error = originalError });
            }

            if (string.Equals(cleanFilename, originalFilename, StringComparison.OrdinalIgnoreCase))
            {
                return BadRequest(new { error = "filename and originalFilename must differ" });
            }
        }

        if (string.IsNullOrEmpty(uploadId) || !UploadIdPattern.IsMatch(uploadId))
        {
            return BadRequest(new { error = "uploadId is required and may only contain letters, digits, '_' and '-'" });
        }

        var item = _libraryManager.GetItemById(itemId);
        string sourcePath;
        string directory;
        if (item is null)
        {
            if (!TryReadUploadIndex(uploadId, out var missingItemIndex)
                || !IndexMatchesRequestItem(missingItemIndex, itemId)
                || !RequestedOriginalMatches(missingItemIndex.RequestedOriginalFilename, originalFilename)
                || !Directory.Exists(missingItemIndex.Directory))
            {
                return NotFound(new { error = "Jellyfin item was not found" });
            }

            directory = missingItemIndex.Directory;
            sourcePath = string.Empty;
        }
        else
        {
            if (item is not Video)
            {
                return BadRequest(new { error = "Jellyfin item is not a video" });
            }

            var itemSourcePath = item.Path;
            if (string.IsNullOrWhiteSpace(itemSourcePath) || !Path.IsPathFullyQualified(itemSourcePath))
            {
                return BadRequest(new { error = "Jellyfin item has no usable filesystem path" });
            }

            if (!itemSourcePath.EndsWith(".mkv", StringComparison.OrdinalIgnoreCase))
            {
                return BadRequest(new { error = "Jellyfin item must be an MKV file" });
            }

            var itemDirectory = Path.GetDirectoryName(itemSourcePath);
            if (string.IsNullOrEmpty(itemDirectory) || !Directory.Exists(itemDirectory))
            {
                return NotFound(new { error = "Jellyfin item folder was not found" });
            }

            itemDirectory = Path.GetFullPath(itemDirectory);
            if (Path.GetDirectoryName(itemDirectory) is null)
            {
                return BadRequest(new { error = "Jellyfin item folder cannot be used" });
            }

            sourcePath = itemSourcePath;
            directory = itemDirectory;
        }

        var markerPath = Path.Combine(directory, $".enhancia-upload-{uploadId}.json");
        var gate = AcquireUploadGate(directory);
        var tempPath = Path.Combine(
            directory,
            $".enhancia-upload-{uploadId}-{Guid.NewGuid():N}.tmp");
        var acquired = false;
        try
        {
            await gate.Semaphore.WaitAsync(cancellationToken);
            acquired = true;

            UploadIndex? directoryIndex = null;
            if (item is null)
            {
                if (!TryReadUploadIndex(uploadId, out var currentIndex)
                    || !IndexMatchesRequestItem(currentIndex, itemId)
                    || !RequestedOriginalMatches(currentIndex.RequestedOriginalFilename, originalFilename)
                    || !PathEquals(currentIndex.Directory, directory))
                {
                    TryDeleteUploadIndex(uploadId);
                    return NotFound(new { error = "Jellyfin item was not found" });
                }

                directoryIndex = currentIndex;
            }
            else if (TryReadUploadIndex(uploadId, out var existingIndex)
                && IndexMatchesRequestItem(existingIndex, itemId)
                && RequestedOriginalMatches(existingIndex.RequestedOriginalFilename, originalFilename)
                && PathEquals(existingIndex.Directory, directory))
            {
                directoryIndex = existingIndex;
            }

            if (TryReadCompletedUpload(markerPath, directory, originalFilename, out var completed))
            {
                if (item is null)
                {
                    if (directoryIndex is null
                        || !IndexMatchesCompleted(directoryIndex, completed, directory))
                    {
                        return NotFound(new { error = "Jellyfin item was not found" });
                    }

                    foreach (var path in new[] { completed.Path, completed.OriginalPath })
                    {
                        if (!string.IsNullOrEmpty(path))
                        {
                            NotifyLibrary(path);
                        }
                    }

                    var migratedItemId = completed.ItemId ?? directoryIndex.ItemId;
                    return Ok(BuildResponse(
                        completed.Path,
                        directory,
                        completed.OriginalPath,
                        migratedItemId));
                }

                var matchedIndex = directoryIndex is not null
                    && IndexMatchesCompleted(directoryIndex, completed, directory)
                        ? directoryIndex
                        : null;
                var replayItemId = completed.ItemId ?? matchedIndex?.ItemId ?? item.Id;
                foreach (var path in new[] { completed.Path, completed.OriginalPath })
                {
                    if (!string.IsNullOrEmpty(path))
                    {
                        NotifyLibrary(path);
                    }
                }

                return Ok(BuildResponse(
                    completed.Path,
                    directory,
                    completed.OriginalPath,
                    replayItemId));
            }

            if (item is null)
            {
                TryDeleteUploadIndex(uploadId);
                return NotFound(new { error = "Jellyfin item was not found" });
            }

            if (Directory.Exists(sourcePath) || !System.IO.File.Exists(sourcePath))
            {
                return NotFound(new { error = "Jellyfin item file was not found" });
            }

            long written = 0;
            var buffer = ArrayPool<byte>.Shared.Rent(1024 * 1024);
            try
            {
                await using var stream = new FileStream(
                    tempPath,
                    FileMode.CreateNew,
                    FileAccess.Write,
                    FileShare.None,
                    1024 * 1024,
                    FileOptions.Asynchronous | FileOptions.SequentialScan);
                while (true)
                {
                    var read = await Request.Body.ReadAsync(buffer.AsMemory(0, buffer.Length), cancellationToken);
                    if (read <= 0)
                    {
                        break;
                    }

                    await stream.WriteAsync(buffer.AsMemory(0, read), cancellationToken);
                    written += read;
                }

                await stream.FlushAsync(cancellationToken);
                stream.Flush(flushToDisk: true);
            }
            finally
            {
                ArrayPool<byte>.Shared.Return(buffer);
            }

            if (written == 0)
            {
                return BadRequest(new { error = "uploaded file is empty" });
            }

            if (renameOriginal)
            {
                var originalTarget = string.Equals(
                    originalFilename,
                    Path.GetFileName(sourcePath),
                    StringComparison.OrdinalIgnoreCase)
                    ? sourcePath
                    : ChooseUniquePath(directory, originalFilename!, sourcePath);
                var enhancedTarget = string.Equals(
                    cleanFilename,
                    Path.GetFileName(sourcePath),
                    StringComparison.OrdinalIgnoreCase)
                    ? sourcePath
                    : ChooseUniquePath(
                        directory,
                        cleanFilename,
                        originalTarget == sourcePath ? null : sourcePath);

                var sourceMoved = false;
                var enhancedMoved = false;
                BaseItem? createdAlternate = null;
                BaseItem? parent = null;
                ItemMigration? migration = null;
                Guid resultItemId = itemId;
                string finalPath;
                string? finalOriginalPath;
                try
                {
                    parent = GetParent(item);
                    if (!string.Equals(sourcePath, originalTarget, StringComparison.Ordinal))
                    {
                        System.IO.File.Move(sourcePath, originalTarget, overwrite: false);
                        sourceMoved = true;
                    }

                    System.IO.File.Move(tempPath, enhancedTarget, overwrite: false);
                    enhancedMoved = true;

                    if (!string.Equals(sourcePath, enhancedTarget, StringComparison.Ordinal))
                    {
                        migration = PrepareMigratedItem(
                            item,
                            enhancedTarget,
                            originalTarget,
                            parent,
                            out resultItemId);
                    }
                    else if (!string.Equals(sourcePath, originalTarget, StringComparison.Ordinal))
                    {
                        createdAlternate = EnsureAlternateVersion(item, originalTarget, parent);
                        resultItemId = item.Id;
                    }

                    finalPath = enhancedTarget;
                    finalOriginalPath = originalTarget;
                    await CommitUploadAsync(
                        uploadId,
                        directory,
                        markerPath,
                        itemId,
                        resultItemId,
                        finalPath,
                        finalOriginalPath,
                        originalFilename,
                        cancellationToken);
                }
                catch
                {
                    RollbackMigration(migration, parent);
                    DeleteRolledBackItem(createdAlternate, parent);
                    if (enhancedMoved && System.IO.File.Exists(enhancedTarget) && !System.IO.File.Exists(tempPath))
                    {
                        TryMove(enhancedTarget, tempPath);
                    }

                    if (sourceMoved && System.IO.File.Exists(originalTarget) && !System.IO.File.Exists(sourcePath))
                    {
                        TryMove(originalTarget, sourcePath);
                    }

                    throw;
                }

                if (migration is not null)
                {
                    FinalizeMigration(migration, item, parent);
                }

                _logger.LogInformation(
                    "Enhancia stored {Path} ({Bytes} bytes) and renamed the original to {OriginalPath} for item {ItemId}",
                    finalPath,
                    written,
                    finalOriginalPath,
                    itemId);
                NotifyLibrary(finalPath);
                NotifyLibrary(finalOriginalPath!);
                if (!string.Equals(sourcePath, finalPath, StringComparison.Ordinal))
                {
                    NotifyLibrary(sourcePath);
                }

                return StatusCode(
                    StatusCodes.Status201Created,
                    BuildResponse(finalPath, directory, finalOriginalPath, resultItemId));
            }

            var renamedPath = MoveToUniqueName(tempPath, directory, cleanFilename);
            try
            {
                await CommitUploadAsync(
                    uploadId,
                    directory,
                    markerPath,
                    itemId,
                    itemId,
                    renamedPath,
                    null,
                    null,
                    cancellationToken);
            }
            catch
            {
                TryDelete(renamedPath);
                throw;
            }

            _logger.LogInformation(
                "Enhancia stored {Path} ({Bytes} bytes) for Jellyfin item {ItemId}",
                renamedPath,
                written,
                itemId);
            NotifyLibrary(renamedPath);
            return StatusCode(
                StatusCodes.Status201Created,
                BuildResponse(renamedPath, directory, null, itemId));
        }
        catch (OperationCanceledException)
        {
            throw;
        }
        catch (UploadConflictException ex)
        {
            return Conflict(new { error = ex.Message });
        }
        catch (DirectoryNotFoundException)
        {
            return NotFound(new { error = "Jellyfin item folder was not found" });
        }
        catch (UnauthorizedAccessException ex)
        {
            _logger.LogError(ex, "Enhancia cannot write to the folder for item {ItemId}", itemId);
            return StatusCode(
                StatusCodes.Status403Forbidden,
                new { error = "Enhancia cannot write to the Jellyfin item folder" });
        }
        catch (IOException ex)
        {
            _logger.LogError(ex, "Enhancia could not store upload for item {ItemId}", itemId);
            return StatusCode(
                StatusCodes.Status500InternalServerError,
                new { error = $"could not write the uploaded file: {ex.Message}" });
        }
        finally
        {
            TryDelete(tempPath);
            if (acquired)
            {
                gate.Semaphore.Release();
            }

            ReleaseUploadGate(directory, gate);
        }
    }

    private object BuildResponse(string path, string directory, string? originalPath, Guid itemId)
    {
        if (string.IsNullOrEmpty(originalPath))
        {
            return new
            {
                path,
                filename = Path.GetFileName(path),
                directory,
                itemId = itemId.ToString("N", CultureInfo.InvariantCulture)
            };
        }

        return new
        {
            path,
            filename = Path.GetFileName(path),
            directory,
            originalPath,
            originalFilename = Path.GetFileName(originalPath),
            renamed = true,
            itemId = itemId.ToString("N", CultureInfo.InvariantCulture)
        };
    }

    private BaseItem? GetParent(BaseItem item)
    {
        BaseItem? parent = null;
        if (item.ParentId != Guid.Empty)
        {
            parent = _libraryManager.GetItemById(item.ParentId);
        }

        if (parent is null)
        {
            parent = _libraryManager.GetCollectionFolders(item).FirstOrDefault();
        }

        return parent;
    }

    private ItemMigration? PrepareMigratedItem(
        BaseItem item,
        string enhancedPath,
        string originalPath,
        BaseItem? parent,
        out Guid newItemId)
    {
        newItemId = _libraryManager.GetNewItemId(enhancedPath, item.GetType());
        if (newItemId == item.Id)
        {
            return null;
        }

        var newItem = (BaseItem)Activator.CreateInstance(item.GetType())!;
        item.DeepCopy(newItem);
        newItem.Id = newItemId;
        newItem.Path = enhancedPath;
        newItem.ParentId = item.ParentId;
        newItem.OwnerId = Guid.Empty;
        newItem.DateModified = System.IO.File.GetLastWriteTimeUtc(enhancedPath);
        if (newItem is Video newVideo)
        {
            newVideo.PrimaryVersionId = null;
            newVideo.LocalAlternateVersions = new[] { originalPath };
            newVideo.LinkedAlternateVersions = Array.Empty<LinkedChild>();
            newVideo.PresentationUniqueKey = newVideo.CreatePresentationUniqueKey();
        }

        var oldMetadataPath = item.GetInternalMetadataPath();
        var newMetadataPath = newItem.GetInternalMetadataPath();
        var metadataMoved = false;
        if (!string.Equals(oldMetadataPath, newMetadataPath, StringComparison.OrdinalIgnoreCase)
            && Directory.Exists(oldMetadataPath))
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(newMetadataPath)!);
                if (Directory.Exists(newMetadataPath))
                {
                    Directory.Delete(newMetadataPath, recursive: true);
                }

                Directory.Move(oldMetadataPath, newMetadataPath);
                metadataMoved = true;
                newItem.ImageInfos = newItem.ImageInfos
                    .Select(image => new ItemImageInfo
                    {
                        Path = image.Path?.Replace(oldMetadataPath, newMetadataPath, StringComparison.OrdinalIgnoreCase) ?? string.Empty,
                        Type = image.Type,
                        DateModified = image.DateModified,
                        BlurHash = image.BlurHash
                    })
                    .ToArray();
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Enhancia could not move metadata files for item {ItemId}", item.Id);
            }
        }

        var alternateId = _libraryManager.GetNewItemId(originalPath, newItem.GetType());
        var alternateExisted = _libraryManager.GetItemById(alternateId) is not null;
        try
        {
            _libraryManager.CreateItem(newItem, parent);
        }
        catch
        {
            if (metadataMoved)
            {
                RestoreMigrationMetadata(oldMetadataPath, newMetadataPath);
            }

            throw;
        }

        if (_libraryManager.GetItemById(alternateId) is not null)
        {
            try
            {
                _libraryManager.UpsertLinkedChild(newItemId, alternateId, LinkedChildType.LocalAlternateVersion);
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Enhancia could not link alternate version for item {ItemId}", newItemId);
            }
        }

        return new ItemMigration(
            newItem,
            newItemId,
            alternateExisted ? Guid.Empty : alternateId,
            oldMetadataPath,
            newMetadataPath,
            metadataMoved);
    }

    private void FinalizeMigration(ItemMigration migration, BaseItem oldItem, BaseItem? parent)
    {
        try
        {
            var deleteOptions = new DeleteOptions { DeleteFileLocation = false };
            if (parent is not null)
            {
                _libraryManager.DeleteItem(oldItem, deleteOptions, parent, false);
            }
            else
            {
                _libraryManager.DeleteItem(oldItem, deleteOptions, false);
            }
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Enhancia could not remove the previous Jellyfin item {ItemId}", oldItem.Id);
        }

        try
        {
            _libraryManager.ReattachUserDataAsync(migration.NewItem, CancellationToken.None).GetAwaiter().GetResult();
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Enhancia could not reattach user data for item {ItemId}", migration.NewItemId);
        }

        _logger.LogInformation(
            "Enhancia migrated Jellyfin item {OldItemId} to {NewItemId} at {Path}",
            oldItem.Id,
            migration.NewItemId,
            migration.NewItem.Path);
    }

    private void RollbackMigration(ItemMigration? migration, BaseItem? parent)
    {
        if (migration is null)
        {
            return;
        }

        if (migration.AlternateId != Guid.Empty)
        {
            var alternate = _libraryManager.GetItemById(migration.AlternateId);
            if (alternate is not null && alternate.Id != migration.NewItem.Id)
            {
                DeleteRolledBackItem(alternate, parent);
            }
        }

        if (migration.MetadataMoved)
        {
            RestoreMigrationMetadata(migration.OldMetadataPath, migration.NewMetadataPath);
        }

        DeleteRolledBackItem(migration.NewItem, parent);
    }

    private void RestoreMigrationMetadata(string oldMetadataPath, string newMetadataPath)
    {
        try
        {
            if (!Directory.Exists(newMetadataPath))
            {
                return;
            }

            var parentDirectory = Path.GetDirectoryName(oldMetadataPath);
            if (!string.IsNullOrEmpty(parentDirectory))
            {
                Directory.CreateDirectory(parentDirectory);
            }

            if (Directory.Exists(oldMetadataPath))
            {
                _logger.LogWarning(
                    "Enhancia found existing metadata at {Path} while rolling back; leaving it unchanged",
                    oldMetadataPath);
                return;
            }

            Directory.Move(newMetadataPath, oldMetadataPath);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Enhancia could not restore metadata path {Path}", oldMetadataPath);
        }
    }

    private BaseItem? EnsureAlternateVersion(BaseItem primary, string originalPath, BaseItem? parent)
    {
        BaseItem? created = null;
        try
        {
            var alternateId = _libraryManager.GetNewItemId(originalPath, primary.GetType());
            if (_libraryManager.GetItemById(alternateId) is null)
            {
                var parentFolder = parent as Folder ?? primary.GetParent() as Folder;
                var alternate = _libraryManager.ResolveAlternateVersion(
                    originalPath,
                    primary.GetType(),
                    parentFolder,
                    _libraryManager.GetContentType(primary));
                if (alternate is not null)
                {
                    alternate.OwnerId = primary.Id;
                    alternate.SetPrimaryVersionId(primary.Id);
                    if (primary is Video primaryVideo)
                    {
                        alternate.IsInMixedFolder = primaryVideo.IsInMixedFolder;
                    }

                    _libraryManager.CreateItem(alternate, parent);
                    created = alternate;
                }
            }

            if (_libraryManager.GetItemById(alternateId) is not null)
            {
                _libraryManager.UpsertLinkedChild(primary.Id, alternateId, LinkedChildType.LocalAlternateVersion);
            }
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Enhancia could not register alternate version {Path}", originalPath);
        }

        return created;
    }

    private void DeleteRolledBackItem(BaseItem? created, BaseItem? parent)
    {
        if (created is null)
        {
            return;
        }

        try
        {
            var deleteOptions = new DeleteOptions { DeleteFileLocation = false };
            if (parent is not null)
            {
                _libraryManager.DeleteItem(created, deleteOptions, parent, false);
            }
            else
            {
                _libraryManager.DeleteItem(created, deleteOptions, false);
            }
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Enhancia could not roll back item {ItemId}", created.Id);
        }
    }

    private static UploadGate AcquireUploadGate(string directory)
    {
        lock (UploadGateLock)
        {
            if (!UploadGates.TryGetValue(directory, out var gate))
            {
                gate = new UploadGate();
                UploadGates[directory] = gate;
            }

            gate.Users += 1;
            return gate;
        }
    }

    private static void ReleaseUploadGate(string directory, UploadGate gate)
    {
        lock (UploadGateLock)
        {
            gate.Users -= 1;
            if (gate.Users <= 0
                && UploadGates.TryGetValue(directory, out var current)
                && ReferenceEquals(current, gate))
            {
                UploadGates.Remove(directory);
            }
        }
    }

    private async Task CommitUploadAsync(
        string uploadId,
        string directory,
        string markerPath,
        Guid originalItemId,
        Guid resultItemId,
        string path,
        string? originalPath,
        string? requestedOriginalFilename,
        CancellationToken cancellationToken)
    {
        if (!IsPathWithinDirectory(directory, markerPath))
        {
            throw new IOException("upload marker path is outside the item folder");
        }

        string? markerTemp = $"{markerPath}.{Guid.NewGuid():N}.tmp";
        string? indexTemp = null;
        var markerWritten = false;
        try
        {
            var markerPayload = new Dictionary<string, object?>
            {
                ["path"] = path,
                ["filename"] = Path.GetFileName(path),
                ["itemId"] = resultItemId.ToString("N", CultureInfo.InvariantCulture),
                ["originalItemId"] = originalItemId.ToString("N", CultureInfo.InvariantCulture)
            };
            if (originalPath is not null)
            {
                markerPayload["originalPath"] = originalPath;
                markerPayload["originalFilename"] = Path.GetFileName(originalPath);
                markerPayload["requestedOriginalFilename"] = requestedOriginalFilename;
            }

            var markerJson = JsonSerializer.Serialize(markerPayload);
            await System.IO.File.WriteAllTextAsync(markerTemp, markerJson, cancellationToken);
            System.IO.File.Move(markerTemp, markerPath, overwrite: true);
            markerTemp = null;
            markerWritten = true;

            var indexDirectory = GetIndexDirectory();
            Directory.CreateDirectory(indexDirectory);
            if (!TryGetIndexPath(uploadId, out var indexPath))
            {
                throw new IOException("Enhancia idempotency index path is not usable");
            }

            indexTemp = Path.Combine(indexDirectory, $".{uploadId}-{Guid.NewGuid():N}.tmp");
            var indexPayload = new Dictionary<string, object?>
            {
                ["uploadId"] = uploadId,
                ["originalItemId"] = originalItemId.ToString("N", CultureInfo.InvariantCulture),
                ["itemId"] = resultItemId.ToString("N", CultureInfo.InvariantCulture),
                ["directory"] = directory,
                ["path"] = path,
                ["originalPath"] = originalPath,
                ["requestedOriginalFilename"] = requestedOriginalFilename
            };
            var indexJson = JsonSerializer.Serialize(indexPayload);
            await System.IO.File.WriteAllTextAsync(indexTemp, indexJson, cancellationToken);
            System.IO.File.Move(indexTemp, indexPath, overwrite: true);
            indexTemp = null;
        }
        catch
        {
            if (markerWritten)
            {
                TryDelete(markerPath);
            }

            throw;
        }
        finally
        {
            if (markerTemp is not null)
            {
                TryDelete(markerTemp);
            }

            if (indexTemp is not null)
            {
                TryDelete(indexTemp);
            }
        }
    }

    private string GetIndexDirectory()
    {
        var dataPath = _applicationPaths.DataPath;
        if (string.IsNullOrWhiteSpace(dataPath) || !Path.IsPathFullyQualified(dataPath))
        {
            throw new IOException("Jellyfin application data path is not available");
        }

        return Path.Combine(Path.GetFullPath(dataPath), "enhancia", "uploads");
    }

    private bool TryGetIndexPath(string uploadId, out string indexPath)
    {
        indexPath = string.Empty;
        try
        {
            var indexDirectory = GetIndexDirectory();
            var candidate = Path.Combine(indexDirectory, uploadId + ".json");
            var fullIndexDirectory = Path.GetFullPath(indexDirectory);
            if (!IsPathWithinDirectory(fullIndexDirectory, candidate))
            {
                return false;
            }

            indexPath = Path.GetFullPath(candidate);
            return true;
        }
        catch (Exception ex) when (ex is IOException or ArgumentException or NotSupportedException or PathTooLongException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    private bool TryReadUploadIndex(string uploadId, out UploadIndex index)
    {
        index = null!;
        if (!TryGetIndexPath(uploadId, out var indexPath) || !System.IO.File.Exists(indexPath))
        {
            return false;
        }

        try
        {
            using var document = JsonDocument.Parse(System.IO.File.ReadAllText(indexPath));
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !TryGetStringProperty(root, "uploadId", out var storedUploadId)
                || !string.Equals(storedUploadId, uploadId, StringComparison.Ordinal)
                || !TryGetGuidProperty(root, "originalItemId", out var originalItemId)
                || !TryGetGuidProperty(root, "itemId", out var storedItemId)
                || !TryGetStringProperty(root, "directory", out var storedDirectory)
                || !TryGetStringProperty(root, "path", out var storedPath)
                || string.IsNullOrWhiteSpace(storedDirectory)
                || string.IsNullOrWhiteSpace(storedPath)
                || !Path.IsPathFullyQualified(storedDirectory)
                || !Path.IsPathFullyQualified(storedPath))
            {
                TryDelete(indexPath);
                return false;
            }

            var directory = Path.GetFullPath(storedDirectory);
            var path = Path.GetFullPath(storedPath);
            var markerPath = Path.Combine(directory, $".enhancia-upload-{uploadId}.json");
            if (Path.GetDirectoryName(directory) is null
                || !IsPathWithinDirectory(directory, path)
                || !IsPathWithinDirectory(directory, markerPath))
            {
                TryDelete(indexPath);
                return false;
            }

            string? originalPath = null;
            if (root.TryGetProperty("originalPath", out var originalValue)
                && originalValue.ValueKind != JsonValueKind.Null)
            {
                if (originalValue.ValueKind != JsonValueKind.String)
                {
                    TryDelete(indexPath);
                    return false;
                }

                var storedOriginalPath = originalValue.GetString();
                if (string.IsNullOrWhiteSpace(storedOriginalPath)
                    || !Path.IsPathFullyQualified(storedOriginalPath))
                {
                    TryDelete(indexPath);
                    return false;
                }

                originalPath = Path.GetFullPath(storedOriginalPath);
                if (!IsPathWithinDirectory(directory, originalPath))
                {
                    TryDelete(indexPath);
                    return false;
                }
            }

            string? requestedOriginalFilename = null;
            if (root.TryGetProperty("requestedOriginalFilename", out var requestedValue)
                && requestedValue.ValueKind != JsonValueKind.Null)
            {
                if (requestedValue.ValueKind != JsonValueKind.String)
                {
                    TryDelete(indexPath);
                    return false;
                }

                requestedOriginalFilename = requestedValue.GetString();
                if (string.IsNullOrEmpty(requestedOriginalFilename))
                {
                    TryDelete(indexPath);
                    return false;
                }
            }

            if ((originalPath is null) != (requestedOriginalFilename is null))
            {
                TryDelete(indexPath);
                return false;
            }

            index = new UploadIndex(
                originalItemId,
                storedItemId,
                directory,
                path,
                originalPath,
                requestedOriginalFilename);
            return true;
        }
        catch (Exception ex) when (ex is JsonException or IOException or UnauthorizedAccessException or InvalidOperationException or ArgumentException or NotSupportedException or PathTooLongException)
        {
            TryDelete(indexPath);
            return false;
        }
    }

    private void TryDeleteUploadIndex(string uploadId)
    {
        if (TryGetIndexPath(uploadId, out var indexPath))
        {
            TryDelete(indexPath);
        }
    }

    private static bool IndexMatchesRequestItem(UploadIndex index, Guid itemId)
    {
        return index.OriginalItemId == itemId || index.ItemId == itemId;
    }

    private static bool RequestedOriginalMatches(string? stored, string? requested)
    {
        if (requested is null)
        {
            return stored is null;
        }

        return stored is not null && string.Equals(stored, requested, StringComparison.OrdinalIgnoreCase);
    }

    private static bool IndexMatchesCompleted(UploadIndex index, CompletedUpload completed, string directory)
    {
        if (!PathEquals(index.Directory, directory) || !PathEquals(index.Path, completed.Path))
        {
            return false;
        }

        if (index.OriginalPath is null || completed.OriginalPath is null)
        {
            return index.OriginalPath is null && completed.OriginalPath is null;
        }

        return PathEquals(index.OriginalPath, completed.OriginalPath);
    }

    private static bool PathEquals(string left, string right)
    {
        try
        {
            var comparison = OperatingSystem.IsWindows() || OperatingSystem.IsMacOS()
                ? StringComparison.OrdinalIgnoreCase
                : StringComparison.Ordinal;
            return string.Equals(Path.GetFullPath(left), Path.GetFullPath(right), comparison);
        }
        catch (Exception ex) when (ex is ArgumentException or NotSupportedException or PathTooLongException)
        {
            return false;
        }
    }

    private static bool IsPathWithinDirectory(string directory, string path)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(directory) || string.IsNullOrWhiteSpace(path)
                || !Path.IsPathFullyQualified(directory) || !Path.IsPathFullyQualified(path))
            {
                return false;
            }

            var fullDirectory = Path.GetFullPath(directory);
            var fullPath = Path.GetFullPath(path);
            var relative = Path.GetRelativePath(fullDirectory, fullPath);
            return relative != "."
                && relative != ".."
                && !relative.StartsWith(".." + Path.DirectorySeparatorChar, StringComparison.Ordinal)
                && !relative.StartsWith(".." + Path.AltDirectorySeparatorChar, StringComparison.Ordinal)
                && !Path.IsPathRooted(relative);
        }
        catch (Exception ex) when (ex is ArgumentException or NotSupportedException or PathTooLongException)
        {
            return false;
        }
    }

    private static bool TryGetStringProperty(JsonElement root, string name, out string value)
    {
        value = string.Empty;
        if (!root.TryGetProperty(name, out var property) || property.ValueKind != JsonValueKind.String)
        {
            return false;
        }

        var parsed = property.GetString();
        if (parsed is null)
        {
            return false;
        }

        value = parsed;
        return true;
    }

    private static bool TryGetGuidProperty(JsonElement root, string name, out Guid value)
    {
        value = Guid.Empty;
        if (!root.TryGetProperty(name, out var property)
            || property.ValueKind != JsonValueKind.String
            || !Guid.TryParse(property.GetString(), out var parsed)
            || parsed == Guid.Empty)
        {
            return false;
        }

        value = parsed;
        return true;
    }

    private static string ChooseUniquePath(string directory, string filename, string? avoidPath)
    {
        for (var number = 1; number <= 9999; number++)
        {
            var candidateName = BuildCandidateName(filename, number);
            if (Encoding.UTF8.GetByteCount(candidateName) > MaxFilenameBytes)
            {
                continue;
            }

            var candidatePath = Path.Combine(directory, candidateName);
            if (avoidPath is not null
                && string.Equals(candidatePath, avoidPath, StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }

            if (System.IO.File.Exists(candidatePath) || Directory.Exists(candidatePath))
            {
                continue;
            }

            return candidatePath;
        }

        throw new UploadConflictException("could not find an available filename in the item folder");
    }

    private static void TryMove(string source, string destination)
    {
        try
        {
            System.IO.File.Move(source, destination, overwrite: false);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // Best-effort rollback.
        }
    }

    private static bool TryValidateFilename(string? value, out string clean, out string error)
    {
        clean = string.Empty;
        error = string.Empty;
        if (string.IsNullOrWhiteSpace(value))
        {
            error = "filename is required";
            return false;
        }

        if (value != value.Trim()
            || value is "." or ".."
            || value.StartsWith('.')
            || value.Length > 220
            || !value.EndsWith(".mkv", StringComparison.OrdinalIgnoreCase)
            || value.IndexOfAny(['/', '\\', '\0']) >= 0
            || value.IndexOfAny(['<', '>', ':', '"', '|', '?', '*']) >= 0
            || value.Any(ch => char.IsControl(ch)))
        {
            error = "filename must be a plain MKV filename without path separators or reserved characters";
            return false;
        }

        if (Encoding.UTF8.GetByteCount(value) > MaxFilenameBytes)
        {
            error = "filename is too long";
            return false;
        }

        clean = value;
        return true;
    }

    private static string BuildCandidateName(string filename, int number)
    {
        if (number == 1)
        {
            return filename;
        }

        var suffix = string.Create(CultureInfo.InvariantCulture, $" {number}.mkv");
        var stem = filename[..^4];
        var budget = MaxFilenameBytes - Encoding.UTF8.GetByteCount(suffix);
        stem = TruncateUtf8(stem, budget).TrimEnd(' ', '.');
        if (stem.Length == 0)
        {
            stem = "version";
        }

        return stem + suffix;
    }

    private static string TruncateUtf8(string value, int maxBytes)
    {
        if (maxBytes <= 0)
        {
            return string.Empty;
        }

        if (Encoding.UTF8.GetByteCount(value) <= maxBytes)
        {
            return value;
        }

        var builder = new StringBuilder();
        var used = 0;
        foreach (var rune in value.EnumerateRunes())
        {
            var size = rune.Utf8SequenceLength;
            if (used + size > maxBytes)
            {
                break;
            }

            builder.Append(rune.ToString());
            used += size;
        }

        return builder.ToString();
    }

    private static string MoveToUniqueName(string tempPath, string directory, string filename)
    {
        for (var number = 1; number <= 9999; number++)
        {
            var candidateName = BuildCandidateName(filename, number);
            if (Encoding.UTF8.GetByteCount(candidateName) > MaxFilenameBytes)
            {
                continue;
            }

            var candidatePath = Path.Combine(directory, candidateName);
            if (System.IO.File.Exists(candidatePath) || Directory.Exists(candidatePath))
            {
                continue;
            }

            try
            {
                System.IO.File.Move(tempPath, candidatePath, overwrite: false);
                return candidatePath;
            }
            catch (IOException) when (System.IO.File.Exists(candidatePath) || Directory.Exists(candidatePath))
            {
                // Another writer took the name; try the next suffix.
            }
        }

        throw new UploadConflictException("could not find an available filename in the item folder");
    }

    private static bool TryReadCompletedUpload(
        string markerPath,
        string directory,
        string? requestedOriginalFilename,
        out CompletedUpload completed)
    {
        completed = new CompletedUpload(string.Empty, null, null);
        if (!IsPathWithinDirectory(directory, markerPath) || !System.IO.File.Exists(markerPath))
        {
            return false;
        }

        string? path;
        string? originalPath = null;
        string? requestedOriginal = null;
        Guid? markerItemId = null;
        try
        {
            using var document = JsonDocument.Parse(System.IO.File.ReadAllText(markerPath));
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !root.TryGetProperty("path", out var value)
                || value.ValueKind != JsonValueKind.String)
            {
                TryDelete(markerPath);
                return false;
            }

            path = value.GetString();
            if (root.TryGetProperty("originalPath", out var originalValue)
                && originalValue.ValueKind == JsonValueKind.String)
            {
                originalPath = originalValue.GetString();
            }

            if (root.TryGetProperty("requestedOriginalFilename", out var requestedValue)
                && requestedValue.ValueKind == JsonValueKind.String)
            {
                requestedOriginal = requestedValue.GetString();
            }

            if (root.TryGetProperty("itemId", out var itemIdValue))
            {
                if (itemIdValue.ValueKind == JsonValueKind.String
                    && Guid.TryParse(itemIdValue.GetString(), out var parsedItemId)
                    && parsedItemId != Guid.Empty)
                {
                    markerItemId = parsedItemId;
                }
                else if (itemIdValue.ValueKind != JsonValueKind.Null)
                {
                    TryDelete(markerPath);
                    return false;
                }
            }
        }
        catch (Exception ex) when (ex is JsonException or InvalidOperationException or ArgumentException or NotSupportedException or PathTooLongException)
        {
            TryDelete(markerPath);
            return false;
        }

        if (!TryResolveExistingFile(path, directory, out var fullPath))
        {
            TryDelete(markerPath);
            return false;
        }

        if (requestedOriginalFilename is not null)
        {
            if (originalPath is null
                || !TryResolveExistingFile(originalPath, directory, out var fullOriginalPath)
                || !string.Equals(
                    requestedOriginal ?? Path.GetFileName(fullOriginalPath),
                    requestedOriginalFilename,
                    StringComparison.OrdinalIgnoreCase))
            {
                TryDelete(markerPath);
                return false;
            }

            completed = new CompletedUpload(fullPath, fullOriginalPath, markerItemId);
            return true;
        }

        if (originalPath is not null)
        {
            TryDelete(markerPath);
            return false;
        }

        completed = new CompletedUpload(fullPath, null, markerItemId);
        return true;
    }

    private static bool TryResolveExistingFile(string? path, string directory, out string fullPath)
    {
        fullPath = string.Empty;
        if (string.IsNullOrWhiteSpace(path))
        {
            return false;
        }

        try
        {
            fullPath = Path.GetFullPath(path);
        }
        catch (Exception ex) when (ex is ArgumentException or NotSupportedException or PathTooLongException)
        {
            return false;
        }

        var relative = Path.GetRelativePath(directory, fullPath);
        if (relative == "."
            || relative == ".."
            || relative.StartsWith(".." + Path.DirectorySeparatorChar, StringComparison.Ordinal)
            || Path.IsPathRooted(relative)
            || Directory.Exists(fullPath)
            || !System.IO.File.Exists(fullPath))
        {
            return false;
        }

        return true;
    }

    private void NotifyLibrary(string path)
    {
        try
        {
            _libraryMonitor.ReportFileSystemChanged(path);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Enhancia could not notify Jellyfin about {Path}", path);
        }
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (System.IO.File.Exists(path))
            {
                System.IO.File.Delete(path);
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // Best-effort cleanup.
        }
    }
}
