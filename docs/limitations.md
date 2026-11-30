# Limitations

Approved known limitations and deferrals. Reviewers: read this first, and don't raise these again.

### Frequent flushes make gzip and zstd logs larger
- Kind: known limitation
- What the operator sees: each flush of a compressed log is compressed on its own, so gzip and zstd no longer
  use what earlier batches held. Measured on 60,000 log lines: no change for a log of INFO records, +2 - 5%
  when one record in 100 is WARNING or higher (each of which flushes), +40 - 45% when one in 10 is, and three
  times the size with `flush_interval=0`. xz and bz2 already finished a stream at every flush in 6.43 and are
  unchanged. Records still waiting when the process forks are written just before the fork (Python 3.7 and
  later; 3.6 has no at-fork hooks), so a program that forks often while records wait gets one more member
  per fork: a gzip log 8.6 times the size for a loop that forks once per request and logs one INFO line
  each (2,000 forks).
- Why: a whole gzip member (xz or bz2 stream, zstd frame) per flush is what keeps the file readable when a
  run is killed and the next one appends to the same day's file, when two processes write it, and after a
  short write on a full disk. A stream kept open across flushes cannot give that: 6.43's left the rest of the
  day unreadable in all three cases. The write before a fork keeps a daemon's first lines: its parent
  leaves with `os._exit`, and after the fork the records would otherwise be left to it, or written twice.
- Revisit when: a program that warns often, or forks often, needs smaller gzip or zstd logs.
- Approved: 2026-10-24, the user chose "Whole members (Recommended)". The fork part: 2026-10-28, the user
  chose "Add it to the entry (Recommended)".

### A record or batch that cannot be written is lost
- Kind: known limitation
- What the operator sees: when a write fails (a full disk), what it held is dropped: in a compressed log
  the batch, up to `flush_interval` seconds of records below WARNING, or a WARNING and the records before
  it; in a plain (uncompressed) log, the record (binary logs from 6.48, text mode from 6.49). Each failed
  write prints a logging error on stderr, at exit too. A partial write is cut back, so the file stays
  readable and the next record starts a line of its own, and once space is freed later records are
  written as usual. 6.43 kept gzip and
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
- What the operator sees: a forked child that logs through a compressed logger loses the records it logged
  since its last write (up to `flush_interval` seconds of records below WARNING) when it leaves with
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
  parent and starts a flusher of its own, and a multiprocessing worker writes its last records. But nothing
  is written before the fork, so a daemon whose parent leaves with `os._exit` loses the records still waiting
  then (its startup lines). And, as with any logging handler on 3.6, a child forked while another thread holds the
  handler's lock (writing a record or a batch, or switching to the new day's file) hangs at its first
  record: 3.6 does not re-create handler locks in a child. With xz, a 30 s interval and a fork now and then,
  that is about one fork in 15,000. 3.7+ is not affected.
- Why: 3.6 is past its end of life; the pid check covers batches and the flusher at one
  `os.getpid()` per record, and nothing in a handler can take back a lock a thread of the parent held.
- Revisit when: 3.6 support ends, and the pid check can go.
- Approved: 2026-10-28, the user chose "Add the 3.6 pid check", whose question named the daemon's lines;
  the handler lock: 2026-10-29, the user chose "Known limitation (Recommended)".

### A new log file can get its byte order mark twice, or not at all
- Kind: known limitation
- What the operator sees: only with an `encoding` that has a byte order mark (`utf-16`, `utf-32`,
  `utf-8-sig`). Writers that find a new log file empty at the same moment (processes of one program started
  at once, or crossing midnight together; a signal handler's record during the file's first write) can each
  write the mark, so a later line starts with an invisible U+FEFF and `grep '^2026'` on the decoded log
  misses it. No record is lost. Forced with 2 and 8 processes released at once: a tenth to two fifths of new
  plain files, up to a fifth of gzip ones and a tenth of xz ones, varying with the load. A signal handler's
  first record after midnight, below WARNING, that comes in the instant a compressed log looks at the new
  day's file can leave that file with no mark, which Python then reads as `utf-16-le` (or `utf-32-le`), not
  `utf-16` (forced only; a window of about a microsecond). 6.49's binary and compressed logs put a mark
  before every record, and its text mode had the two-writer case too.
- Why: the mark is written where the file is empty, and the look at the file and the write are two steps.
  Making them one needs a lock across processes that a signal handler could not take; writing the mark when
  the file is opened ends the missing mark but met 4 to 5 times as many doubled ones in compressed logs.
- Revisit when: someone needs such logs from programs started together, or finds a day's file without its
  mark.
- Approved: chief's decision, 2026-11-30 (C320), not the user's words: a known limitation.

### An unknown `encoding` means no log file
- Kind: deferred (6.51)
- What the operator sees: `teeLogger(encoding='utf-8-bom')` (Python's name is `utf-8-sig`) prints
  `unknown encoding: utf-8-bom`, `Failed to create log file! Trying a private directory under the system temp
  dir`, the same error again and `Failed to create a fallback log file, logging to stderr`; records go to
  stderr only, and an empty day folder is left in the log directory and in the fallback one. Every kind of log
  since 6.50; a text-mode log before it.
- Why: the name is checked where the log file's handler is made, and a handler that cannot be made is taken
  for a directory that cannot be written.
- Plan (6.51): check the name once in the constructor, before any directory is tried; report an unknown one
  once and write utf-8, as an invalid `in_place_compression` takes the default chain. `tl.encoding` then holds
  the name in use (today `'locale'` when that was given).
- Revisit when: 6.51.
- Noted: 2026-11-25, the 6.50 final review; a deferral, not asked.
