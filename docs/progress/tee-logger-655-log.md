# tee-logger 6.55: its row as it stood at the release

Moved here word for word from docs/progress.md on 2026-12-24.

### tee-logger 6.55 (after 6.54)
- **A parameter for the mode of the log folders that tee-logger makes,** for a program whose logs should be readable by its owner alone; it holds for each folder tee-logger makes itself, also the one made anew at midnight or after the log folder was removed while the program runs. The default stays as today. State: built (feat/655, 146fad9, 2026-12-24): `log_dir_mode`, for the folders and for the archives made of them, and each archive is written to a new file of its own. Reviewed twice and read once more, all mends taken (the last: a `tar` that failed is not taken for done in a program that ignores SIGCHLD); the suites pass on 3.14, 3.11, 3.9 and 3.6. The Mac showed one fault: its `tar` pads what it writes to its standard output, and Python's `lzma` module could not read such an archive (6.54's it can); mended (146fad9). Left: the suites and the Mac once more, the reader's last word, chief's OK for the push. From: chief's decision C1245, 2026-12-24, not the user's words.

