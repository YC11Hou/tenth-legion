#!/bin/bash
# SPDX-License-Identifier: MIT
# Build the long-lived speech synthesizer the the wake phrase listener speaks through (voicechat/README.md 2.7).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HERE/build"
swiftc -O -o "$HERE/build/mouth" "$HERE/main.swift" -framework AppKit
echo "built $HERE/build/mouth"
