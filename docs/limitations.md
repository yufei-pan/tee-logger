# Limitations

Approved known limitations and deferrals. Reviewers: read this first, and don't raise these again.

### Frequent flushes make compressed logs larger
- Kind: known limitation
- What the operator sees: each flush of a compressed log is a whole gzip member (xz or bz2 stream, zstd frame) with a
  header of its own, compressed without what earlier batches held. While records wait, a log is flushed every
  `flush_interval` seconds (30 by default), at once for a WARNING or higher when none went at once in that time, before
  each fork (Python 3.7 and later) and at exit. The size beside 6.40's, which wrote one stream a run:

  | What logs | Size |
  |---|---|
  | 48 short runs that append to one day's file, 200 INFO and 50 ERROR lines each (the issue's workload) | xz 1.2 to 1.3 times (1,176 bytes a run, 6.40 933), bz2 1.2 times, gzip half |
  | Such runs with the errors spread over a minute | xz 1.6 times |
  | One line every 2 s for 2 hours | xz 5.7 times (73,344 bytes; under 1 MB a day) |
  | A child forked after Tee_Logger was imported, or a multiprocessing worker, which writes each WARNING or higher as a member of its own (so does a logger with an infinite or NaN interval, or without its flusher thread) | xz about 12 times at 50 errors a run (a `with Pool(4)` run of 200 INFO and 50 ERROR lines: 11.3 KB; zstd 7.9 KB) |

  And beside the same log at the default 30 s: `flush_interval=0`, a member a record, makes a gzip log 4 to 19 times and
  an xz log 6 to 118 times the size (60,000 lines, from varied to alike; about 0.24 ms of CPU a record with xz), and a
  larger `flush_interval` makes fewer members; a program that forks once per request and logs one line each makes a gzip
  log 8.6 times the size.
  A program that imports Tee_Logger and then daemonizes is a child forked after the import (the table's last row) for its
  whole life (50 errors: 3,996 bytes of gzip, not 363); importing it after the forks gives the smaller log.
- Why: a whole member per flush keeps the file readable when a run is killed and the next one appends to it, when two
  processes write it, and after a short write on a full disk by one writer. A stream kept open across flushes, as 6.43's,
  left the rest of the day unreadable in all three. The write before a fork keeps a daemon's first lines, as its parent
  leaves with `os._exit`. Children and workers write each warning at once because they end without exit hooks in normal
  runs (`os._exit`, a Pool's `terminate()`): on a build that made them wait, Pool runs kept 71 to 328 of 600 errors, all
  with exit code 0. Nothing a handler can look at tells a daemon from such a child.
- Revisit when: a program that forks often, or whose log is written often, needs smaller compressed logs; or someone's
  Pool or pre-fork program has compressed logs too large from its children's warnings.
- Approved: 2026-10-24, the user chose "Whole members (Recommended)": a member per write for gzip and zstd, with each
  WARNING or higher written at once (that entry measured those two; xz and bz2 already wrote a stream per write). The fork
  part: 2026-10-28, the user chose "Add it to the entry (Recommended)". The first WARNING or higher written at once and
  later ones waiting (6.52): 2026-12-03, the user chose "First error at once (Recommended)", "Only the first warning or
  error after a quiet flush_interval (30 s) is written at once; later ones wait up to 30 s like INFO lines", whose text
  gave the size on the issue's workload (1.2 times 6.40's), not with the errors spread over a minute. Counting the quiet
  interval from the last write made at once, so that warnings that keep coming get one write at once per
  `flush_interval`, is our reading, not the pick's words. The size in forked children and workers: chief's decision
  2026-12-04 (C422), not the user's words, option (a), a known limitation (the errors are kept; only the size stays at
  6.51's). Noted 2026-12-03, the re-read of 6.52's texts, as a deferral; 2026-12-04, the 6.53 design check found no cure
  without that loss. The slow long-running logger's figure and the `flush_interval` knob: chief's decision 2026-12-04
  (C424).

### A record or batch that cannot be written is lost
- Kind: known limitation
- What the operator sees: when a write fails (a full disk), what it held is dropped: in a compressed log
  the batch, up to `flush_interval` seconds of records, or a WARNING written at once and the records
  before it; in a plain (uncompressed) log, the record (binary logs from 6.48, text mode from 6.49). Each
  failed write prints a logging error on stderr, at exit too. A partial write is cut back, so the file stays
  readable and the next record starts a line of its own (with several very fast writers, see the next
  entry), and once space is freed later records are written as usual. 6.43 kept gzip and
  zstd data in the open stream, which then often could not be read past that point; it dropped xz and bz2
  batches as now, and said nothing when that happened at exit. A plain log up to 6.47 kept the first 4 KiB
  of such records (128 KiB on Python 3.14) in its file's buffer and wrote them once the disk had room, and
  a text-mode one (`binary_mode=False`) up to 6.48.
- Why: keeping failed writes takes memory without bound while the disk stays full, plus retry logic. A
  plain log is written unbuffered (text mode from 6.49), so that a signal handler's record is not lost
  in normal running; keeping records through a full disk would need that buffer again.
- Revisit when: someone needs records kept through a full disk.
- Approved: 2026-10-24, the user chose "Whole members (Recommended)", whose question named the dropped
  batch, and "One per failure (Recommended)" for the reports. Plain logs: 2026-11-30, the user chose
  "Whole or absent (Recommended)": "A record that cannot be written is dropped with an error on stderr;
  the approved entry for compressed logs is widened to plain logs."

### On a full disk, a write's cut can damage or remove another process's write
- Kind: known limitation
- What the operator sees: only while a disk is full and several processes write the same log fast.
  A write that comes up short is cut back by what it wrote. If another process writes the same log in the
  instant between the short write and the cut (room freed on the disk just then), the cut can take the
  other's bytes. A child forked after its parent opened the log (a fork-started multiprocessing worker
  too) shares its parent's open file and its offset, so the cut takes the end of the other's member (or
  line) and leaves part of this one: a compressed log cannot be read past that point, and a plain log gets
  part of this line followed by the other's line cut short. Two processes that open the same log on their
  own (two runs of one program writing the same day's compressed log) can lose the other's whole member or line, with no error
  for it; and two cuts in turn can leave NUL bytes in the file, where `zcat` can stop.
  Measured on a full 64 MB tmpfs with 3 processes, the gzip logs written a member per record
  (`flush_interval=0`): at about 900 records a second per process, no damage and 1 record lost with no
  error in 400,000 short writes; at about 5,000 a second, a forked writer's gzip log unreadable past the
  point, 76 damaged plain lines, and 75 to 175 records lost with no error. At the default
  `flush_interval`, a compressed log writes a member every 30 s or each 1 MiB of records per process, and
  one per WARNING or higher in a forked child or a multiprocessing worker. Compressed logs have had this
  cut since 6.44, plain logs since 6.48 (text mode since 6.49).
- Why: the cut is needed (without it a partial member stops every reader, with one writer too), and no
  cut without a lock was safe: cutting back to the size seen before the write damaged or lost records in
  forced runs, and two separate opens of the file (what a forked child's own open would give) lost them. Only an exclusive `lockf` across each
  write and its cut was clean (`flock` does not order a parent and its forked child, which share the open
  file); it makes each plain record 6 to 8% slower on a local disk, lets every writer of a log wait behind
  one stopped inside its write, is not measured on NFS or Lustre, and Windows has no `fcntl`.
- Revisit when: someone finds a log damaged, or records missing with no error, after a full disk.
- Approved: 2026-12-04, the user chose "Known limitation (Recommended)": "No code change; the docs say
  what can happen on a full disk with several very fast writers." It leaves this case against the letter
  of the picks of 2026-10-24 ("Whole members (Recommended)") and 2026-11-30 ("Whole or absent
  (Recommended)").

### binary_mode=False does not apply to compressed logs
- Kind: known limitation
- What the operator sees: a compressed log is always written as encoded bytes with `\n` line ends, and a
  character the encoding cannot hold is escaped (`namereplace`). With `binary_mode=False`, 6.43 wrote it
  through a text layer instead: `\r\n` line ends on Windows, and a record with such a character was dropped
  with a logging error.
- Why: a compressed log keeps a record whose character the encoding cannot hold, escaped, where a text log drops it with a
  logging error. What is missing is only the platform's line ends, which differ on Windows alone. (Since 6.49 ending
  this needs no text layer, only the text mode's encoding, which would drop such records again.)
- Revisit when: someone needs `\r\n` line ends inside compressed logs.
- Approved: 2026-10-24, the user chose "Whole members (Recommended)", whose question named this.

### A flusher thread that cannot be started is not started again
- Kind: known limitation
- What the operator sees: when a compressed logger cannot start its background flusher (the process is at
  its thread limit, "can't start new thread"), one logging traceback reports it and no other start is tried.
  Records then reach the disk on the next WARNING or higher, on the next record once `flush_interval` has
  passed, and at exit, but not on a timer: if the process is then killed, the records logged since the last
  write are lost. 6.43 tried again once per interval.
- Why: the retry took about 30 lines and its tests, for a process that is already out of threads.
- Revisit when: someone hits it.
- Approved: 2026-10-24, the user chose "Known limitation (Recommended)".

### A day-folder named after no real date is never cleaned up
- Kind: known limitation
- What the operator sees: a folder under `{programName}_log/` whose name looks like a date but is not one (`2020-13-45`)
  is never archived or deleted. 6.43 aged such a folder by its mtime or ctime, and 6.44 to 6.57 said on stderr, at each
  start and each midnight, that they skip it. Neither teeLogger nor our tools make such names.
- Why: the fallback was a second way to age a folder, for names only a person or another tool could make.
- Revisit when: something makes such folders.
- Approved: 2026-10-28, the user chose "Skip it (Recommended)".

### Records that wait are lost when a process ends without its exit hooks
- Kind: known limitation
- What the operator sees: a process with a compressed log that is killed, or that ends in `os._exit` or an `os.exec*`
  call, loses what waited to be written: at most its last `flush_interval` seconds of records (30 by default); with an
  infinite or NaN interval, or where the flusher thread could not be started, all since the last write. Its first WARNING
  or higher is on disk with everything before it; from 6.52 the warnings and errors that followed within the interval can
  be among the lost (measured: 5 INFO and 3 ERROR lines, then `os._exit(0)`: 6.51 kept 3 errors, 6.52 keeps 1).
  `logging.shutdown()` before an `os._exit` or `os.exec*` call keeps them all.
  - A child forked after Tee_Logger was imported, a multiprocessing worker, and a logger with an infinite or NaN interval
    or without its flusher thread write each WARNING or higher at once, so they lose only records below it: among them a
    bare `os.fork()`'s child that leaves with `os._exit`, and the workers that a Pool's `terminate()` kills, whatever the
    start method, which is what the end of a `with Pool() as p:` block does. A bare fork's child that imports Tee_Logger
    only after the fork is told from a new process by nothing, and can lose warnings too (so can, on Python 3.6, a child
    handed the importer's pid back: see the 3.6 entry).
  - Workers that end normally (a `Process`, a Pool closed with `close()` and `join()`) write everything, with `fork`,
    `forkserver` and `spawn` alike, but for what a worker's own non-daemon threads log below WARNING after its target has
    returned, on Python 3.12 and older.
- Why: none of these endings runs an exit hook, and nothing tells a process that will end so from one that exits normally.
  The only cure is to write each record, or each warning, at once: every record written at once makes a worker's log 3 times
  the size with gzip or zstd, and 8 to 11 times, with about 1 ms of CPU a record, with xz or bz2; every warning, as 6.51
  did, made an error-heavy xz log 11 to 12 times 6.40's.
- Revisit when: someone loses errors this way, or needs the last records of Pool workers or hand-written fork children.
- Approved: 2026-10-28, the user chose "Flush at worker exit (Recommended)", then, told about `terminate()`, "Keep the exit
  flush (Recommended)", and "Add it to the entry (Recommended)" for the worker threads on 3.12 and older. A program's own
  `os._exit` or `os.exec*`, and a child forked before the import: chief's decision 2026-12-03 (C418), not the user's words,
  widening their pick of 2026-12-03, "First error at once (Recommended)".

### On Python 3.6, records waiting at a fork are not written first, and a child can hang
- Kind: known limitation
- What the operator sees: Python 3.6 has no at-fork hooks, so a compressed handler finds out about a fork
  from its pid, at the child's first record. A child then still leaves the parent's waiting records to the
  parent and starts a flusher of its own (but see the pid-wrap child below), and a multiprocessing worker
  writes its last records. But nothing
  is written before the fork, so a daemon whose parent leaves with `os._exit` loses the records still waiting
  then (its startup lines). And, as with any logging handler on 3.6, a child forked while another thread holds the
  handler's lock (writing a record or a batch, or switching to the new day's file) hangs at its first
  record: 3.6 does not re-create handler locks in a child. With xz, a 30 s interval and a fork now and then,
  that is about one fork in 15,000. A child handed the importer's
  pid back once the pids wrap (a daemonized program's, after its launcher has exited) is not always told
  from the importer. Depending on what was logged before the fork, its later warnings can wait as the
  importer's do, and be lost if it ends in `os._exit` (a `socketserver.ForkingMixIn` child: 0 of 3 errors
  kept in one measured case); or no flusher thread runs in it, so its records below WARNING wait for the
  next warning, a record once `flush_interval` has passed, or the exit; and records the launcher still
  held at the fork can be written again. At most one child per wrap: about once an hour for a daemon that
  forks 10 children a second with a `pid_max` of 32768. A fork through `os.fork()` on 3.7+ is affected by
  none of these (its at-fork hooks).
- Why: 3.6 is past its end of life; the pid check covers batches and the flusher at one
  `os.getpid()` per record, and nothing in a handler can take back a lock a thread of the parent held.
- Revisit when: 3.6 support ends, and the pid check can go.
- Approved: 2026-10-28, the user chose "Add the 3.6 pid check", whose question named the daemon's lines;
  the handler lock: 2026-10-29, the user chose "Known limitation (Recommended)"; the pid-wrap child:
  chief's decision 2026-12-04 (C423), option (a).

### A new log file can get its byte order mark twice, or not at all
- Kind: known limitation
- What the operator sees: only with an `encoding` that has a byte order mark (`utf-16`, `utf-32`,
  `utf-8-sig`). Writers that find a new log file empty at the same moment (processes of one program started
  at once, or crossing midnight together; a signal handler's record during the file's first write) can each
  write the mark, so a later line starts with an invisible U+FEFF and `grep '^2026'` on the decoded log
  misses it. No record is lost. Forced with 2 and 8 processes released at once: a tenth to two fifths of new
  plain files, up to a fifth of gzip ones and a tenth of xz ones, varying with the load. A signal handler's
  first record after midnight that is not written at once (below WARNING, or from 6.52 a warning that
  waits), coming in the instant a compressed log looks at the new day's file, can leave that file with no
  mark, which Python then reads as `utf-16-le` (or `utf-32-le`), not `utf-16` (forced only; a window of
  about a microsecond). 6.49's binary and compressed logs put a mark before every record, and its text mode
  had the two-writer case too.
- Why: the mark is written where the file is empty, and the look at the file and the write are two steps.
  Making them one needs a lock across processes that a signal handler could not take; writing the mark when
  the file is opened ends the missing mark but met 4 to 5 times as many doubled ones in compressed logs.
- Revisit when: someone needs such logs from programs started together, or finds a day's file without its
  mark.
- Approved: chief's decision, 2026-11-30 (C320), not the user's words: a known limitation. The 6.52 clause,
  a warning that waits: the user's pick of 2026-12-03, "First error at once (Recommended)", under which
  later warnings wait like INFO lines.

### A Ctrl-C that lands while records are written before a fork is ignored
- Kind: known limitation
- What the operator sees: on Python 3.7 and later, a program that forks while a compressed log holds records can ignore a Ctrl-C, or a signal
  handler's `sys.exit()`. One that lands while the records are written before the fork is reported on stderr ("Exception ignored",
  `_flush_compressed_logs`) and the program goes on. The records stay with the parent, which writes them later. A second Ctrl-C ends it,
  unless it lands there too; a service manager that sends one SIGTERM kills it at its timeout. Python's own `logging` does the same for one
  that lands inside the fork, with or without Tee_Logger. Measured on a program that logs a line and forks for each request without a pause
  (Python 3.11, 400 runs with one Ctrl-C each): 92 ignored with no compressed log, 143 with xz; at about 45 forks a second with xz, 13.
- Why: Python drops whatever a fork hook raises, and the write before the fork is what keeps a daemon's first lines.
- Revisit when: someone's forking program needs a second Ctrl-C, or is killed at its service manager's timeout.
- Approved: chief's decision C1185, 2026-12-23, not the user's words. To undo, the user says: "tee-logger must raise it at the next log call".

### A log folder that other users can write in, or replace, is not safe from them
- Kind: known limitation
- What the operator sees: nothing by itself. Such users can change and remove the logs, may come to read new ones, and can bring a cleanup to
  archive or delete other files of the user that the program runs as. They cannot read in an archive what was closed to them (from 6.58; not
  on Windows, and an ACL counts on Linux alone, one of NFSv4 nowhere). The way out: a log folder that is that user's own,
  `chmod 700 MyApp_log`, in a folder that others cannot write in.
- Why: the rules that would end most of it also stop the cleanup of log folders that several users share on purpose, of logs that are kept on
  another disk, or of days with other files beside the logs.
- Revisit when: somebody has to log where others can write.
- Approved: chief's decision C1345, 2026-12-25, not the user's words. To undo, the user says: "tee-logger must be safe in a log folder that other users can write in".

### An ACL can leave an archive more open, or more closed, than its logs
- Kind: known limitation
- What the operator sees: only Linux's POSIX ACLs count for who can read an archive. A log or folder that only an ACL of macOS or NFSv4
  closes (with a Python on musl, as Alpine's, before 3.11.4: any ACL) counts as open, so others may read it in its day's archive: close it
  by its mode too. And where an ACL does not let the same people read all that is closed in the day, and new files in the log folder, the
  archive is its owner's alone, also for a group that could read the logs: `chmod` opens it (after a `chgrp` where it did not get the logs'
  group). Where a `chmod` takes a file's NFSv4 ACL away (GPFS by default), an archive has none: who reads the logs only through one cannot
  read it.
- Why: Python cannot read the ACLs of macOS, and NFSv4's say more than an archive's mode can. Merging POSIX ACLs that differ would keep
  more readers, and one mistake there opens a closed log.
- Revisit when: somebody closes logs by such an ACL, or a group loses archives this way.
- Approved: chief's decision C1346, 2026-12-25, not the user's words; the GPFS sentence: C1350, the same day, chief's too. To undo, the user
  says: "an archive must follow every kind of ACL of its logs".

### Users and groups that the system cannot tell apart count as one
- Kind: known limitation
- What the operator sees: in a rootless container, or a systemd unit with `PrivateUsers=yes`, the host's other users and groups all count as
  one `nobody`. A log that only one of them may read can be read in its day's archive by another, one that new files of the log folder are open
  to (its setgid group, or a name in its default ACL), as up to 6.57: `chmod 600` such a log.
- Why: the program cannot ask which of them a file has, and a rule that closes the archive for all of them takes it from the readers of an
  ordinary log folder that is setgid to a host group.
- Revisit when: somebody has logs that only some of the host's users may read, inside such a container or unit.
- Approved: chief's decision C1350, 2026-12-25, not the user's words. To undo, the user says: "close an archive whenever its logs' owners read
  as nobody".

### Two hosts that append to one log can write over each other's lines
- Kind: known limitation
- What the operator sees: two runs of one `programName` on two hosts, with one log folder on NFS (any two of a day for a compressed log, two
  that start in the same second for a plain one), lose lines without a word, and a compressed log can be unreadable past that point. On
  Windows a program and its workers on one host can too, much more rarely. From the manuals, not run. As in every version. (A worker on
  another host has a file of its own from 6.59 on.)
- The way out: the host's name in `programName`, or a log folder for each host.
- Why: NFS has no append, and a lock around each write makes every log slower.
- Revisit when: somebody loses lines this way.
- Approved: chief's decision C1461, 2026-12-25, not the user's words. To undo, the user says: "the host's name in the file name of every
  compressed log".

### A clock that is wrong for days can still delete logs
- Kind: known limitation
- What the operator sees: a start while the clock is years ahead deletes nothing (6.59; up to 6.58 all of a program's logs), and a warning
  says so. From the second day under such a clock the old days go as they are due. Logs that were written while the clock was years behind
  (`2000-01-01`) go at the next start with the right time.
- The way out: set the clock right the same day.
- Why: a folder's age is its name, and nothing in it tells a wrong clock from an old log. The files' own times are wrong in the same way.
- Revisit when: a machine without a clock battery loses logs.
- Approved: chief's decision C1462, 2026-12-25, not the user's words. To undo, the user says: "the age by the files' own times as well".

### A forked pool keeps the log that was open when it was forked
- Kind: known limitation
- What the operator sees: with `fork` (Linux's default up to Python 3.13), a pool that is made before a second logger of one `programName`
  writes that one's lines into the first one's log, or nowhere if the first had `noLog`. As in every version.
- The way out: make the pool after the logger, use another `programName`, or `spawn` or `forkserver`, where the newest logger has the log.
- Why: a program that went into the background by a fork has its log the same way, and must keep it.
- Revisit when: somebody finds one job's lines in another's log.
- Approved: chief's decision C1463, 2026-12-25, not the user's words. To undo, the user says: "a forked worker opens the log of the logger it
  is handed".

### Under gevent a cleanup's compression holds the event loop
- Kind: known limitation
- What the operator sees: in a program with gevent's patched threads (`monkey.patch_all()`), nothing else runs while a day's logs are
  compressed: 103 seconds for a day of 100 MB on a busy machine. Up to 6.56 the loop stood still for 0.1 second at most.
- The way out: `compressLogAfterMonths=0` in that program, and `compress_folder()` from one without the patch.
- Why: since 6.57 the archive is made in the program itself, by a thread, and gevent's threads take turns only where they wait.
- Revisit when: somebody runs it under gevent.
- Approved: chief's decision C1713, 2026-12-28, not the user's words. To undo, the user says: "let the loop run between the pieces of an
  archive".
