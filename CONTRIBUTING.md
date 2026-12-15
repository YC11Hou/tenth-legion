# Contributing

## 1. Before you start

1. Open an issue first for anything larger than a small fix, so the approach can be agreed.
2. Tenth Legion runs on the author's own machine every day: changes must keep every existing feature working.

## 2. Code

1. Code, comments, docs and commit messages are in English. User-visible strings go into `tenthlegion/web/static/i18n/en/*.json` (and the same key in every other language file), never inline.
2. Comments: at most one line per block of five or more lines; say why, not what.
3. Nothing personal in the code: no names, paths under a home folder, phone numbers, accounts or hosts. Values a user must supply are read from `tenthlegion/config.local.json` and asked in first-run setup (`tenthlegion/core/onboard.py`).
4. Nothing slow on the event loop of the web server or the chat: disk writes, regex sweeps and subprocesses run in an executor.

## 3. Checks

1. `git config core.hooksPath dev/hooks` once per clone: the hook refuses a commit that contains secrets, an identifier from your own `dev/tools/secrets-local.txt`, or a file that does not parse.
2. `python3 tenthlegion/core/i18n.py check` after touching interface text: every language must have every key.
3. The benchmark suite runs on the maintainer's machine against private fixtures and is not part of this repository. Describe in the pull request how you tested the change.

## 4. Commits

One title line (`feat: …`, `fix: …`, `refactor: …`, `docs: …`, `chore: …`), a blank line, then a numbered list with one entry per changed file or change.

## 5. License of contributions

1. You keep the copyright to what you contribute, and you confirm that you have the right to contribute it.
2. By submitting a contribution you grant Yuchen Hou a perpetual, worldwide, irrevocable, royalty-free, transferable license to use, copy, modify, distribute and sublicense it, as part of this project or any work based on it, under any terms, including commercial licenses.
3. Everyone else receives your contribution under the project's [license](LICENSE).
4. Code from a third party is welcome only under a license that allows this; name its source and license in the pull request and add it to [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
