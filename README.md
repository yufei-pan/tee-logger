# Tee_Logger

A Python logger that writes to a dated log file and optionally mirrors output to stdout with ANSI colors. Supports in-place compression, automatic log archival, and smart caller line attribution.

## Features

- **Tee logging** — file-only (`debug`, `info`, `warning`, `error`, `critical`, `exception`, …) or stdout+file (`teeprint`, `teewarning`, `teeerror`, `teeexception`, …)
- **Dated layout** — `{programName}_log/YYYY-MM-DD/{programName}_YYYY-MM-DD_HH-MM-SS.log`, rolling over to a new day at midnight
- **Caller attribution** — log lines include abbreviated `file:line` of the direct caller
- **Compression** — write `.zst`/`.xz`/`.gz`/`.bz2` logs directly (crash-safe, see below), or tar.xz archive old day-folders
- **Maintenance** — auto-compress and delete logs by age, in a background thread

## Installation

```bash
pip install tee-logger
```

No runtime dependencies; `src/Tee_Logger.py` also works when copied on its own.

Requires Python 3.6+. In-place `zstd` compression requires Python 3.14+ with zstd support in the build; otherwise it falls back to `xz`.

## Quick start

```python
from Tee_Logger import teeLogger

tl = teeLogger(systemLogFileDir='.', programName='MyApp')
tl.info('file only')
tl.teeprint('stdout and file')
tl.teeerror('error to both')
```

Compressed logs:

```python
tl = teeLogger(
    programName='MyApp',
    in_place_compression=True,  # first available of zstd, xz, gzip, bz2; or name one
    compression_level=3,        # optional, backend-specific
)
```

Compressed logs are written in batches so they compress well. A batch goes to disk:

- at once for a `WARNING` or above (`warning`, `error`, `critical`, `exception`, …) when none was written at once in the last `flush_interval` seconds (default 30); later ones wait as other records do,
- at once for each `WARNING` or above, as in 6.51, in a child forked after Tee_Logger was imported, a multiprocessing worker, with an infinite or NaN interval, and, from the record after the one that tried, once the flusher thread could not be started,
- otherwise at most `flush_interval` seconds after a record is logged, even if the program goes quiet, or as soon as 1 MiB of records is waiting.

So if the process is killed (OOM, `SIGKILL`, a `SIGTERM` it has no handler for, such as a batch job's at its time limit, segfault) or ends in `os._exit` or an `os.exec*` call, at most the last `flush_interval` seconds of records are lost (with an infinite or NaN interval, or once the flusher thread could not be started, those logged since the last write), and its first warning or error is already on disk with everything before it. Each batch is written as a whole gzip member (xz or bz2 stream, zstd frame), and `zcat`, `xz -dc`, `bzip2 -dc`, `zstd -dc` and Python's readers read the members back as one file. So a log stays readable however its writers end, including when a restarted run or a second process with the same `programName` appends to the same day's file.

Known limitations (details in [docs/limitations.md](docs/limitations.md)):

- Each batch is compressed on its own, so frequent writes make a log larger: short runs that log 50 errors each make an xz log 1.2 to 1.3 times 6.40's (6.51: 11 to 12 times), or 1.6 times with the errors spread over a minute; a child forked after Tee_Logger was imported or a multiprocessing worker, which write each one at once, still makes 6.51's size. `flush_interval=0`, a member per record, makes a gzip log 4 to 19 times the size and an xz log 6 to 118 times (measured on 60,000 lines, from varied to alike). Waiting records are written before each fork (Python 3.7+), which adds a member per fork.
- A record or batch that cannot be written (a full disk) is lost, and each failed write is reported on stderr. With several processes each writing one log hundreds of times a second or more while the disk is full, cutting back a partial write can also damage the log or remove another process's records with no error.
- `binary_mode=False` does not apply to compressed logs.
- If the background flusher cannot be started (the process is out of threads), it is not tried again; records then reach disk on `WARNING` and above, on a later record, and at exit.
- A forked child that leaves with `os._exit` or is killed loses the records it logged since its last write; so can the workers of a Pool ended by `terminate()` (its `with` block). Workers that end normally do not.
- A program that ends in `os._exit` or an `os.exec*` call without `logging.shutdown()` first can lose, as a killed one does, what was not yet written, warnings that did not go at once included (6.51 wrote each one at once); so can the child of a bare `os.fork()` that imports Tee_Logger only after the fork.
- On Python 3.6, records waiting at a fork are not written first: a daemon whose parent leaves with `os._exit` loses its startup lines. And, as with any 3.6 logging handler, a child forked while another thread is writing the log can hang at its first record. A forked child handed the importer's pid back after the pids wrap can be taken for the importer (see the 3.6 entry in [docs/limitations.md](docs/limitations.md)).
- On Python 3.7 and later, a Ctrl-C, or a signal handler's `sys.exit()`, that lands while a compressed log's waiting records are written before a fork is ignored: send it again ([known](docs/limitations.md#a-ctrl-c-that-lands-while-records-are-written-before-a-fork-is-ignored)).
- Two hosts that append to one log on NFS can write over each other's lines: give each host a `programName` or a log folder of its own ([known](docs/limitations.md#two-hosts-that-append-to-one-log-can-write-over-each-others-lines)).
- With `fork`, a pool that is made before a second logger of one `programName` writes that one's lines into the first one's log: make the pool after the logger ([known](docs/limitations.md#a-forked-pool-keeps-the-log-that-was-open-when-it-was-forked)).

Disable file logging:

```python
tl = teeLogger(noLog=True)
```

## Configuration

| Parameter | Default | Description |
|-----------|---------|-------------|
| `systemLogFileDir` | `'.'` | Root directory for log folders; on failure falls back to a private `teeLogger-<uid>/` (mode 0700) under the system temp dir, and where that cannot be made either, to stderr |
| `programName` | caller file name without extension | Log file prefix and stdlib logger name (see below) |
| `suppressPrintout` | `not stdout.isatty()` | Hide console output from `tee*` / `printTable`, the `Log file:` banner and the cleanup's lines; file-only methods never print |
| `disable_colors` | auto | Plain `[LEVEL] msg` output instead of ANSI colors; by default only when the stream is not a terminal |
| `callerStackDepth` | `-1` | Auto-resolve direct caller; use `0+` for manual stack offset |
| `in_place_compression` | `None` | `zstd`/`zst`, `xz`/`lzma`, `gzip`/`gz`, `bz2`/`bzip2`, in any case, or `True` (first available, in that order) |
| `compression_level` | gzip, bz2, xz `1`; zstd `3` | gzip/bz2 `compresslevel`, xz `preset`, zstd `level` (xz presets 7–9 need hundreds of MB of RAM); a numeric string such as `'5'` is taken as the number; a level the backend refuses is reported at the start, and the default is used |
| `flush_interval` | `30` | Max seconds before compressed records reach disk; a WARNING+ is written at once when none was written at once in the last `flush_interval` seconds, and each one in the cases listed above (a child forked after the import, a multiprocessing worker, an infinite or NaN interval, a flusher thread that could not be started); `0` = every record, `float('inf')` or NaN = only on each WARNING+, per 1 MiB of records, and at close |
| `binary_mode` | `True` | Uncompressed logs: `\n` line ends, and a character the encoding lacks is escaped; `False` writes as a text file does (the platform's line ends; a record the encoding cannot hold is dropped with a logging error). Compressed logs are always binary |
| `compressLogAfterMonths` | `2` | Archive day-folders older than N months (`0` or less = off) |
| `deleteLogAfterYears` | `2` | Delete day-folders older than N years (`0` or less = off) |
| `noLog` | `False` | Disable file logging |
| `fileDescriptorLength` | `15` | Width of `file:line` in log records: the file name is shortened to fit, the line number never |
| `encoding` | `'utf-8'` | Log file encoding; `'locale'` is the locale's. A byte order mark (`utf-16`, `utf-32`, `utf-8-sig`) goes at the start of a new file, not before each record (writers that start a file together can each write one, rarely none). An unknown name is reported at the start, and the log is written in utf-8 |
| `collapse_single_day_logs` | auto | One file per day when compressing in-place |
| `log_dir_mode` | `None` (the umask's) | Mode, less the umask, of every folder Tee_Logger makes, missing parents too: `0o700` keeps the logs in them, and the archives it makes of them, readable by their owner alone. A string is octal (`'0700'`); a value that keeps the owner out, such as `700` without the `0o`, is reported at the start, and `0o700` is used. A folder that is there keeps its mode, and log files have the umask's. On Windows only `0o700` has an effect, from Python 3.13 (3.12.4, 3.11.10) |

Per-call override: `tl.info('msg', callerStackDepth=3)`.

### Shared logger name

`programName` is passed to `logging.getLogger(programName)`. A second `teeLogger` with the same name reuses that logger and **replaces** the previous file handler so only one active log file is attached. That is intentional (one live log per name). Use distinct `programName` values if two components need independent log files at the same time.

### Worker processes

A logger can be handed to a worker process, as an argument or inside another object: its lines go to the parent's log file, with every start method of `multiprocessing` (from Python 3.7; 3.6 cannot pickle a logger, and says so). A worker on another host (a framework for clusters can hand it a logger too) writes a file of its own beside that one, with the host's name in it. A worker that cannot write there says so on stderr and logs in the fallback folder. After a midnight, each process of an uncompressed log can begin a file of its own in the new day's folder. What a program sets on `tl.logger` by hand (a level, a handler of its own) stays in its process, but for a forked worker.

A worker, too, has one live log per name. Where it makes a logger of that `programName` itself, the lines go to that one's log. With `spawn` and `forkserver` what the script does outside `if __name__ == '__main__':` runs again for the workers, so a logger that is made there is made again. Where such a worker is handed several loggers of one name, as a pool's can be, the newest has the log.

Copies, and loggers loaded from a pickle file, work alike: where the process has made a logger of that `programName`, they log to its file; else they open the file that the pickle names, or, on a later day, a new one in that day's folder.

## Log layout

```
MyApp_log/
├── MyApp_latest.log          # symlink to active log (Unix); .zst/.xz/.gz/.bz2 suffix when compressed
├── 2024-11-30.tar.xz         # archived day-folder
└── 2025-02-10/
    └── MyApp_2025-02-10_01-33-26.log
```

A process that runs past midnight closes its file and continues in the new day's folder; the first line there names the file it continued from. Records logged once Python is finalizing (from a `__del__` at the end of the exit) go to the file in use, past midnight too. An `atexit` callback runs earlier, so its record after midnight still moves to the new day's file, but the exit does not wait for the day's cleanup that starts: an archive cut short leaves its day-folder, logs intact, in a `.compressing-<pid>` folder, which waits for the usual rule below: once it is a day old, a cleanup archives it as any day-folder past `compressLogAfterMonths`.

Neither a log file nor its day's folder is opened through a symlink (except on Windows), so a link planted in the log folder cannot redirect writes to another file or folder (the log folder itself may be a link). Still, avoid pointing `systemLogFileDir` (or running with the default `.`) at a directory other users can write to ([known](docs/limitations.md#a-log-folder-that-other-users-can-write-in-or-replace-is-not-safe-from-them)).

The logger's own messages (the `Log file: …` banner, what a cleanup does, fallbacks and failures) go to **stderr**, so they never mix into a tool's piped stdout. The banner and what a cleanup does are hidden when `suppressPrintout` is on, failures are not.

Log line format:

```log
2025-02-10 01:33:26,623 [INFO    ] [MyApp:42      ] message text
```

## Caller stack depth

With the default `callerStackDepth=-1`, `teeLogger` skips its own frames and records the **direct caller** — your code or your wrapper, not internal `Tee_Logger` methods.

```python
def my_wrapper(msg):
    tl.info(msg)          # log shows this line

def business():
    my_wrapper('hello')   # log shows my_wrapper, not business
```

Use a non-negative `callerStackDepth` or a per-call override for advanced tuning.

## Log maintenance

On initialization and at each midnight rollover, `{programName}_log/` is scanned for `YYYY-MM-DD` folders (age comes from the folder name):

1. **Delete** folders and archives older than `deleteLogAfterYears`
2. **Compress** folders older than `compressLogAfterMonths` to `.tar.xz`

Folders with a file modified in the last 24 hours are left alone, in case another process is still writing there. A folder beside its own archive, such as one unpacked to read, is not compressed again: an archive is never replaced (on a file system without hard links, two cleanups at the very same instant still can). A name that is no day's (`notes`, or `2020-13-45`, which is no date) is left alone. Nothing is deleted while no day but today is of the last `deleteLogAfterYears` years (400 days for a shorter limit), as that is what a clock that is years ahead looks like: a warning says so, and a start on a later day within that time deletes as usual. The work runs in a background thread (at midnight the scan too); the program exits only after an archive in progress is finished, except one that an `atexit` callback's record starts at midnight (see above). `cleanup_old_logs()` runs the same maintenance synchronously.

Nobody can read an archive who could not read every log and folder in it (except on Windows): one log of mode `0600` among open ones closes the whole archive to all but its owner. Of ACLs only Linux's POSIX ones count, not those of macOS or NFSv4: what only such an ACL closes, close by its mode too. Where `chmod` takes a file's NFSv4 ACL away (GPFS by default), an archive has none. When root archives a day that is one user's, and the archive is not open to all, it goes to that user. (No archive is given to id 65534, which is `nobody` or `nogroup`.) Users and groups that a rootless container or a systemd unit with `PrivateUsers=yes` shows as one `nobody` count as one: `chmod 600` a log that only some of them may read. Nobody else can give a file away: in a log folder that several users share, an archive of closed logs belongs to the user whose program made it, and the others read it through the group, where all that is closed in it has one group that may read it, the program's umask and `log_dir_mode` let that group read, and that user is in this group or the log folder is setgid to it. Where an ACL does not let the same people read all that is closed in the day, and new files in the log folder, the archive stays its owner's alone.

Compression runs in the program itself, with Python's `lzma`: on one core, with about 110 MB of memory. Real logs went at 5 to 50 MB a second, so a day of 500 MB takes 10 seconds to 2 minutes. With gevent's patched threads (`monkey.patch_all()`), the event loop stands still for that long: set `compressLogAfterMonths=0` there, and compress from a program without the patch. A Python built without `lzma` uses the system's `xz`, and free disk space for the day's size. A symbolic link in a day's folder is stored as a link, and a cleanup reads, moves and writes nothing behind one in the log folder, whoever puts it there and whenever (except on Windows).

Archiving is safe against crashes and concurrent cleanups: the folder is first renamed to `YYYY-MM-DD.compressing-<pid>/`, the archive is written to a temporary file, flushed to disk (fsync) and given its name, the directory is flushed too, and only then is the folder deleted. If archiving or the flush of the archive fails, or the day has an archive by then that differs, the folder is put back; if the directory flush fails, the claim stays with the logs in it; a claim left by a crashed process is picked up again after 24 hours, or, where its day has both an archive and a folder, once that folder is gone.

## API reference

Full docstrings and examples live in the module:

```bash
python -c "import Tee_Logger; help(Tee_Logger.teeLogger)"
```

Logging methods (all accept `callerStackDepth=`):

| File only | File + console |
|-----------|----------------|
| `debug` | `teedebug` |
| `info`, `ok` | `teeprint`, `teeok` |
| `warning` | `teewarning` |
| `error` | `teeerror` |
| `critical` | `teecritical` |
| `exception` (adds traceback) | `teeexception` (traceback in file, one-line summary on console) |
| `log(msg, level)` | `teelog(msg, level)`, `printTable(data)` |

A `level` is a name that `logging` knows, in any case (`'error'`, `'WARN'`, `'fatal'`), one that `logging.addLevelName` made, or a number (`logging.ERROR`). Anything else is logged as INFO, and a number from 1 to 9 as DEBUG.

Public helpers: `abbreviate_filename`, `pretty_format_table`, `printWithColor`, `getCallerInfo`, `compress_folder`, `teeLogger`.

## Testing

Primary entry point (pytest, including doctests in `src/Tee_Logger.py`):

```bash
uv sync --extra dev
uv run pytest
```

Secondary entry points:

```bash
python src/Tee_Logger.py --test
python src/Tee_Logger.py -V
```

CI runs on Python 3.9, 3.11, 3.12, and 3.14, plus 3.6 in a `python:3.6` container.

## Upgrading to 6.61 from 6.60

- **Upgrade if your code calls `compress_folder()` itself** on folders it names, above all on a Mac, a FAT or an SMB volume: a folder is removed only once its logs are in an archive, and no archive is replaced, however the file system writes the names (on one without hard links, two cleanups at the same instant still can). The cleanup that `teeLogger` runs works on date names and needs nothing.
- A `YYYY-MM-DD.compressing-<pid>` without its day's folder is removed only when all in it is a cleanup's own temporary files. Else it is kept, and each cleanup says so on stderr, until it is older than `deleteLogAfterYears` and is deleted like any other day: move what is in it where you want it, and remove it.
- A record that a program builds itself without a file name or a line number (`logging.LogRecord(..., None, None, ...)`) is written with `?` in their place, where it raised a `TypeError` in the program. Nothing to change.

## Upgrading to 6.60 from 6.59

- A day that was there twice could lose the logs of one of the two. Beside the `2025-06-01.compressing-<pid>` that a killed cleanup had left, there was a new `2025-06-01`: put back by hand, or made under a clock that repeated the date. Up to 6.59 both were archived under one name, and the second archive replaced the first. To tell: your logs have `Compressing log dir 2025-06-01 as …` twice, then `Compressing log dir 2025-06-01.compressing-…`; `tar -tvf` shows what is left. Now an archive is never replaced: the second folder stays beside it until it is old enough to be deleted (a line on stderr, or `Skipping ... as its archive is there` in the log, names it). Nothing to change.
- `compress_folder()`, where your own code calls it, returns False for a day whose archive is there and is not byte for byte what it would write now (other logs, an empty or cut file, or one made by another Python or `xz`), and leaves both. It replaced the archive: remove that one first if you mean to.
- With a `fileDescriptorLength` of 13 or less, a long line number is shown as it is, and the file name gets shorter for it: `A:12345`, where 6.59 had `app:MDk=` (at 8, from line 10,000 on). At the default of 15 nothing changes.

## Upgrading to 6.59 from 6.58

Look at these first:

- A logger handed to a worker process that `multiprocessing` starts with `spawn` (macOS, Windows) or `forkserver` (Linux, from Python 3.14) writes to the parent's log file. Up to 6.58 such a worker's lines were in no log, without a word (its warnings and errors went to stderr). If you made the worker send its records to the parent by a handler of your own on the logger of that `programName`, take that out, or they are in the log twice; one on the root logger gets them no longer, as in the parent. A logger loaded from a pickle file, in a process that has none of that name, now opens a log file too (one with the host's name in it, where 6.58 or older made the pickle): see [Worker processes](#worker-processes).
- `log(msg, level)` and `teelog(msg, level)` take a level by any of its names: `'ERROR'`, `'warn'`, `'fatal'`, `logging.ERROR`. Up to 6.58 all but the five names in lower case were logged as INFO, and `teelog` with a number could raise an `AttributeError`. What reads the log for errors will find more of them. Nothing to change.
- The cleanup's lines (`Compressing log dir …`, `Deleting log dir …`) go to stderr, as every message of the logger's own; up to 6.58 they went to stdout, among a tool's output. As before, they show only where stdout is a terminal, or with `suppressPrintout=False`; the log always has them. Nothing to change, unless something reads them there.
- Nothing is deleted while no day but today is of the last `deleteLogAfterYears` years (400 days for a shorter limit). Up to 6.58, one start while the clock was years ahead deleted all logs of the program. Set such a clock right the same day: from the next day on old logs go as usual. A program that runs less often than that keeps its old logs: delete them by hand.

Also mended, with nothing to change:

- A program could hang as it ended, where something logs very late (an object's `__del__`): Python had cut a thread in the middle of its logging, the one that writes a compressed log or a daemon thread of the program's own, and the late line waited for it. In programs made to meet this, half of the runs and more never ended.
- Where the clock change skips midnight (Chile, Cuba, Egypt, Lebanon, the Azores) and Python runs on musl (Alpine), every log call in the hour before raised a `RecursionError`.
- The private folder under the system temp dir, where a program logs that cannot write in its log folder, is closed to other users. If your programs log there, upgrade.
- A program that finds no folder at all to write in, no temp folder either, or whose current folder was removed, logs to stderr or in the fallback folder. It ended with an error as its logger was made.
- A negative `deleteLogAfterYears` or `compressLogAfterMonths` means never, as `0` does. It took every day but those written to in the last 24 hours.
- A cleanup no longer puts a day that was unpacked beside its archive over that archive when a network file system fails at the wrong moment; it asks only for the folders that are due whether it may write there; and it no longer calls one "not writable" that another program's cleanup has just taken.
- A second logger of one `programName`, made while other threads log, loses none of their lines. Up to 6.58 those of the instant between the two log files were in neither.
- A Ctrl-C during the switch at midnight, in a program that goes on, leaves the switch to the next record. Up to 6.58, `tl.logFileName` then named a file that was not there, until the next midnight.
- `in_place_compression` takes `'gz'`, `'bzip2'` and any case (`'XZ'`), `systemLogFileDir=Path('/dev/null')` means no log file as the string does, and a table with colored cells lines up.

## Upgrading to 6.58 from 6.57

- Nobody can read an archive who could not read every log and folder in it (except on Windows; of ACLs only Linux's POSIX ones count). Up to 6.57 an archive was as open as the umask lets a new file be: a log or a day that was closed by hand, or made under another umask, came out open to other users of the machine. An archive that is there keeps its mode: `chmod 600` one that holds a closed log or folder (`tar -tvf` shows the modes they had). Nothing changes where a day's logs and folders are the archiving user's own and just as open as new ones there would be. Elsewhere an archive can now be closed to a group that could read the logs: [Log maintenance](#log-maintenance) says when, and `chmod` opens it (after a `chgrp` where it did not get the logs' group). When root archives a day that is one user's, and the archive is not open to all, it goes to that user, who could be kept out of it before.
- Where a day's logs or folders have another owner or group than the program's new files, and the archive is not open to all, a cleanup can now try to give the archive that owner or group (`fchown`). A systemd unit that filters this call (`SystemCallFilter=~@privileged` or `~@chown`) ends the program at it: add `SystemCallErrorNumber=EPERM` there. Where all of them have the owner and group that the program's new files get, there is nothing to change.
- `cleanup_old_logs()` no longer raises `FileNotFoundError` when another program's cleanup takes a day away at that moment: the other days are done. A log folder that cannot be listed is reported on stderr, as at the start. Nothing to change.
- A folder named like a date that is not one (`2020-13-45`) is still left alone, now without an error on stderr at each start and midnight. Nothing to change.
- On Lustre, a write to a log now waits while another program has a group lock on the file, as `lfs migrate` has while it moves one. Since 6.42 such a write could fail, and the record, or a compressed log's batch, was lost with a logging error. (From reading Lustre's source and ours, not run on Lustre.) Nothing to change.
- On Python 3.6 and 3.7.0 to 3.7.1, a record that falls back to stderr is written with its line end at once, as on later Pythons. Nothing to change.

## Upgrading to 6.57 from 6.56

- A cleanup reads, moves and writes nothing behind a link in the log folder, also one that is put there while it works. Up to 6.56, where other users could write in the log folder, in a folder in it or in the one that holds it, they could read files that only the user the program runs as can read; a sticky bit on the log folder did not stop them. Where only that user can write in all of these, there is nothing to change. Where others can, the upgrade alone does not make it safe: keep the log folder that user's own and closed (`chmod 700 MyApp_log`), in a folder that others cannot write in. Windows is as before.
- A day's folder that is a link gets no new log (except on Windows): Tee_Logger then logs as it does where it cannot write. The log folder itself can still be a link.
- Archives are made in the program itself, no longer with the system's `tar` and `xz`, and hold the same logs. This takes one core and about 110 MB of memory. Where `xz` is 5.6 or later, which used every core, a large day takes longer (500 MB of made-up lines of random words: 203 seconds, not 25, on 32 cores; 500 MB of a backup tool's real logs took 10 seconds), and a program that ends meanwhile waits for it, as before. A Python built without `lzma` still uses `xz`, and needs free disk space for the day's size while it works. Nothing to change.
- Three rare states no longer lose a day's logs: an error of a network file system as a cleanup begins; two programs with one pid, in containers that share a log folder, that finish an interrupted cleanup at once; and a system `tar` that is killed without a word in a program that ignores SIGCHLD. A log that is written to while a cleanup reads it now puts its day back for a later cleanup; up to 6.56, lines written then could be lost. Nothing to change.

## Upgrading to 6.56 from 6.55

- A day-folder beside its own archive is left alone until it is old enough to be deleted: remove one that you unpacked when you are done with it. If you changed a log in it and want the day archived again, remove the archive instead, once the folder holds the whole day. Up to 6.55 a cleanup archived it over that archive: whoever unpacked one log of an archived day in the log folder, to read it, lost the day's other logs at the program's next start. Nothing to change.

## Upgrading to 6.55 from 6.54

- New: `log_dir_mode`, the mode of the folders Tee_Logger makes: with `log_dir_mode=0o700` only their owner can read the logs in them, and the archives it makes of them. A folder that is there keeps its mode, today's too if an earlier run made it: where a program has logged before, run `chmod 700 MyApp_log` once, which closes everything in it. Without the parameter nothing changes.
- A cleanup writes each archive to a new file that it makes itself. Up to 6.54, where another user could write in the log folder, a link left there could make it write over another file. Nothing to change.
- A `tar` that fails with a message is no longer taken for done in a program that ignores SIGCHLD (some daemons do), where Python cannot read its exit code: with a full disk, a cut archive could take the place of a day's logs. After a `tar` that prints anything on stderr, Python's `tarfile` now makes the archive, with a line on stderr. Nothing to change.

## Upgrading to 6.54 from 6.53

- A Ctrl-C, or a signal handler's `sys.exit()`, that landed while Tee_Logger started one of its threads (a compressed log's timer, the cleanup of old logs) could be lost: `release unlocked lock` was reported and the program went on. It now comes out of the call that started the thread. Nothing to change.

## Upgrading to 6.53 from 6.52

- On Python 3.7 and later, a child forked through `os.fork()` that gets the importer's pid back after the pids wrap (the child of a daemonized program, once its launcher has exited) writes each warning at once, as every other child forked after the import does. 6.52 took it for the importer, so its later warnings could wait, and one that ended in `os._exit` could lose them. On Python 3.6, which has no at-fork hooks, such a child can still be taken for the importer (see the 3.6 entry in [docs/limitations.md](docs/limitations.md)).
- Children forked after Tee_Logger was imported, and multiprocessing workers, still write each warning at once, so their logs keep 6.52's size (a known limitation; see [docs/limitations.md](docs/limitations.md)). Nothing else an operator sees changes, and nothing to change.

## Upgrading to 6.52 from 6.51

- A record logged while Python exits, after `logging.shutdown` closed the log (such as one an object's `__del__` logs as the program ends), is written to the log, in every kind of log. 6.51 printed a `--- Logging error ---` traceback on stderr for it (`import of io halted`) and lost the record; 6.40 lost it from a binary log and raised the error into the caller. `teeexception` there now prints its line too; 6.51 raised an import error into the caller instead. Nothing to change.
- Records logged once Python is finalizing (from a `__del__` at the end of the exit) stay in the file in use, past midnight too. 6.51 switched to the new day's file there, which lost the record with a traceback, and earlier in the exit started the day's log cleanup in a thread: Python 3.12 and later refused it (`Failed to start the cleanup` on stderr), and on 3.8 to 3.11 the process never exited. The next start makes the new day's file and does the cleanup. A record from an `atexit` callback still switches, as in 6.51. Nothing to change.
- A compressed log writes a `WARNING` or above at once only when none was written at once in the last `flush_interval` seconds (default 30); later ones wait up to `flush_interval` seconds, as other records do. 6.51 wrote each one as a member of its own, which made a log with many warnings or errors much larger.
- The size, on short runs that log 50 errors each: an xz log 1.2 to 1.3 times 6.40's, where 6.51's was 11 to 12 times; 1.6 times with the errors spread over a minute.
- A run that is killed, or that ends in `os._exit` or an `os.exec*` call, still keeps its first warning or error and everything before it. It can now also lose the later ones of its last `flush_interval` seconds, as it could lose INFO lines.
- To keep them, a program that ends in `os._exit` or `os.exec*` (or the child of a bare `os.fork()` that imports Tee_Logger only after the fork) calls `logging.shutdown()` first.
- Each one is still written at once, as in 6.51: in a child forked after Tee_Logger was imported and in a multiprocessing worker, which can end without exit hooks (so their logs keep 6.51's size); with `flush_interval=float('inf')` or NaN; and once the flusher thread could not be started. `0` writes every record.

## Upgrading to 6.51 from 6.50

- An unknown `encoding` (a slip such as `utf-8-bom` for `utf-8-sig`) is reported once at the start (`Unknown encoding 'utf-8-bom', using utf-8 instead`, on stderr), and the log is written in utf-8 in the log directory. 6.50 printed `unknown encoding: ...` twice with two lines about the log directory, left an empty day folder in the log directory and in the private fallback one, and sent the records to stderr only. Nothing to change.
- A `compression_level` the backend refuses is handled the same way: reported once at the start (`gzip refuses compression_level 10 (...), using 1 (the default) instead`), and the log written at the default level. 6.50 had no log file then, with the same start lines and empty day folders; so `compression_level=10` with `in_place_compression=True` worked on Python 3.14 (zstd) and left no log file on 3.13 and older (xz, whose presets are 0 to 9). A numeric string such as `'5'` is taken as the number, as `flush_interval` takes `'30'`; 6.50 refused it. Nothing to change.
- `tl.encoding` is the encoding the log is written in: for `encoding='locale'` the locale's encoding (such as `'UTF-8'`), where 6.50 kept `'locale'`, and `'utf-8'` for an unknown name. A name Python knows stays as given. Only a program that reads `tl.encoding` back sees this.

## Upgrading to 6.50 from 6.49

- In a binary (the default) or compressed log, an `encoding` with a byte order mark (`utf-16`, `utf-32`, `utf-8-sig`) writes it at the start of a new file (in a compressed log, in its first member), as a text-mode log does, and no longer before every record: a 6.49 log read back as text had an invisible U+FEFF at the start of each line after the first. Writers that start a new file together can still each write one. Lines written before keep theirs. Nothing to change.
- In binary and compressed logs too, `encoding='locale'` is the locale's encoding, and an unknown `encoding` is reported at the start (`unknown encoding: ...`) and records go to stderr; 6.49 opened an empty log and failed each record with a logging error. A `teeLogger.BinFileHandler` of one's own in binary mode (`'ab'`) with no encoding writes in a text file's default encoding, as in text mode; 6.49 failed each record. Nothing to change.
- On Python 3.11 and later, `encoding='locale'` is the locale's own in Python's UTF-8 mode too (the default from 3.15), as for a text file and as in 6.48; 6.49 wrote utf-8 there. With `LC_ALL=C` that is ASCII: a text-mode log (`binary_mode=False`) drops a record with any other character, with a logging error, and the other logs escape it. For utf-8, leave `encoding` out.

## Upgrading to 6.49 from 6.48

- With `binary_mode=False`, a signal handler that logs to a plain (uncompressed) log no longer loses its record, with a `reentrant call` traceback, when the signal lands while the main thread writes the log: a text-mode log is written unbuffered too, each line encoded as the text layer did (line ends, strict errors, one byte order mark for `utf-16` or `utf-8-sig`). On a full disk it now drops each record it cannot write and cuts back a partial line, as a binary plain log does since 6.48; 6.48 kept the first 4 to 128 KiB of them in its buffer. An unknown `encoding` now reports `unknown encoding: ...` (6.48: `[Errno 9] Bad file descriptor`). Nothing to change.
- A signal handler that logs the first record after midnight while the main thread writes to stdout no longer stops that day's log cleanup with `Failed to scan ... reentrant call` on stderr: at midnight the cleanup thread now scans the log folder too, so the record only starts it. The cleanup's lines (`Compressing log dir ...`) name `Tee_Logger` as their caller, and at midnight can come after the record that crossed it. Nothing to change.
- The cleanup thread is never a daemon, so a program whose daemon thread began a cleanup (its first record after midnight, or a `teeLogger` it made) now waits at exit for the archive in progress, as for any other thread's. With `binary_mode=False`, `encoding='locale'` now also works on Python 3.6 to 3.9. Nothing to change.

## Upgrading to 6.48 from 6.47

- A signal handler that logs to a plain (uncompressed) log no longer loses its record, with a `reentrant call` traceback, when the signal lands while the main thread writes the log: a binary plain log (the default) is written unbuffered. `binary_mode=False` still can (planned for 6.49). On a full disk a record that cannot be written is dropped and reported, as a compressed batch is; 6.47 kept the first few KiB of them until the disk had room.
- Records logged through the stdlib logger of `programName`, or a child logger of it, switch to the new day's file at midnight, and are written with their caller (`[file:line]`); 6.47 kept them in the previous day's file until a teeLogger method ran, and dropped a record without teeLogger's caller field with a logging error. Nothing to change.

## Upgrading to 6.47 from 6.46

- A Ctrl-C, or a signal handler that calls `sys.exit()`, that lands while the main thread compresses a batch no longer loses it: the batch is written at exit. Once its write has started, it is not written again.
- Two threads could hang at local midnight when one logged from inside another log call (a `__str__` that logs, or a signal handler that logs) while the other switched to the new day's file. Fixed: the switch now takes only the log handler's own lock. Nothing to change.

## Upgrading to 6.46 from 6.45

- Python 3.6 to 3.9 only: a record logged while a signal handler that also logs interrupted it could be lost, or written twice, in a compressed log (about one in 2,000 to 7,000 handler calls in a program that logs without pause). Fixed; the race never damaged a file, and 3.10 and later did not show it. Nothing to change.

## Upgrading to 6.45 from 6.44

- Packaging only: the license is declared as the SPDX expression `GPL-3.0-or-later` (no license classifier), so building from source needs setuptools 77.0.1 or later, which needs Python 3.9 or later. The code is unchanged. pip 9 (EL7, EL8) still installs the wheel; its `pip show` prints `License: None`, as it cannot read the new field.
- Compressing a day's logs flushes the archive to disk before it is renamed into place, and the log directory after, before the day's logs are deleted. Before, a crash or hard reset before the kernel wrote the archive back, often tens of seconds after a compression, could leave an empty or short `.tar.xz` and no logs (possible on XFS, and on ext4 for a new name). Where the file system cannot sync (some FUSE mounts), or the directory cannot be opened for it (a mode 0300 directory), or on Windows, the flush is skipped, as before. A disk that refuses the flush keeps the logs and reports `Failed to sync` or `Failed to compress folder` on stderr; a later cleanup tries again.

## Upgrading to 6.44 from 6.43

- Compressed logs are written as one whole gzip member (xz or bz2 stream, zstd frame) per flush. In 6.43 a gzip or zstd log could not be read past the point where a run was killed, once a restarted run or a second process with the same `programName` appended to the same day's file; such a file now stays readable. The cost: gzip and zstd logs with frequent `WARNING`+ records, or with `flush_interval=0`, are larger (see the limitations above). xz and bz2 logs are unchanged.
- A compressed batch that cannot be written (a full disk) is dropped and reported each time it fails; a partial write is cut back so later records stay readable.
- `binary_mode=False` no longer affects compressed logs.
- `teeLogger.GZipFileHandler`, `BZ2FileHandler`, `XZFileHandler` and `ZSTDFileHandler` are gone; one internal handler writes all four formats. `teeLogger.BinFileHandler` stays.
- `flush_interval` is taken with `float()`: `'30'` now means 30 seconds (6.43 raised `TypeError`), and NaN means "only on `WARNING` and above and at close" (6.43 raised `ValueError`).
- Console lines go through `print()` again, still with each whole line in one write, so a program that replaces `builtins.print` sees them.
- At midnight the log handler switches to the new day's file itself. A signal handler that logs while its thread holds `logging`'s own lock can no longer deadlock with another thread's midnight switch.
- A `logging.FileHandler` you attach yourself to the logger named `programName` is no longer closed when another `teeLogger` of that name is made.
- If the background flusher cannot be started, it is not tried again (6.43 retried once per interval).
- Compressed records still waiting when the process forks are written before the fork (Python 3.7+; 3.6 has no at-fork hooks), so a daemon's parent leaving with `os._exit` no longer drops them. A child no longer writes the parent's waiting records a second time, and starts a flush timer of its own. A multiprocessing worker writes its last records when it ends, also when it imports Tee_Logger only once it runs. 6.43 duplicated such records, or corrupted gzip and zstd logs, and lost a worker's last ones. A program that forks often while records wait gets one more compressed member per fork. A child forked while another thread was switching to the new day's file no longer hangs on that switch's lock at its own next midnight (on 3.6, see the limitation above).
- The `tee*` methods log to the file before they print, so a console that fails (`prog | head -1`) no longer loses the record from the file; the error is still raised.
- A compression level the backend refuses is reported by name (`gzip refuses compression_level 10 (...)`).
- A day-folder named like a date that is not one (`2020-13-45`) is skipped with a message, instead of being aged by its mtime.
- The stderr fallback uses the stdlib `StreamHandler`.

## Upgrading to 6.43 from 6.42

- When a compressed log file will use it (`in_place_compression` set, `noLog` off, and a log directory other than `/dev/null`, `/dev/stdout` or `/dev/stderr`), `flush_interval` must be a number: NaN raises `ValueError` and a non-number (`None`, `'30'`) raises `TypeError` when the logger is made, and the value is kept as a float. 6.42 accepted them: `None` and `'30'` then printed a logging error for every record below WARNING, and NaN kept its flusher thread busy on a CPU core while records reached disk only on WARNING and above and at close. Otherwise the value is still not checked.
- `flush_interval=float('inf')` no longer prints a traceback from the flusher thread; compressed logs then reach disk on WARNING and above and at close, as in 6.42.
- Console and diagnostic lines are written with one `write()` each instead of through `print()`, so lines from several threads no longer interleave, and a program that replaces `builtins.print` no longer changes tee-logger's output.
- Fixed: a failed background flush is reported once instead of stopping the flusher for good (gzip and zstd then retry it; with xz and bz2 the records of the stream that failed are still lost); a failed close of the old log at midnight, or a stderr that cannot be written, no longer makes a log call raise or leaves the logger without a log file; records other threads log during the midnight switch are no longer lost; a signal handler that logs while its own thread is rolling the log over at midnight no longer deadlocks the process.

## Upgrading to 6.42 from 6.40 or earlier

- The default `programName` drops the file extension: `myscript.py` now logs to `myscript_log/` instead of `myscript.py_log/`. Pass `programName='myscript.py'` to keep the old folder, or move it.
- `in_place_compression=True` picks zstd on Python 3.14+ (previously always xz), so the file suffix may change.
- `compression_level` now takes effect; it was silently ignored before.
- The `Log file:` banner and other internal messages moved from stdout to stderr.
- `python-dateutil` is no longer a dependency.
- When the log directory is not writable, logs fall back to `$TMPDIR/teeLogger-<uid>/` instead of `/tmp` directly.

## License

GPL-3.0-or-later
