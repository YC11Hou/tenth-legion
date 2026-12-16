# Third-party notices

Tenth Legion itself is licensed under the [MIT License](LICENSE). The components below are the work of others and keep their own copyright and license.

## 1. Included in this repository

| Component | Where | License | Copyright |
|---|---|---|---|
| [xterm.js](https://github.com/xtermjs/xterm.js) and its unicode11 addon | `tenthlegion/web/static/vendor/xterm/` | MIT | The xterm.js authors; SourceLair Private Company; Christopher Jeffrey |
| [Lucide](https://lucide.dev) icon shapes, drawn inline in the page | `tenthlegion/web/static/index.html`, `tenthlegion/web/static/js/` | ISC; parts MIT (Feather) | Lucide Contributors; Cole Bemis |
| [Simple Icons](https://simpleicons.org): the Discord and Telegram glyphs, trademarks of their owners | `docs/team-*.svg`, `docs/screenshots/cover.png` | CC0 1.0 | Simple Icons Collaborators |

## 2. Installed on your Mac by setup, not included here

| Component | Installed by | License |
|---|---|---|
| [discord.py](https://github.com/Rapptz/discord.py) and [aiohttp](https://github.com/aio-libs/aiohttp) | `./tenthlegionctl deps` | MIT; Apache-2.0 |
| [py_webauthn](https://github.com/duo-labs/py_webauthn) and [cryptography](https://github.com/pyca/cryptography) | `./tenthlegionctl deps` | BSD-3-Clause; Apache-2.0 or BSD-3-Clause |
| [openWakeWord](https://github.com/dscripka/openWakeWord), code and pretrained models | `./tenthlegionctl voice deps` | Apache-2.0; models CC BY-NC-SA 4.0 |
| [Silero VAD](https://github.com/snakers4/silero-vad), shipped with openWakeWord | `./tenthlegionctl voice deps` | MIT |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime), [NumPy](https://numpy.org), [SciPy](https://scipy.org), [scikit-learn](https://scikit-learn.org), [python-sounddevice](https://github.com/spatialaudio/python-sounddevice), [tqdm](https://github.com/tqdm/tqdm), [Requests](https://github.com/psf/requests) | `./tenthlegionctl voice deps` | MIT; BSD-3-Clause; BSD-3-Clause; BSD-3-Clause; MIT; MPL-2.0 and MIT; Apache-2.0 |

The pretrained openWakeWord models are under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/), which does not allow commercial use. They are not in this repository: they are downloaded only when you run `./tenthlegionctl voice deps` yourself. For commercial use, replace them with a wake-word model whose license allows it, or do not install the voice wake word; the chat and the agents do not need it.

Claude Code, which runs the chat and the agents, is a separate product with its own terms and is not distributed here.

## 3. License texts

### 3.1 xterm.js

```
Copyright (c) 2017-2019, The xterm.js authors (https://github.com/xtermjs/xterm.js)
Copyright (c) 2014-2016, SourceLair Private Company (https://www.sourcelair.com)
Copyright (c) 2012-2013, Christopher Jeffrey (https://github.com/chjj/)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

### 3.2 Lucide

```
ISC License

Copyright (c) 2026 Lucide Icons and Contributors

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

---

The following Lucide icons are derived from the Feather project:

airplay, alert-circle, alert-octagon, alert-triangle, aperture, arrow-down-circle, arrow-down-left, arrow-down-right, arrow-down, arrow-left-circle, arrow-left, arrow-right-circle, arrow-right, arrow-up-circle, arrow-up-left, arrow-up-right, arrow-up, at-sign, calendar, cast, check, chevron-down, chevron-left, chevron-right, chevron-up, chevrons-down, chevrons-left, chevrons-right, chevrons-up, circle, clipboard, clock, code, columns, command, compass, corner-down-left, corner-down-right, corner-left-down, corner-left-up, corner-right-down, corner-right-up, corner-up-left, corner-up-right, crosshair, database, divide-circle, divide-square, dollar-sign, download, external-link, feather, frown, hash, headphones, help-circle, info, italic, key, layout, life-buoy, link-2, link, loader, lock, log-in, log-out, maximize, meh, minimize, minimize-2, minus-circle, minus-square, minus, monitor, moon, more-horizontal, more-vertical, move, music, navigation-2, navigation, octagon, pause-circle, percent, plus-circle, plus-square, plus, power, radio, rss, search, server, share, shopping-bag, sidebar, smartphone, smile, square, table-2, tablet, target, terminal, trash-2, trash, triangle, tv, type, upload, x-circle, x-octagon, x-square, x, zoom-in, zoom-out

The MIT License (MIT) (for the icons listed above)

Copyright (c) 2013-present Cole Bemis

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
