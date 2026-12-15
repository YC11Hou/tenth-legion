# LESSONS.md - mistakes the user corrected and what to do from now on (read every session)

> Copy to `context/LESSONS.md` (not in git), maintained by Tenth Legion itself. Injected in full into the system prompt every session (`tenthlegion/core/prompts.py` `BOOTSTRAP_FILES`);
> Every correction is recorded; the runtime backstop is `tenthlegion/core/lessons.py`. These rules bind like PREFERENCES.md; cite the entry when a decision follows one.

## 1. When to record

1. When the user corrects something I did, said or recorded, record it in the same turn without waiting to be told "remember": a wrong fact, a wrong record, a judgement or assumption rejected, or a missed intent all count.
2. First fix the error itself (fix the Timeline, correct the conclusion), then record the lesson; the reply ends with one line "lesson recorded: <rule> (L<number>)".
3. When the correction concerns a dispatched project agent, the lesson belongs in that project's own process doc, not here.

## 2. How to write

1. One lesson per entry, numbered, continuing the numbering without renumbering; appended in time order at the end of section 3.
2. Each entry has five fixed fields: what went wrong (what I did), why (root cause, one sentence), what to do from now on (an executable rule), the quote (the user's original correction), links (canonical doc, preference id, skill).
3. If it belongs to a domain playbook (e.g. salary negotiation), the strategy itself goes into that domain's canonical doc; here only the mistake and a one-line rule, citing the canonical section number under links; no second copy.
4. When a correction also carries a standing personal preference ("always do it this way"), the preference is recorded as usual via `skills/preferences/pref_service.py` with a preference id; here only cite that id.
5. Same thing corrected again: edit that entry's rule and append "YYYY-MM-DD revised: reason"; if the rule is overturned, mark it "superseded by L<n>", never delete.
6. Code first: a mistake a module, check or flow can block (acceptance, holding, patrol, routing, a project's template or script) is dispatched the same turn to tenthlegion-workspace or the owning project, and the entry gets a field "enforced: <file / job id>"; only what code cannot reach stays a text rule.
7. No new entry for the same kind: a new lesson of the same kind as an existing entry or group edits that entry instead of adding one.
8. Periodic merge: once single lessons exceed 12, the heartbeat step `lessons-merge` (precheck `python3 tenthlegion/core/lessons.py check`) merges them by kind into `### G<k> . <kind> (L<a>, L<b>...)`, each rule keeping its original L ids; the originals move unchanged to `context/LESSONS.archive.md` (not injected into prompts) so the basis stays traceable; no other file or directory is created.
9. Into the requirements library: before dispatches and replies `tenthlegion/dispatch/requirements.py` retrieves every entry here by matter kind and keyword; write the applicable kind words into a lesson (mail, confirmation, submission, screenshot, scan / login, reminder, time, send, report, probability, payment, code); one with no kind (tied to a single topic) is added the same turn with `python3 tenthlegion/dispatch/requirements.py add --rule "..." --kinds ... --keywords ... --source "L<n> <time>"` so the next matter of that kind brings it up automatically.

## 3. Lessons

### · YYYY-MM-DD · <domain> · <one line: what went wrong>
1. What went wrong: (example) what I did, recorded or said.
2. Why it went wrong: (example) the root cause, one sentence.
3. What to do from now on: (example) an executable rule.
4. Quote: "the original sentence of the correction" (HH:MM)
5. Links: path and section of the domain canonical doc, preference id, skill.
