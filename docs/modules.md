# Your own modules

A module is one folder with a feature of yours: a page in the sidebar, the data it keeps, what the assistant should know about it, work that runs on a timer. Core finds the folder and shows it. You never edit a core file, and an update never touches your folder.

Modules live in `modules/<id>/` inside your data folder (`TENTHLEGION_HOME`, or the program folder when that is not set). `./tenthlegionctl module list` prints where. Besides what ships with the program, only what you put there yourself can be turned on. There is no store.

## 1. A water log in five steps

```bash
./tenthlegionctl module new water-log          # a working blank module; also prints its folder
```

1. Open `module.json` and replace the list `entries` with one of your own:

   ```json
   {
     "name": "Water",
     "icon": "clock",
     "page": "page/index.html",
     "manual": "SKILL.md",
     "permissions": ["data", "manual"],
     "data": {
       "drinks": {
         "fields": [
           {"key": "ml", "label": "Amount in ml", "type": "whole", "min": 1, "required": true},
           {"key": "day", "label": "Day", "type": "date", "required": true}
         ]
       }
     }
   }
   ```

2. `page/index.html` holds the markup, without `<html>` or `<head>`:

   ```html
   <link rel="stylesheet" href="style.css">
   <header class="row"><h2 class="grow" id="total"></h2><button class="btn primary" id="add">Add</button></header>
   <div id="list"></div>
   <script src="page.js"></script>
   ```

3. `page/page.js` draws it. The function given to `module.on` runs at the start and after every change:

   ```js
   const $ = (id) => document.getElementById(id);
   module.on(() => {
     const all = module.lists.drinks, today = all.filter((d) => d.day === module.today);
     $("total").textContent = `${module.number(today.reduce((n, d) => n + d.ml, 0))} ml today`;
     $("list").innerHTML = all.map((d) => `<div class="card row"><span class="grow">${d.ml} ml</span><span class="muted">${module.date(d.day)}</span></div>`).join("");
   });
   $("add").onclick = () => module.form({ title: "Add water", list: "drinks", only: ["ml"], with: { day: module.today } });
   ```

4. In `SKILL.md`, replace `entries text="..."` with `drinks ml=250 day=YYYY-MM-DD`, so the assistant can log a glass when you tell it.
5. Turn it on. The command shows what the module may do and asks:

   ```bash
   ./tenthlegionctl module check water-log        # says what is wrong, if anything
   ./tenthlegionctl module enable water-log
   ```

The page appears in the sidebar under Schedule, after Today and This week, also in pages that are already open. Goals is built the same way and ships with the program, off until you turn it on in Settings > Modules or with `./tenthlegionctl module enable goals`: read it in `tenthlegion/modules/goals/`. It runs from there, so updates reach it. To make your own version, copy that folder to `modules/my-goals/`, change it, and turn that one on instead.

## 2. module.json

Only `name` is required.

| Key | Value |
|---|---|
| `name`, `note`, `version` | Name in the sidebar (up to 30 characters), one sentence for Settings, your own version text |
| `icon` | A name from the built-in icon set. A wrong one makes `check` print them all |
| `entry`, `order` | `plan` (default) or `back`: the sidebar entry it joins. Lower order comes first; Settings can change it |
| `page` | The page, inside the folder `page/` |
| `data` | `{"list": {"fields": [...]}}`, the lists it keeps |
| `setup` | Fields the user answers before the page opens. Nothing is filled in for them |
| `setup_in_page` | `true`: the page opens right away and asks these itself |
| `program` | A `.py` file that works out what the page shows, see section 5 |
| `timeline` | How much of the Timeline it gets: `{"days": 30}`, or `{"since": "start"}` with the key of a date in `setup` |
| `manual` | The file the assistant reads. Start it with `name` and `description`, as in the blank module |
| `steps` | `[{"key": "evening", "run": ["step.py"], "every_hours": 24, "timeout_s": 20}]`, see section 4 |
| `permissions` | What it uses: `data`, `timeline` (read the Timeline), `manual`, `run` (steps and `program`), `network` (for them) |

A field has a `key`, a `label` and a `type`: `text`, `long`, `whole`, `number`, `date`, `choice` or `yesno`. Optional: `hint`, `required`, `min`, `max`, `above`, `options` (`[{"value": "a", "label": "A"}]`), and `when` (`{"field": "other", "is": "a"}`, or a list of values, asks it only then). Core checks every value and says in words what is wrong. Each item also gets an `id` and `at`, the time it was added.

For another language, put `{"English text": "translation"}` in `texts/<language>.json`, for example `texts/zh-CN.json`. It covers the manifest and `module.t("English text")`.

## 3. What a page can use

| | |
|---|---|
| `module.setup`, `.lists`, `.today`, `.now`, `.lang` | The answers and data, as they stand |
| `module.view`, `.timeline` | What the module's program worked out; without a program, the Timeline's rows |
| `module.on(fn)` | Runs `fn` now and after every change |
| `module.add(list, item)`, `.change(list, id, item)`, `.remove(list, id)` | One change |
| `module.write([{op, list, id, item}])` | Several changes, all or none |
| `module.act(name, args)` | One action of the module's program, see section 5 |
| `module.form({title, list, item, only, with})` | The app's own form for an item of a list: `only` the fields to ask, `with` the values to add |
| `module.ask({title, text, fields, button})` | Free questions; the answers, or `null` |
| `module.editSetup()`, `.toast(text)` | The setup form again; a short message |
| `module.t`, `.esc`, `.icon(name)`, `.date(iso)`, `.number(n)` | Text in the user's language, escaping, icons, formats |

Classes that follow the app's look, light and dark: `btn`, `btn primary`, `btn icon`, `card`, `row`, `grow`, `muted`, `small`, `label`, `empty`, `bar`. Colours and sizes are the variables in `tenthlegion/web/static/css/tokens.css`. Escape what users typed: `module.esc(text)`.

The page runs in a sandboxed frame. It has no network, no cookies and no view of the rest of the app; scripts and styles must be files in `page/`. It may hold 2 MB of data.

## 4. Steps on a timer

With `run`, the hourly check starts the program when it is due. It gets the setup and data as JSON on standard input. What it prints is sent to you; nothing printed, nothing sent. To also write data, print as the last line:

```json
{"say": "Two glasses so far.", "ops": [{"op": "add", "list": "drinks", "item": {"ml": 250, "day": "2026-01-31"}}]}
```

It is a process of its own without write access, without your folders and, unless `network` is declared, without the network. It is stopped after `timeout_s` (at most 120) or 64 KB of output. Try it with `./tenthlegionctl module run water-log evening`.

## 5. A program behind the page

With `program`, the numbers are worked out in one place: the page, the assistant and the command line all get the same. The program reads JSON on standard input, the setup, the lists, `today` and, with the permission `timeline`, the rows of your Timeline:

```json
{"setup": {"goal": 2000}, "lists": {"drinks": []}, "today": "2026-01-31", "timeline": [{"day": "2026-01-31", "name": "Morning run", "minutes": 40, "state": "done"}]}
```

1. It prints one JSON object. The page gets it as `module.view`, the assistant as `view` in `module data ID`. It runs again only when something it reads has changed.
2. `module.act("close", {...})` runs it with `action` and `args` added to the input. It answers `{"ops": [...]}`, which are written all or none, or `{"error": "why not"}`. The same from the command line: `./tenthlegionctl module data ID do close key=value`.
3. It runs in the same sandbox as a step, for at most 20 seconds. What goes wrong is said above the page; the data stays as it is.

## 6. Commands

```bash
./tenthlegionctl module list | new ID [NAME] | check [ID] | enable ID [--yes] | disable ID | run ID STEP
./tenthlegionctl module data ID                                  # print setup and data
./tenthlegionctl module data ID add LIST key=value ...           # also: change LIST ITEM key=value, remove LIST ITEM, setup key=value, do ACTION key=value
```

Settings > Modules does the same: on, off, order, what each may do. You can also ask the assistant to make one.

## 7. Good to know

1. Turning a module off keeps its data, also for one that ships with the program; it stays off after an update. The data is in `modules/<id>/data.json` in the state folder.
2. After a change to `module.json`, the manual or a program, the module stops until you have seen its permissions and turned it on again. Changes inside `page/` take effect on the next opening.
3. A broken module only breaks itself. Settings shows the reason.
4. A script that fails while it loads is reported as "Script error." without the text; open the page in a desktop browser to see it in the console. An endless loop in a page can freeze the app window. After a restart that page stays closed until you choose to open it.
5. The manual is read by the assistant as instructions. Turn on only modules whose manual you have read.
