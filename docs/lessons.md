# Lessons

What this project's past changes taught us. Read all of this before changing an API, a format or an
agreed behaviour here. For the full story of a line, find the entry with the same date and name in
`lessons-full.md`.

When one has to change, add the full entry to `lessons-full.md` and one line here, newest last, in the
same commit as the change. Never merge lines to save space; before this file passes 80 KB (what one
Claude Code read returns, measured 2026-11-15), ask the user.

- **2026-10-29 tee-logger: Compressed log handlers**: anything appended to a shared file must be self-contained per write; expose the configuration (a backend name), not the classes behind it.
- **2026-11-25 tee-logger: Byte order marks**: what an encoding writes once per text (a byte order mark) belongs to the file: encode each record without it and write it where the file is empty; in a compressed file only in the first member, as readers join the members into one text.
- **2026-11-25 tee-logger: An unknown encoding**: check a setting where it is given, before the steps that use it, so a fallback meant for a step's own failure never runs for one no retry of the step can fix: report it once and go on with the default; an attribute a caller reads back holds the value in use, not the text given.
- **2026-12-03 tee-logger: Warnings written at once**: a rule that writes at once per event pays a whole write per event; where a write has a fixed cost, bound the writes made at once by time (the first event of an interval in which none was written at once, the rest with the next batch) and promise the evidence that keeps, not every event; first count the normal ends that skip exit hooks, keep writing each event at once in the processes you can tell may end that way, and say which you cannot tell.
- **2026-12-24 tee-logger: The mode of the log folders**: a folder's mode guards only what stays in it: a step that puts its content elsewhere (an archive beside it) takes the same setting, and changes nothing for a program that did not set it; and a setting that closes something goes on with the closed value when the one given is refused, not with the default.
- **2026-12-24 tee-logger: A folder beside its archive**: before a result replaces what has its name, ask what made the one that is there: only another try at the same input may replace it (one log unpacked beside its day's archive was archived over it, and the day's other logs were gone).
- **2026-12-24 tee-logger: A cleanup in open folders**: a check of a path holds for its moment only: where others can write, open each folder in the one above it and work in what is open; that removes the guards instead of adding one for each name. Then name what is written there after its writer: a folder held open stays good after another process took it over, where its path would have failed. And a call in a folder held open is not the same call as by path on every system: try each with several processes at once.
- **2026-12-24 tee-logger: Archives made in the program**: a child's exit code is no proof that its result is whole (a program that ignores SIGCHLD reads 0 for every child, and a killed one says nothing): ask the result too, by what its writer puts last.
