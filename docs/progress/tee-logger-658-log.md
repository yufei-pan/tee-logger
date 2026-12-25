# tee-logger 6.58: its rows as they stood at the release

Moved here word for word from docs/progress.md on 2026-12-25.

### tee-logger 6.58 (after 6.57)
- **More for log folders that other users can write in.** State: built on a design by somebody who had reviewed none of it, reviewed twice (2026-12-25), each mend in; one commit, not pushed; a last look and its machine runs are under way, then the release. From: the reviews of 6.57 and chief's decision C1279, 2026-12-24, not asked.
- **A large day archived on every core again,** with the system's `xz` first where it is there and Python's `lzma` as the way without it: 6.57 takes one core (500 MB: 203 seconds, where 6.56 took 25 with `xz` 5.6 or later), and a program that ends meanwhile waits for it. The free disk space for the day's `.tar`, and the memory of an `xz` on every core (up to 2 GB), speak against it: to be looked at first; if they weigh more, this row says so and closes. State: looked at first (2026-12-24): one route stays, as in 6.57: real logs of 500 MB take 10 seconds to 2 minutes (the 203 seconds came from made-up lines), and an `xz` on every core costs memory or disk; README gets the measured figures with 6.58, and the row closes then. From: chief, 2026-12-24.
- **`cleanup_old_logs()` can raise FileNotFoundError into the program** when another program takes a day away at that instant (seen in random runs alone; 6.56 does it too). State: built for 6.58, in review (2026-12-25). From: the security review of 6.57 and its run on CentOS 7, 2026-12-24, not asked.

