#!/usr/bin/env bash
# Build an ad-hoc signed, menu-only app from a clean reviewed revision. No install.
set -euo pipefail

if [[ $# -gt 1 || ${1:-} == --* ]]; then
  printf 'Usage: %s [OUTPUT_DIRECTORY]\n' "$0" >&2
  exit 2
fi
if [[ $(uname -s) != Darwin ]]; then
  printf 'This build requires macOS and the Swift/Xcode command-line tools.\n' >&2
  exit 1
fi
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
revision=$(git -C "$root" rev-parse HEAD)
architecture=$(uname -m)
case "$architecture" in
  arm64|x86_64) ;;
  *) printf 'Unsupported build architecture.\n' >&2; exit 1 ;;
esac
if [[ -n $(git -C "$root" status --porcelain --untracked-files=normal -- macos scripts/build-macos-app.sh) ]]; then
  printf 'Commit or discard app/build changes before creating a revision-labelled archive.\n' >&2
  exit 1
fi
output=${1:-"$root/macos/dist"}
mkdir -p -- "$output"
output=$(cd -- "$output" && pwd)
staging=$(mktemp -d "${TMPDIR:-/tmp}/workmux-menu-build.XXXXXX")
archive="$output/WorkmuxMenu-$revision-$architecture.zip"
pending="$archive.pending.$$"
trap 'rm -rf -- "$staging"; rm -f -- "$pending"' EXIT

swift build --package-path "$root/macos" --configuration release --arch "$architecture" --product WorkmuxMenu
binary_directory=$(swift build --package-path "$root/macos" --configuration release --arch "$architecture" --show-bin-path)
app="$staging/WorkmuxMenu.app"
mkdir -p -- "$app/Contents/MacOS" "$app/Contents/Resources"
cp -- "$binary_directory/WorkmuxMenu" "$app/Contents/MacOS/WorkmuxMenu"
chmod 755 "$app/Contents/MacOS/WorkmuxMenu"
cp -- "$root/macos/Resources/Info.plist" "$app/Contents/Info.plist"
cp -- "$root/macos/Resources/Lucide-ISC.txt" "$app/Contents/Resources/"
/usr/libexec/PlistBuddy -c "Set :WorkmuxRevision $revision" "$app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :WorkmuxArchitecture $architecture" "$app/Contents/Info.plist"
/usr/bin/plutil -lint "$app/Contents/Info.plist"
# The linker's executable-only signature doesn't cover the assembled bundle.
# Seal the final plist and resources without a certificate or timestamp service.
/usr/bin/codesign --force --sign - --timestamp=none "$app"
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$pending"

# Test the deliverable after extraction, not just the staging directory.
unpacked="$staging/unpacked"
/usr/bin/ditto -x -k "$pending" "$unpacked"
extracted="$unpacked/WorkmuxMenu.app"
/usr/bin/codesign --verify --deep --strict --verbose=2 "$extracted"
plist="$extracted/Contents/Info.plist"
executable="$extracted/Contents/MacOS/WorkmuxMenu"
/usr/bin/plutil -lint "$plist"
cmp "$root/macos/Resources/Lucide-ISC.txt" "$extracted/Contents/Resources/Lucide-ISC.txt"
test -x "$executable"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$plist")" = WorkmuxMenu
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundlePackageType' "$plist")" = APPL
test "$(/usr/libexec/PlistBuddy -c 'Print :LSUIElement' "$plist")" = true
test "$(/usr/libexec/PlistBuddy -c 'Print :LSMinimumSystemVersion' "$plist")" = 13.0
test "$(/usr/libexec/PlistBuddy -c 'Print :WorkmuxRevision' "$plist")" = "$revision"
test "$(/usr/libexec/PlistBuddy -c 'Print :WorkmuxArchitecture' "$plist")" = "$architecture"
/usr/bin/lipo "$executable" -verify_arch "$architecture"
mv -f -- "$pending" "$archive"
printf 'Built and verified: %s\n' "$archive"
if [[ -n ${GITHUB_OUTPUT:-} ]]; then
  printf 'archive=%s\nartifact_name=WorkmuxMenu-%s-%s\n' "$archive" "$revision" "$architecture" >> "$GITHUB_OUTPUT"
fi
