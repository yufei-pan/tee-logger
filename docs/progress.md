# tee-logger: progress

Open work lives here and nowhere else (RULES, "Long work: the progress file"). Edit rows in place, in the commit that changes the work.

State at 2026-12-24: v6.56 is the latest release; 6.57 is in review.

## Goal
- 2026-11-05, for every cas tool: "we improve the cas scripts iteratively. feel free to add scope / tasks if when doing some work, you noticed some other thing that can be improved with cas scripts." (the user; no goal for this repo alone is written in the repo)

## Open work

### Full gate passed, waiting for a cas-toolbox roll-up to pin it
- **6.54's full gate.** State: passed 2026-12-23 at first runs, no RERUN or FAILED line. Main's CI for its push (run 51518684110) is green in all five jobs at the first attempt. The Mac on 3.11 and on 3.9.6: 354 passed each; CentOS 7 (kernel 3.10.0-1160.119.1, Python 3.11): 369. The released package beside 6.53 on the Mac, CentOS 7, Python 3.14 and 3.6: 2,000 lines a process, one and four at once, in a plain log and every compressed kind, each line once and in order, the same bytes uncompressed; old day folders archived and deleted alike; a forced Ctrl-C or SIGTERM ends the program in all 8 cases on all four, where 6.53 went on in all 8; the upgrade with pip, and simple-iotest with it. The row closes when a roll-up pins 6.54.
- **6.55's full gate.** State: begun 2026-12-24, the day of its release. Done, at first runs: master's CI for its push (run 51666150100), green in all five jobs at the first attempt; the Mac, 417 passed with `xz` and 401 without, on 3.11 and 3.9.6. Not carried on: 6.56 came the same day and is gated in its place.
- **6.56's full gate.** State: passed 2026-12-24 at first runs, no RERUN or FAILED line. Released the same day (chief's OK, C1270); master's CI for its push (run 51686991862) is green in all five jobs at the first attempt; the Mac: 419 passed with `xz` and 403 without, on 3.11 and 3.9.6; the EL7 VM on 3.11: 421. The released package beside 6.54 on the Mac, CentOS 7, Python 3.14 and 3.6: 2,000 lines a process, one and four at once, plain and every compressed kind, each line once and in order; old folders archived and deleted alike, the archives read by `tar`, `tarfile` and `lzma`; without `log_dir_mode` the same modes; five logs archived and one unpacked beside them: five are left (6.54: one); the upgrade from PyPI; simple-iotest's own tests (605) beside 6.55. A roll-up may pin 6.56. Should 6.57 be out in time for a full gate by Sunday 2026-12-27, it is pinned in its place.

### tee-logger 6.57 (after 6.56)
- **The cleanup makes its archives in the program itself, no longer with the system's `tar`.** State: built (feat/657, 2026-12-24), in review. From: a look from the top at the cleanup, 2026-12-24, not asked.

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
- Decided and answered questions, and the Calls to confirm of 6.50 and 6.52, are in docs/progress/questions-decided.md (moved there word for word on 2026-12-24). None is open.
- **Calls to confirm from 6.56 (released 2026-12-24; no answer needed unless you would reverse one):**
  - (1) A day-folder that lies beside its own archive is no longer archived. If you unpack a day, change a log in it and want the day archived again, remove its archive once the folder holds the whole day; up to 6.55 that happened by itself, and one log unpacked alone took the place of all the others.
  - (2) `compress_folder()`, called by a program itself, still replaces an archive that is there.
  - (3) Reviews with fewer readers than the rule asks: two outside second opinions were out (their plans' limits); the third found one thing, which was wrong.
- **Calls to confirm from 6.55 (released 2026-12-24; no answer needed unless you would reverse one):**
  - (1) Asked for by chief, not by you (C1245; to undo: "no parameter for the folders' mode"): the new parameter `log_dir_mode`, for programs whose logs their owner alone should read. Without it, folders and logs are made as before.
  - (2) A log folder that is there already keeps its mode: a program that has logged before runs `chmod 700 MyApp_log` once. The other way, a `chmod` at every start, would undo a mode that somebody set by hand.
  - (3) A value that would keep the owner out (`700` without the `0o`) is reported, and `0o700` is taken: folders that are closed rather than the default's open ones.
  - (4) With the parameter an archive is no wider open than the folders; without it, as before. In both cases it is written to a file that the cleanup makes itself: a link planted at its name is removed, not followed.
  - (5) Any `tar` that prints something is no longer taken for done: Python's own `tarfile` makes the archive again, with a line on stderr. In a program that ignores SIGCHLD a failed `tar` looked like one that had worked, and the day's logs were deleted.
  - (6) The release was held for a fault of its own that the run on the Mac found: with `xz` installed there, Python's `lzma` module could not read the new archives. The cause was macOS's `tar`; it is mended.
  - (7) More on the cleanup comes with 6.56 and 6.57.
  - (8) Reviews with fewer readers than the rule asks: two outside second opinions were out (their plans' limits); the third, on the security review, found one true thing, which a reader had too.
  - (9) Agents' rule slips, nothing in the repo or on a machine affected: foreground waits, `$(` inside double quotes.

## Closed
- Closed rows, one line each, newest first: docs/progress-closed.md.
