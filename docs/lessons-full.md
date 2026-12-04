# Lessons: full entries

Why this project's APIs, formats and agreed behaviours had to change. `lessons.md` has one line per
entry: read that first, and look entries up here by date and name rather than reading this whole. New
entries go last, in the same commit as the change:

```markdown
## YYYY-MM-DD <short name>
- Changed: ...
- Why we had to change: ...
- Original design was wrong because: ...
- Lesson: ...
```

## 2026-10-29 tee-logger: Compressed log handlers
- Changed: teeLogger.GZipFileHandler, BZ2FileHandler, XZFileHandler and ZSTDFileHandler removed; one internal handler writes each flush as a whole compressed member.
- Why we had to change: a stream kept open per file left the day's gzip/zstd log unreadable when a killed run's tail was followed by a restarted or concurrent writer, and a forked child copied the open stream.
- Original design was wrong because: it treated a shared, append-only file as one process's private stream, and exposed one class per format with format-specific constructor arguments (already broken once in 6.41).
- Lesson: anything appended to a shared file must be self-contained per write; expose the configuration (a backend name), not the classes behind it.

## 2026-11-25 tee-logger: Byte order marks
- Changed: binary and compressed logs write the encoding's byte order mark (`utf-16`, `utf-32`, `utf-8-sig`) at the start of a new file (a compressed log in its first member), where 6.49 and earlier put one before every record. Every handler resolves `'locale'` and checks the encoding when it is made, so an unknown name is reported at the start.
- Why we had to change: such a log read back as text had U+FEFF at the start of every line after the first, so a search for lines starting with the date found one; `'locale'` and an unknown name opened an empty log and failed each record with a logging error.
- Original design was wrong because: each record was encoded as a text of its own, so what an encoding writes once per text came with every record. Text mode got the once-per-file rule in 6.49 from the text layer it replaced; the other modes were never given it.
- Lesson: what an encoding writes once per text (a byte order mark) belongs to the file, not the record: encode each record without it and write it where the file is empty. Readers join a file's compressed members into one text, so there it goes in the first member only; a member stays self-contained as compressed data, not as text.

## 2026-11-25 tee-logger: An unknown encoding
- Changed: teeLogger checks `encoding` in its constructor, before any directory is tried. A name it refuses is reported once (`Unknown encoding 'utf-8-bom', using utf-8 instead`) and the log is written in utf-8. `tl.encoding` is the encoding the log is written in: the locale's name for `'locale'` (6.50 kept `'locale'`), `'utf-8'` for a name it refuses (6.50 kept the name); a name Python knows is kept as given. The handler classes, made on their own, still fail on an unknown name when they are made, as a text file's open does. A `compression_level` the backend refuses is checked the same way, in the constructor: reported once (`gzip refuses compression_level 99 (...), using 1 (the default) instead`), and teeLogger's default level for that backend used.
- Why we had to change: the name was checked where the log file's handler is made, inside the attempt to log to a directory. A slip such as `utf-8-bom` (for `utf-8-sig`) printed its error twice at the start, with "Failed to create log file! Trying a private directory under the system temp dir" and "Failed to create a fallback log file, logging to stderr", left an empty day folder in the log directory and in the fallback one, and the run had no log file. A refused `compression_level` did the same, and `compression_level=10` with `in_place_compression=True` worked on Python 3.14 (zstd) and left no log file on 3.13 (xz).
- Original design was wrong because: one `except` around making the directory and making the handler took a setting's failure for the directory's, so a failure that no directory can fix went down the fallback meant for one. And `tl.encoding` kept the text given, which named no codec for `'locale'` and the wrong one for a refused name.
- Lesson: check a setting where it is given, before the steps that use it, so a fallback meant for a step's own failure never runs for one that no retry of the step can fix; report it once and go on with the default, as an invalid `in_place_compression` already did. An attribute a caller reads back holds the value in use, not the text given.

## 2026-12-03 tee-logger: Warnings written at once
- Changed: a compressed log writes a WARNING or higher at once only when none was written at once in the last `flush_interval` seconds; later ones wait for the timer as other records do, so they reach the disk at most `flush_interval` seconds after the write before them. The README's promise from 6.41, "immediately for WARNING and above ... warnings and errors are already on disk", is now "the first warning or error is already on disk with everything before it". Each one is still written at once where nothing would write one that waits before the process ends: with no timer (an infinite or NaN interval, a flusher thread that could not be started), and in a forked child or a multiprocessing worker, which can end without exit hooks.
- Why we had to change: each write is a whole compressed member (an xz or bz2 stream, a gzip member, a zstd frame), and a member of five lines (583 bytes) takes 183 to 258 bytes where the same lines inside one stream take 19 to 34 (measured with the four backends at their default levels). A downstream job that logged 50 errors a run, every 5 minutes, reported its xz log at about 3.4 MB a day where 6.40 made 0.27 MB (the issue's own figures, about 12 times). Our runs of that workload (48 short runs, Python 3.11) measured 6.51's xz log at 11 times 6.40's, and 1.2 times now.
- Original design was wrong because: the promise was set by what a kill should leave on disk, with no count of what a write costs. From 6.41 each write of an xz or bz2 log finished a stream, and from 6.44 each write of any log was a member of its own, so a rule that wrote at once per record paid a whole member per warning, and a program that warns often paid it hundreds of times a run. What a killed run's reader needs is the first error and what led to it; later errors add little that a size cost per record is worth. The first build of 6.52 made every process wait, and a normal run lost errors: four children of a bare `os.fork()` that left with `os._exit` kept 4 of their 40, and `with Pool(4) as p: p.map(...)`, whose end kills the workers, as few as 1 of 40. Those ends are normal and skip exit hooks, so there a waiting warning is not the kill trade the change was chosen for.
- Lesson: a rule that writes at once per event pays a whole write per event; where a write has a fixed cost, bound the writes made at once by time (the first event of an interval in which none was written at once, the rest with the next batch) and promise the evidence that keeps (the first error and everything before it), not every event. First count the normal ends that skip exit hooks (`os._exit`, a pool that kills its workers): where a process can end that way, keep writing each event at once.
