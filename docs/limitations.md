# Limitations

Approved known limitations and deferrals. Reviewers: read this first, and don't raise these again.

### Frequent flushes make compressed logs larger
- Kind: known limitation
- What the operator sees: each flush of a compressed log is compressed on its own (a gzip member, an xz or
  bz2 stream, a zstd frame), so it does not use what earlier batches held, and carries a header of its own.
  A log is written at most `flush_interval` seconds after a record, at once for a WARNING or higher when
  none was written at once in the last `flush_interval` seconds (for each one, as 6.51 did, in a child
  forked after Tee_Logger was imported (on 3.6, one handed the importer's pid back may not: see the 3.6
  entry below), a multiprocessing worker, once the flusher thread could not be started, and with an
  infinite or NaN interval), before a fork (3.7+), and at exit. So a run
  that is killed, or that ends in `os._exit` or an `os.exec*` call (which run no exit hook either; see the
  entry on them below), keeps its first warning or error and everything before it, but can lose what was
  not yet written when it ended, warnings and errors that did not go at once included: while the flusher
  thread runs, at most its last `flush_interval` seconds of records; with an infinite or NaN interval, or
  once the thread could not be started, what was logged since the last write.
  Measured on the issue's workload, 48 short runs that append to one day's file, each logging 200 INFO and
  50 ERROR lines (Python 3.11, bytes a run with xz, bz2 and gzip): 6.52 made 1,176, 1,480 and 2,089; 6.40,
  which wrote one stream a run, 933, 1,280 and 4,327; 6.51, which wrote each WARNING or higher at once,
  11,618, 12,581 and 9,185. For xz that is 1.2 to 1.3 times 6.40's, where 6.51 made 11 to 12 times: of
  three runs, two agreed within 0.5% (these figures are one of them), and the first, with other log lines,
  gave 1.21 and 11 times. With the 50 errors spread over a run of a minute, an xz log made 2,247 bytes a
  run against 6.40's 1,419, about 1.6 times (6.51: 13,021). In a child forked after the import or a
  multiprocessing worker, which write each WARNING or higher at once, such a log keeps 6.51's size, about
  12 times 6.40's for xz at 50 errors a run (see the entry on them below). With
  `flush_interval=0` each record is a member of its own: on 60,000 lines logged by one process, a gzip log
  is 4 to 19 times as large as with the default 30 s and an xz log 6 to 118 times (lines that each hold a
  random id, and lines alike but for a counter; Python 3.11 and 3.14), and xz takes about 0.24 ms of CPU a
  record, 20 to 35 times as much as with the default 30 s. Records still waiting when the process forks are
  written just before the fork (Python 3.7 and later; 3.6 has no at-fork hooks), so a program that forks
  often while records wait gets one more member per fork: a gzip log 8.6 times the size for a loop that
  forks once per request and logs one INFO line each (2,000 forks). A long-running process that logs a
  line every few seconds gets a member every `flush_interval` from the timer: one line every 2 s for 2
  hours made 73,344 bytes of xz, about 5.7 times 6.40's 12,908 (6.51: 73,140), under 1 MB a day; a larger
  `flush_interval` makes fewer members.
- Why: a whole gzip member (xz or bz2 stream, zstd frame) per flush is what keeps the file readable when a
  run is killed and the next one appends to the same day's file, when two processes write it, and after a
  short write on a full disk (by one writer: for several fast ones, see "On a full disk, a write's cut can
  damage or remove another process's write" below). A stream kept open across flushes cannot give that: 6.43's left the rest of the
  day unreadable in all three cases. The write before a fork keeps a daemon's first lines: its parent
  leaves with `os._exit`, and after the fork the records would otherwise be left to it, or written twice.
- Revisit when: a program that forks often, or whose log is written often, needs smaller compressed logs.
- Approved: 2026-10-24, the user chose "Whole members (Recommended)": a member per write for gzip and zstd,
  with each WARNING or higher written at once (that entry measured those two; xz and bz2 already wrote a
  stream per write). The fork part: 2026-10-28, the user chose "Add it to the entry (Recommended)". The
  first WARNING or higher written at once and later ones waiting (6.52): 2026-12-03, the user chose "First
  error at once (Recommended)", "Only the first warning or error after a quiet flush_interval (30 s) is
  written at once; later ones wait up to 30 s like INFO lines", whose text gave the size on the issue's
  workload (1.2 times 6.40's), not with the errors spread over a minute. Counting the quiet interval from
  the last write made at once, so that warnings that keep coming get one write at once per
  `flush_interval`, is our reading, not the pick's words. The loss at a program's own `os._exit` or
  `os.exec*`, and in a child forked before the import: chief's decision 2026-12-03 (C418), the entry on
  them below. The size in forked children and workers: chief's decision 2026-12-04 (C422), the entry on
  them below. The slow long-running logger's figure and the `flush_interval` knob: chief's decision
  2026-12-04 (C424).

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
- Why: batches are compressed as bytes; a text layer per batch is code for no gain a reader would notice.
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

### The stderr fallback can split a line on Python 3.6 and 3.7.0 to 3.7.1
- Kind: known limitation
- What the operator sees: only when neither the log directory nor the private fallback directory can be
  written, so records go to stderr, and only on Python 3.6 and 3.7.0 to 3.7.1: the stdlib handler writes a
  record and its newline separately (3.7.2 and later write both at once), so another thread's stderr output
  can land between them. 6.43 wrote both at once.
- Why: a 15-line handler subclass, for two end-of-life Pythons, in a fallback behind two failures.
- Revisit when: someone hits it.
- Approved: 2026-10-24, the user chose "Drop it (Recommended)".

### A day-folder named after no real date is never cleaned up
- Kind: known limitation
- What the operator sees: a folder under `{programName}_log/` whose name looks like a date but is not one
  (`2020-13-45`) is never archived or deleted, and each start and each midnight print
  `[ERROR] Failed to get the age of 2020-13-45 (...), skipping` on stderr. 6.43 aged such a folder by its
  mtime or ctime. Neither teeLogger nor our tools make such names.
- Why: the fallback was a second way to age a folder, for names only a person or another tool could make.
- Revisit when: something makes such folders.
- Approved: 2026-10-28, the user chose "Skip it (Recommended)".

### A forked child that leaves with os._exit or is killed loses its last records
- Kind: known limitation
- What the operator sees: a child forked after Tee_Logger was imported that logs through a compressed
  logger loses the records it logged since its last write (up to `flush_interval` seconds of records below
  WARNING; for a child forked before the import, see the entry on `os._exit` below) when it leaves with
  `os._exit` (a child of a bare `os.fork()`) or is killed. That includes the workers a Pool's `terminate()`
  kills, which is what `with Pool() as p:` does on exit: those that have not ended yet lose their unwritten
  records, whatever the start method. multiprocessing workers that end normally (a `Process`, or a Pool
  closed with `close()` and `join()`) write them through an exit finalizer, with `fork`, `forkserver` and
  `spawn` alike. On Python 3.12 and older such a worker runs its exit finalizers before it waits for its
  own non-daemon threads, so what those threads log below WARNING after the worker's target has returned is
  lost too. 6.43 lost all of these, and its fork children corrupted gzip and zstd logs.
- Why: `os._exit` skips every exit hook, and `terminate()` sends SIGTERM. The only cure, writing every
  record of a worker at once, costs worker records 3 times the size with gzip or zstd, and about 1 ms of CPU
  and 8 - 11 times the size per record with xz or bz2.
- Revisit when: a program needs the last records of its fork Pool workers or hand-written fork children.
- Approved: 2026-10-28, the user chose "Flush at worker exit (Recommended)", then, told about `terminate()`,
  "Keep the exit flush (Recommended)", and "Add it to the entry (Recommended)" for the worker threads on
  3.12 and older.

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

### A program that ends in os._exit or os.exec* can lose its last warnings
- Kind: known limitation
- What the operator sees: from 6.52 a compressed log writes a WARNING or higher at once when none was
  written at once in the last `flush_interval` seconds, and later ones wait for the timer or the exit. A
  program that ends in `os._exit` or an `os.exec*` call runs no exit hook, so, as a killed run does, it keeps
  its first warning or error and everything before it, but can lose what was not yet written when it ended
  (while the flusher thread runs, at most its last `flush_interval` seconds of records; see the first entry
  for the other cases): INFO lines and, from 6.52, the warnings and errors among them that did not go at
  once. So can the child of a bare `os.fork()` that imports Tee_Logger only after the fork. Calling
  `logging.shutdown()` before the end keeps them. A child forked after the import (on 3.6, one handed the
  importer's pid back may not: see the 3.6 entry above) and a multiprocessing worker write each warning at
  once, as does a logger with an infinite or NaN interval or whose flusher thread could not be started.
  Measured on a program that logs 5 INFO and then 3 ERROR lines and calls `os._exit(0)`, and on a bare
  fork's child that does the same, importing Tee_Logger after the fork (Python 3.6 and 3.11, xz and gzip,
  3 runs each): 6.51 kept 3 of the 3 errors, 6.52 keeps 1; both keep the INFO lines, written with the
  first error.
- Why: neither ending runs an exit hook, and nothing a handler can look at tells a process that will end
  so from one that exits normally, or a child forked before the import from a new process (no at-fork hook
  ran in it). The only cure inside the handler is 6.51's rule in every process, a write per warning, which
  made an error-heavy xz log 11 to 12 times 6.40's (the issue this change answers).
- Revisit when: someone loses errors this way.
- Approved: chief's decision 2026-12-03 (C418), widening the user's pick of 2026-12-03.

### A forked child or a multiprocessing worker that logs many warnings keeps 6.51's log size
- Kind: known limitation
- What the operator sees: a child forked after Tee_Logger was imported (a pre-fork server's workers, a bare
  `os.fork()`'s child) and a multiprocessing worker write each WARNING or higher at once, as a member of its
  own, as 6.51 did in every process. A `with Pool(4)` run whose workers log 200 INFO and 50 ERROR lines
  makes about 11.3 KB of xz a run (zstd 7.9 KB), where as many lines from a program's own process make
  1.2 KB (measured on 6.53: 12 runs each with fork, spawn and forkserver, and the 48 runs of the first
  entry's workload; Python 3.14, 3.11 and 3.6; zstd on 3.14). So does a program that imports Tee_Logger
  and then daemonizes: it is a child forked after the import for its whole life, and writes a member per
  warning though it exits normally. A daemon that logged 2 INFO and 50 ERROR lines made 50 gzip members
  and 3,996 bytes, against 2 members and 363 bytes when it imported Tee_Logger after its forks (Python
  3.11, 6.53 and 6.52 alike). Importing Tee_Logger after the fork gives it the smaller log.
- Why: a bare fork's child and a Pool's workers end without exit hooks in normal runs: a bare fork's child
  leaves with `os._exit`, and the end of a Pool's `with` block kills its workers (`terminate()`). No exit
  hook runs there, so a warning that waits is lost: on a build that made them wait, those Pool runs kept 71
  to 328 of 600 errors (as few as 1 of 50 in a run) and a `socketserver.ForkingMixIn` server 50 of 100, all
  with exit code 0. A daemon is a child forked after the import too, and nothing a handler can look at
  tells it from a bare fork's child that will leave with `os._exit`.
- Revisit when: someone's Pool or pre-fork program has compressed logs too large from its children's
  warnings.
- Approved: chief's decision 2026-12-04 (C422), option (a), a known limitation (the errors are kept; only
  the size stays at 6.51's). Noted 2026-12-03, the re-read of 6.52's texts, as a deferral; 2026-12-04, the
  6.53 design check found no cure without that loss.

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
