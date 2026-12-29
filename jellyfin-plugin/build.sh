#!/usr/bin/env bash
# Build the Jellyfin plugin and emit an installable folder in dist/Enhancia.
# Requires a .NET 10 SDK (Jellyfin 12.4 plugins target net10.0).
set -euo pipefail
cd "$(dirname "$0")"

DOTNET="${DOTNET:-dotnet}"
PROJECT="Enhancia.Plugin/Enhancia.Plugin.csproj"
OUT="$PWD/dist/Enhancia"

rm -rf "$PWD/dist"
"$DOTNET" publish "$PROJECT" -c Release -o "$OUT" --nologo

# Keep only the plugin assembly and its catalog image; meta.json is the Jellyfin local plugin manifest.
find "$OUT" -mindepth 1 ! -name 'Enhancia.Plugin.dll' -delete
cp "$PWD/../branding/enhancia-plugin-banner.png" "$OUT/enhancia-banner.png"

cat > "$OUT/meta.json" <<'JSON'
{
  "category": "General",
  "changelog": "Adds Jellyfin item-page action icon with queue, pause/resume and cancel controls and live processing status, crash-safe optional original-file rename with durable journal/idempotent retries and sidecar/user-data preservation, and URL validation that mirrors the queue proxy.",
  "description": "Delivers rendered media versions and lets you queue, pause, resume or cancel Jellyfin items for Enhancia processing.",
  "guid": "7c4f3e0a-2b8d-4d6c-9c69-1e8a5d2f6b41",
  "imagePath": "enhancia-banner.png",
  "name": "Enhancia",
  "overview": "Stores rendered MKV versions beside existing Jellyfin items with retry-safe idempotency and optional original-file rename, and adds an Enhancia action icon with queue, pause/resume and cancel controls plus live status to movie, TV show and TV episode pages.",
  "owner": "enhancia",
  "targetAbi": "12.4.0.0",
  "version": "1.2.0.0",
  "status": "Active",
  "autoUpdate": false,
  "assemblies": ["Enhancia.Plugin.dll"]
}
JSON
cp "$PWD/../LICENSE" "$OUT/LICENSE"

echo "Plugin ready: $OUT"
echo "Copy this folder into Jellyfin's plugins directory (e.g. /config/plugins/Enhancia) and restart Jellyfin."
