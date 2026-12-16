#!/bin/bash
# SPDX-License-Identifier: MIT
# Build the echo-cancelling audio helper the Doubao realtime listener speaks and listens through (voicechat/README.md 2.8).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HERE/build"
swiftc -O -o "$HERE/build/aec" "$HERE/main.swift" -framework AVFoundation
echo "built $HERE/build/aec"
