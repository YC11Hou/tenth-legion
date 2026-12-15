# HEARTBEAT.md: the regular check

Run by the service every hour outside quiet hours. Do the steps, then write one report. Reading this file is not the task.

## Step 1: Quiet hours

If `python3 tenthlegion/core/localtz.py now` shows an hour inside `heartbeat.quiet_hours` of `tenthlegion/config.local.json`, reply `HEARTBEAT_OK` and stop.

## Step 2: What came in

1. `python3 tenthlegion/tools/hb_doctor.py`: probes every channel and connector and repairs what it safely can.
2. Follow `skills/daily-check/SKILL.md`: new mail, new messages, reminders that are due. Everything is read-only.
3. Skip what was already pushed to the chat; the prompt lists it.

## Step 3: What is ahead

1. Reminders due today or tomorrow.
2. Today's plan from the time log, when the user keeps one (`python3 skills/timeline/tl_ops.py check`).

## Step 4: What Tenth Legion did by itself

Run `python3 tenthlegion/initiative/initiative.py report` and put its output, if any, unchanged at the end of the report.

## Step 5: The report

1. First line: the one thing that matters most now. On the first report of the day, start with what today needs.
2. Then at most five numbered lines: what it is, the deadline in the user's time zone, the next step.
3. Say plainly when something could not be checked, and what was tried.
4. Nothing new: one line saying so.
