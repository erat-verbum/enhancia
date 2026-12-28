# Enhancia branding

The Enhancia mark is a wand with three magic sparkles. Keep the geometry below in sync wherever
the mark is embedded inline.

| File | Purpose |
| --- | --- |
| `enhancia-logo.svg` | Primary full-colour mark on a transparent background |
| `enhancia-icon.svg` | App icon / favicon tile (blue rounded square with a white mark) |
| `enhancia-mark.svg` | Monochrome `currentColor` mark for inline UI (sidebar, Jellyfin panel/action button) |
| `enhancia-plugin-banner.svg` / `.png` | 16:9 Jellyfin Plugins card banner (copied into the plugin folder as `enhancia-banner.png` by `jellyfin-plugin/build.sh` and referenced by `imagePath` in `meta.json`) |

Inline copies live in `frontend/src/lib/components/Icon.svelte` and
`jellyfin-plugin/Enhancia.Plugin/Web/enhancia.js`; `frontend/public/enhancia-icon.svg` is the favicon
copy of `enhancia-icon.svg`. The Jellyfin plugin configuration page embeds the same mark inline.
