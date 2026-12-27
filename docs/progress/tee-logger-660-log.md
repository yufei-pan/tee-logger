# tee-logger 6.60: its rows as they stood at the release

Moved here word for word from docs/progress.md on 2026-12-27. What came of them: docs/progress-closed.md.

### tee-logger 6.60 (after 6.59)
- **The short forms of long line numbers go** (about 33 lines and an import). With a `fileDescriptorLength` of 8 or 9 a line past 10,000 already shows as base64, which nobody can read; the price is a character or two less of the file name there. State: not started. From: the build and review of 6.59, 2026-12-25, not asked.
- **README, "Upgrading to 6.59":** a sentence that the cleanup's lines on stderr show at a terminal or with `suppressPrintout=False` alone. State: not started. From: the week-53 roll-up's notes, 2026-12-26, not asked.
- **A day's archive that is written in the same cleanup can be replaced by another one:** a claim that a crashed run left (`D.compressing-<pid>`) beside a new folder `D/` (put back by hand, or a clock that repeats a date), and no archive yet: one cleanup archives both, and the second archive takes the place of the first, whose logs are gone. Looked up in the code of 6.59 (2026-12-27, not run); 6.56 too. To weigh: the look for an archive once more just before the last move in `compress_folder`. State: not started. From: a reader's lead, 2026-12-27, not asked.

