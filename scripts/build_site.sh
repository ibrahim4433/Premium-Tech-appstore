#!/usr/bin/env bash
set -euo pipefail

# Stage ONLY public web assets into an isolated output directory (default: dist).
# Excludes scripts/, worker/, streamer/, tests/, README.md, LICENSE, offset.txt, pending_app.json (F-07).
OUT_DIR="${1:-dist}"

rm -rf "${OUT_DIR}"
mkdir -p "${OUT_DIR}"

PUBLIC_FILES=(
  "index.html"
  "apps.json"
  "banners.json"
  "manifest.json"
  "sw.js"
  "favicon.ico"
  "robots.txt"
  "sitemap.xml"
  "CNAME"
  "_headers"
)

for f in "${PUBLIC_FILES[@]}"; do
  if [ -f "${f}" ]; then
    cp "${f}" "${OUT_DIR}/${f}"
  fi
done

PUBLIC_DIRS=(
  "css"
  "js"
  "assets"
  ".well-known"
)

for d in "${PUBLIC_DIRS[@]}"; do
  if [ -d "${d}" ]; then
    cp -R "${d}" "${OUT_DIR}/${d}"
  fi
done

# Prevent Jekyll from stripping dotfiles like .well-known/security.txt on GitHub Pages
touch "${OUT_DIR}/.nojekyll"

echo "Staged clean public storefront into ${OUT_DIR}/"
