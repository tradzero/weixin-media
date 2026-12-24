#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
out="${1:?supply an absolute path to an empty build folder}"
case "$out" in /*) ;; *) echo '请使用绝对路径'; exit 2;; esac
bundle="$out/微信媒体助手.app"
test ! -e "$bundle"
mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources"
cat > "$bundle/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
<key>CFBundleIdentifier</key><string>local.weixin-media.notifications</string>
<key>CFBundleName</key><string>微信媒体助手</string>
<key>CFBundleDisplayName</key><string>微信媒体助手</string>
<key>CFBundleExecutable</key><string>Notify</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
<key>NSHighResolutionCapable</key><true/>
<key>CFBundleVersion</key><string>1</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>LSMinimumSystemVersion</key><string>13.0</string>
</dict></plist>
PLIST
xcrun swiftc -swift-version 5 -target "$(uname -m)-apple-macosx13.0" -module-cache-path "$out/modules" -O Notify.swift -o "$bundle/Contents/MacOS/Notify"
/usr/bin/codesign --force --sign - --timestamp=none "$bundle"
/usr/bin/codesign --verify --strict "$bundle"
