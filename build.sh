#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

python3 bundle_tools.py

BIN="$(mktemp)"
trap 'rm -f "$BIN"' EXIT
swiftc -O -target arm64-apple-macosx13.0 -o "$BIN" AudioBoost.swift

build_one() {
  local app="$1"
  local ident="$2"
  local display="$3"
  rm -rf "$app"
  mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
  cp "$BIN" "$app/Contents/MacOS/AudioBoost"
  cp engine.py "$app/Contents/Resources/engine.py"
  cp -R vendor/tools/bin vendor/tools/lib vendor/tools/python "$app/Contents/Resources/"
  find "$app" -name '__pycache__' -type d -prune -exec rm -rf {} +
  find "$app" -name '*.pyc' -delete
  cp Info.plist "$app/Contents/Info.plist"
  plutil -replace CFBundleIdentifier -string "$ident" "$app/Contents/Info.plist"
  plutil -replace CFBundleName -string "$display" "$app/Contents/Info.plist"
  plutil -replace CFBundleDisplayName -string "$display" "$app/Contents/Info.plist"
  xattr -cr "$app"
  codesign -s - --force --deep "$app"
  echo "Built $app"
}

build_one "AudioBoost.app" "local.audioboost" "AudioBoost"
build_one "AudioBoost Compress.app" "local.audioboost.compress" "AudioBoost Compress"
