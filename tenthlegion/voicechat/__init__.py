# SPDX-License-Identifier: MIT
"""the wake phrase voice chat: wake word -> spoken request -> the shared Tenth Legion conversation -> a short spoken brief.

Two halves joined by one local socket (protocol.py): channels/voice_channel.py runs inside the Tenth Legion service as an
ordinary chat channel; listener.py runs in the user's login session where the microphone and speakers are. Design,
algorithms and tests are in voicechat/README.md.
"""
