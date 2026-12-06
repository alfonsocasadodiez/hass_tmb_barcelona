#!/bin/sh
# Renders the integration's brand PNGs from brand/logo.svg (macOS sips).
# Home Assistant 2026.12+ shows them for custom integrations (Settings → Devices & services).
set -eu
dir="$(cd "$(dirname "$0")/../custom_components/tmb_barcelona/brand" && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
for size in 256 512; do
  name=icon.png; [ "$size" = 512 ] && name=icon@2x.png
  sips -s format png -Z "$size" "$dir/logo.svg" --out "$tmp/fit.png" >/dev/null
  sips -p "$size" "$size" "$tmp/fit.png" --out "$dir/$name" >/dev/null   # transparent padding to a square
done
sips -s format png --resampleHeight 128 "$dir/logo.svg" --out "$dir/logo.png" >/dev/null
sips -s format png --resampleHeight 256 "$dir/logo.svg" --out "$dir/logo@2x.png" >/dev/null
echo "Rendered $(ls "$dir"/*.png | wc -l | tr -d ' ') PNGs in $dir"
