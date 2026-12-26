# tee-logger: progress

Open work lives here and nowhere else (RULES, "Long work: the progress file"). Edit rows in place, in the commit that changes the work.

State at 2026-12-25: v6.59 is the latest release.

## Goal
- 2026-11-05, for every cas tool: "we improve the cas scripts iteratively. feel free to add scope / tasks if when doing some work, you noticed some other thing that can be improved with cas scripts." (the user; no goal for this repo alone is written in the repo)

## Open work

### Full gate passed, waiting for a cas-toolbox roll-up to pin it
- **6.54's full gate.** State: passed 2026-12-23 at first runs, no RERUN or FAILED line. Main's CI for its push (run 51518684110) is green in all five jobs at the first attempt. The Mac on 3.11 and on 3.9.6: 354 passed each; CentOS 7 (kernel 3.10.0-1160.119.1, Python 3.11): 369. The released package beside 6.53 on the Mac, CentOS 7, Python 3.14 and 3.6: 2,000 lines a process, one and four at once, in a plain log and every compressed kind, each line once and in order, the same bytes uncompressed; old day folders archived and deleted alike; a forced Ctrl-C or SIGTERM ends the program in all 8 cases on all four, where 6.53 went on in all 8; the upgrade with pip, and simple-iotest with it. The row closes when a roll-up pins 6.54.
- **6.55's full gate.** State: begun 2026-12-24, the day of its release. Done, at first runs: master's CI for its push (run 51666150100), green in all five jobs at the first attempt; the Mac, 417 passed with `xz` and 401 without, on 3.11 and 3.9.6. Not carried on: 6.56 came the same day and is gated in its place.
- **6.56's full gate.** State: passed 2026-12-24 at first runs, no RERUN or FAILED line. Released the same day (chief's OK, C1270); master's CI for its push (run 51686991862) is green in all five jobs at the first attempt; the Mac: 419 passed with `xz` and 403 without, on 3.11 and 3.9.6; the EL7 VM on 3.11: 421. The released package beside 6.54 on the Mac, CentOS 7, Python 3.14 and 3.6: 2,000 lines a process, one and four at once, plain and every compressed kind, each line once and in order; old folders archived and deleted alike, the archives read by `tar`, `tarfile` and `lzma`; without `log_dir_mode` the same modes; five logs archived and one unpacked beside them: five are left (6.54: one); the upgrade from PyPI; simple-iotest's own tests (605) beside 6.55. A roll-up may pin 6.56.
- **6.57's full gate.** State: passed 2026-12-25 at first runs, no RERUN or FAILED line. Released 2026-12-24; master's CI for its push (run 51722810961) is green in all five jobs at the first attempt; the Mac: 439 passed with `xz` and 434 without, on 3.11 and 3.9.6; CentOS 7 on 3.11: 441 as a user and as root. The released package beside 6.54 and 6.56 on the Mac, CentOS 7, Python 3.14 and 3.6: 2,000 lines a process, one and four at once, each once and in order; two and four programs of one name started at the same moment, 50 rounds: one folder each time; the modes of folders, logs and archives as before; a day of 60 MB takes longer to archive, as README says (72 s against 28 with a newer `xz`, on a busy host); the upgrade from PyPI; simple-iotest's own tests (605). The week-53 roll-up pins 6.57.
- **6.58's full gate.** State: passed 2026-12-25 at first runs, no RERUN or FAILED line. Released the same day; master's CI for its push (run 51808035323) is green in all five jobs at the first attempt; the Mac: 478 and 485 passed on 3.11 and 3.9.6; CentOS 7 on 3.11: 505 as a user and 521 as root; simple-iotest's own tests (605). The released package beside 6.57 on CentOS 7 (3.11 and 3.6.8) and on Python 3.14 and 3.6 in containers, with `xz` and without: 2,000 lines a process, each once and in order; 50 of 50 racing starts give one folder; a day of 60 MB takes about 110 MB of memory in both; archives are closed as their logs are, as "Upgrading to 6.58" says, line by line; two clean-ups at once no longer end one of them (6.57: 1 of 40). The upgrade from PyPI on Linux: the files equal the tag. The week-53 roll-up pins 6.58.
- **6.59's full gate.** State: passed 2026-12-26 at first runs, no RERUN or FAILED line. Released 2026-12-25 (chief's OK, C1467). Before the release, on its code: the suites on 3.14, 3.11, 3.9 and 3.6; CentOS 7 on 3.11 (600 passed as a user, 615 as root) and on 3.6.8 (560); the Mac on 3.11 and 3.9.6 (573 each, 580 with `xz`); beside 6.58 on CentOS 7: 2,000 lines a process, one and four at once, plain and in every compressed kind, each once and in order. Master's CI for its push (run 51918700842) is green in all five jobs at the first attempt. The upgrade from PyPI on CentOS 7 and on Python 3.14: the files equal the tag; simple-iotest's own tests with it: 781. The week-53 roll-up pins 6.59 (chief, 2026-12-25).

### tee-logger 6.60 (after 6.59)
- **The short forms of long line numbers go** (about 33 lines and an import). With a `fileDescriptorLength` of 8 or 9 a line past 10,000 already shows as base64, which nobody can read; the price is a character or two less of the file name there. State: not started. From: the build and review of 6.59, 2026-12-25, not asked.
- **README, "Upgrading to 6.59":** a sentence that the cleanup's lines on stderr show at a terminal or with `suppressPrintout=False` alone. State: not started. From: the week-53 roll-up's notes, 2026-12-26, not asked.

### Standing rows
- **Deferred work** is in `docs/limitations.md` (entries of kind "deferred"); each names when it is revisited.

## Standing decisions
The user's rulings on how the cas repos are worked, one line each; a line changes only on the user's word. The cas monorepo's CLAUDE.md holds the same list, with how to reach the test machines.
- Deferrals (2026-11-05): "please do not ask me about features you think should defer to next version anymore. instead, note them down and after getting the current version done, start the next version right away. only ask me to approve things that are going into limitations that we do not have plans to fix it any time soon."
- The release gate (2026-11-09): "releasing a new version gate is only if it does not make an existing issue worse. even if the fix does not completely resolve the problem, if it makes the result more tolerable, we shall not gate it for release because there are still issues."
- Review before upload (2026-10-18): "commit and push is fine but when packaging, please follow the rule that need a code review before uvpack / upload to pypi".
- A test that passed only on a rerun (2026-11-06, "Green with a warning (Recommended)"): CI stays green with a warning, and "Before any upload, every such test still needs a written cause either way."
- Release pushes (2026-11-10, "Release OK covers it (Recommended)"): an OK for a release covers its push of main, the version tag and the GitHub release.
- Tests (2026-11-12, "Core per release, full at roll-up (Recommended)"): CI's own command on Python 3.14 and 3.11 in Docker before each release; the full gate (every Python in CI, macOS, EL7 on Python 3.11) before a Monday roll-up pin moves.
- CentOS 7 (2026-11-04): "for centos 7, which is already EOL, we only target all the last packages released for it. this also includes EPEL which is also in archive right now."
- EL8 (2026-11-05): "yes rocky 8 it is. let's also only test on them when you think test on real kernel is needed."
- macOS (2026-11-11): tests run on the user's own always-on Mac, as a standard user made for them, never with sudo.
- Issue comments (2026-12-03, the user's pick in chief's dialog, "Yes, on these repos (Recommended)", whose text read "cas comments on and closes issues on your own cas repos: findings and fix versions only, no private detail. If auto mode refuses a comment, it still comes to you."): the main session comments on and closes issues here itself; a refused comment is not retried.

## Questions waiting for the user
- Decided and answered questions, and the Calls to confirm of 6.50, 6.52, 6.55 and 6.56, are in docs/progress/questions-decided.md (moved there word for word on 2026-12-24). QL2 to QL4 of 6.59 were decided on 2026-12-25 (C1461 to C1463). None is open.
- **Calls to confirm from 6.59 (released 2026-12-25; no answer needed unless you would reverse one):**
  - (1) A logger handed to a worker process that is started with `spawn` or `forkserver` (Linux's default from Python 3.14 on) logs to its parent's file. If a program of yours sends its workers' records to the parent by a handler of its own on the logger of that `programName`, take it out, or they are in the log twice.
  - (2) `'ERROR'`, `'warn'`, `'fatal'`, `logging.ERROR` and `40` count as the level they name, where they were logged as INFO. What searches your logs for errors will find more.
  - (3) Nothing is deleted while today's is the only day of the last `deleteLogAfterYears` years (400 days at least): one start under a clock that is years ahead took all of a program's logs before. A program that runs less often than that keeps its old logs until you delete them. A negative limit means never.
  - (4) The private folder under the system temp folder, where a program logs that cannot write in its log folder, is closed to other users: a mend that nobody asked for by name.
  - (5) Decided by chief, not by you: three known limitations. Two hosts that append to one log on NFS can write over each other's lines (C1461; to undo: "the host's name in the file name of every compressed log"); from the second day under a wrong clock old logs go (C1462; to undo: "the age by the files' own times as well"); a forked pool keeps the log that was open when it was made (C1463; to undo: "a forked worker opens the log of the logger it is handed").
  - (6) The cleanup's lines go to stderr, as README said, no longer to stdout.
  - (7) Timed on the build, not again after the reviews' mends, which touch the end of a program and how a log is opened, not a logged line: a line costs what it did in 6.58, a table and a start beside many days less.
  - (8) Reviews with fewer readers than the rule asks: one outside second opinion was out (its plan's limit).
  - (9) Agents' rule slips, nothing in the repo or on a machine affected: foreground waits, `sed -i` on their own files, `python3` on the host to read a page's JSON.
- **Calls to confirm from 6.58 (released 2026-12-25; no answer needed unless you would reverse one):**
  - (1) A security mend that nobody asked for by name: it came from the reviews of 6.57. An archive that is there keeps its mode: `chmod 600` one that holds a log or folder you had closed to some users of the machine (`tar -tvf` shows the modes they had).
  - (2) An archive can now be closed to a group that could read the logs, where the logs' groups or modes differ from what new files in the log folder get; and an archive that root makes of one user's day belongs to that user. README's "Upgrading to 6.58" says when and what to do.
  - (3) Decided by chief, not by you: three known limitations. A log folder that others can write in is not safe from them (C1345; to undo: "tee-logger must be safe in a log folder that other users can write in"); an ACL can leave an archive more open, or more closed, than its logs (C1346; to undo: "an archive must follow every kind of ACL of its logs"); users and groups that the system shows as one `nobody` count as one (C1350; to undo: "close an archive whenever its logs' owners read as nobody").
  - (4) A systemd unit with `SystemCallFilter=~@privileged` or `~@chown`, where a day's logs or folders have another owner or group than the program's new files, needs `SystemCallErrorNumber=EPERM` too: 6.58 may try to give the archive to them, and the unit would end the program.
  - (5) An entry of docs/limitations.md that you had approved ("Drop it (Recommended)") is gone, as 6.58 mends what it accepted.
  - (6) A large day stays on one core, as in 6.57: real logs of 500 MB take 10 seconds to 2 minutes; `xz` on every core would cost memory or disk space.
  - (7) As root without the right to change owners (CAP_CHOWN) those tests are skipped, not failed.
  - (8) Reviews with fewer readers than the rule asks: one outside second opinion was out (its plan's limit).
  - (9) Agents' rule slips, nothing in the repo or on a machine affected: a pointless `cp -n` that named device nodes (checked at once: unchanged), foreground waits, `$(` inside double quotes.
- **Calls to confirm from 6.57 (released 2026-12-24; no answer needed unless you would reverse one):**
  - (1) A security mend that nobody asked for by name: it came from the reviews of 6.55 and 6.56. Where other users can write in a log folder of yours, in a folder in it or in the one that holds it, upgrade at once and `chmod 700` the log folder, in a folder that others cannot write in; the upgrade alone does not make such a place safe. README and the notes say so.
  - (2) Archives are made in the program itself, with Python's `tarfile` and `lzma`, no longer with the system's `tar` and `xz`. The price: one core, about 110 MB of memory, and a large day takes longer where `xz` is 5.6 or later (500 MB: 203 seconds, not 25, on 32 cores). CentOS 7's `xz` uses one core anyway. Chief accepted the price for this release (C1279).
  - (3) A day's folder that is a link gets no new log: the logger then logs where it logs when it cannot write in a folder. The log folder itself may still be a link.
  - (4) A log that is written to while a cleanup reads it puts its day back for a later cleanup, with a line on stderr.
  - (5) Pipes and devices in a day's folder are left out of its archive.
  - (6) Reviews with fewer readers than the rule asks: two outside second opinions were out (their plans' limits); the third found one small true thing.
  - (7) Agents' rule slips, nothing in the repo or on a machine affected: foreground waits, `$(` inside double quotes.
## Closed
- Closed rows, one line each, newest first: docs/progress-closed.md.
