# tee-logger: progress

Open work lives here and nowhere else (RULES, "Long work: the progress file"). Edit rows in place, in the commit that changes the work.

State at 2026-12-25: v6.59 is the latest release.

## Goal
- 2026-11-05, for every cas tool: "we improve the cas scripts iteratively. feel free to add scope / tasks if when doing some work, you noticed some other thing that can be improved with cas scripts." (the user; no goal for this repo alone is written in the repo)

## Open work

### Full gate passed, waiting for a cas-toolbox roll-up to pin it
- **6.60's full gate.** State: passed 2026-12-27, the day of its release. Done before it, the suites on a tmpfs on 3.14 (642 passed), 3.11 (612) and 3.6 (572), as root on 3.14 (657) and 3.6 (587), and the Mac on 3.11 and 3.9.6 (591 each with `xz`, 583 without), none failed; an archive gets its name by the hard link there; some 2,100 kills and 1,519 pairs of cleanups by the review, no log lost. The first runs were on F2FS, where four tests fail (a folder that is moved gets a new time there; two of them fail with 6.59 too): the tests' own. Master's CI for its push (run 52184964919): green in all its jobs at the first attempt, no test run again. CentOS 7, none failed: 611 passed as a user and 626 as root on 3.11, 571 on 3.6.8. The upgrade from PyPI passed on 3.14, 3.11, 3.6, CentOS 7 and, with three installers on both Pythons, the Mac: the installed file is the tag's, an uninstall leaves nothing. simple-iotest 3.74.0 beside it works as before. A roll-up may pin it (not the week-53 one, which pins 6.59).

### tee-logger 6.61 (after 6.60)
- **Two findings of a later reading of 6.60** (2026-12-27, not asked): the first goes in before everything else here; what they are is told with the release. State: built on feat/661 (1f0b990) 2026-12-28, not reviewed yet; its suites passed on 3.14 and 3.11 as a user and on 3.14 and 3.6 as root. Left: the review, a run on the Mac, the version, the release.
- **A record without a line number or a file name** (`logging.LogRecord(..., None, None, ...)`, built by a program itself and handed to our logger) raises a `TypeError` in that program; 6.59 the same (run on both). A sketch: `record.filename or '?'`, `record.lineno or 0`. State: built on feat/661 (1f0b990) 2026-12-28 (it shows `?` for either), not reviewed yet. From: the review of 6.60, 2026-12-27, not asked.
- **What could go** (proposed by the build of 6.60): README's upgrade notes for 6.56 and older into a file of their own (about 17 of its 43 KB); three benchmark scripts that no document names; `bcolors.HEADER`, `BOLD`, `UNDERLINE` and the unused `delay` argument of `BinFileHandler`, which are public. State: not started, to be weighed.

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
- Decided and answered questions, and the Calls to confirm of 6.50, 6.52, 6.55 and 6.56, are in docs/progress/questions-decided.md (moved there word for word on 2026-12-24). QL2 to QL4 of 6.59 were decided on 2026-12-25 (C1461 to C1463). QL5 is open.
- **QL5 (2026-12-28, for 6.61): a program under gevent stands still while a day is compressed.** With gevent's patched threads (`monkey.patch_all()`) the cleanup's archive holds the whole event loop: on a day of 100 MB 103 seconds with 6.60, on a busy machine, where 6.56 held it 0.1 second at most (run on both; 6.57 and later make the archive in the program itself). Nobody asked for gevent support, and no such program is known. Options: (a, recommended) a known limitation, with the sentence that 6.61's README has: set `compressLogAfterMonths=0` there and compress from a program without the patch; looked at again when someone runs it under gevent; (b) let the loop run between the pieces of an archive: a few lines, not tried yet. Nothing waits on it: 6.61 goes out with the README sentence either way.
- **Calls to confirm from 6.60 (released 2026-12-27; no answer needed unless you would reverse one):**
  - (1) Did a cleanup of yours ever lose a day? If a program was killed while it archived one, and a folder of that day was there again (put back by hand, or a clock that repeated the date), 6.59 and older archived both under one name and kept the second. The notes say how to look.
  - (2) `compress_folder()` is public and no longer replaces an archive: a day whose archive is there and differs stays as a folder beside it, also where that archive is empty or cut. Nobody asked for that; it is the price of never replacing one.
  - (3) With a `fileDescriptorLength` of 13 or less a long line number is shown whole and the file name gets shorter, where a line past 10,000 was three or four letters that nobody could read.
  - (4) On F2FS four of its tests fail: a folder that is moved gets a new time there. Two of them fail with 6.59 too: an archive made there holds the time of the archiving as its folder's own. Nothing else differs, and nothing was built for it.
  - (5) Reviews with fewer readers than the rule asks: three outside second opinions were out (their plans' limits).
  - (6) Agents' rule slips, nothing in the repo or on a machine affected: heredocs, `$(` inside double quotes, foreground waits, two small containers beside the queue.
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
