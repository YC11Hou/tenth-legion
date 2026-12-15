# Security

## 1. Reporting a vulnerability

Please report security problems privately through GitHub's "Report a vulnerability" (Security tab) rather than in a public issue. Include what you found, how to reproduce it and the impact you expect.

## 2. Scope

1. The web server and its passkey login (`tenthlegion/web/server.py`, `tenthlegion/web/auth.py`).
2. The link connector and relay between the apps and the Mac (`tenthlegion/link/`).
3. The hooks that gate outward actions and process signals (`tenthlegion/dispatch/`).

## 3. Design notes

1. The web page binds to the local machine; remote access goes through your own relay, with one certificate per paired device and per-device revocation.
2. Secrets live only in git-ignored local files; the pre-commit hook scans for secret patterns and for the identifiers listed in your own local list.
