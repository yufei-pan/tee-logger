import random
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from log_utils import close_tee_logger, count_members, find_log_files, make_tee_logger, read_log_text

BACKENDS = [None, "gzip", "bz2", "xz", "zstd"]
TIME_IN_NAME = re.compile(r"_\d{2}-\d{2}-\d{2}(?:\.|$)")


def _suffix_for(backend):
    return {None: ".log", "gzip": ".gz", "bz2": ".bz2", "xz": ".xz", "zstd": ".zst"}[backend]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("binary_mode", [True, False])
@pytest.mark.parametrize("collapse", [True, False, "default"])
def test_compression_roundtrip(tmp_path, backend, binary_mode, collapse):
    if backend == "zstd":
        pytest.importorskip("compression.zstd")
    kwargs = {
        "programName": f"cmp_{backend}_{binary_mode}_{collapse}".replace(".", "p"),
        "binary_mode": binary_mode,
        "in_place_compression": backend,
    }
    if collapse != "default":
        kwargs["collapse_single_day_logs"] = collapse
    tl = make_tee_logger(tmp_path, **kwargs)
    msg = f"payload-{backend}-{binary_mode}-{collapse}"
    tl.info(msg)
    from pathlib import Path

    path = Path(tl.logFileName)
    collapsed = tl.collapse_single_day_logs
    close_tee_logger(tl)

    assert path.exists()
    assert path.name.endswith(_suffix_for(backend))
    content = read_log_text(path)
    assert msg in content

    if collapsed:
        assert TIME_IN_NAME.search(path.name) is None
    else:
        assert TIME_IN_NAME.search(path.name) is not None


# "high" is a string that is no number: refused, as a number the backend refuses is ("5" is taken as 5, below)
REFUSED_LEVELS = [("gzip", 10), ("bz2", 0), ("xz", 99), ("zstd", 99), ("gzip", "high")]


@pytest.mark.parametrize("backend, level", REFUSED_LEVELS)
def test_a_level_the_backend_refuses_is_reported_once_and_its_default_level_used(tmp_path, monkeypatch, capsys,
                                                                                  backend, level):
    # checked in the constructor before any directory is tried, as an unknown encoding is. 6.50 checked it as the
    # log file's handler was made and took it for a directory that cannot be written: the error twice, with
    # "Failed to create log file! Trying a private directory ..." and "Failed to create a fallback log file", an
    # empty day folder in the log directory and in the fallback one, and records on stderr only.
    _skip_if_unavailable(backend)
    import logging

    import Tee_Logger

    shared = tmp_path / "shared"  # the system temp dir, where the private fallback directory goes
    shared.mkdir()
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(shared))
    tl = make_tee_logger(tmp_path, in_place_compression=backend, compression_level=level)
    start = capsys.readouterr().err
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    tl.info("still logged")
    close_tee_logger(tl)
    after = capsys.readouterr().err
    (line,) = start.splitlines()
    assert line.startswith(f"[WARNING] {backend} refuses compression_level {level!r} ("), start
    _module, _suffix, default_level, level_arg = Tee_Logger._COMPRESSION_BACKENDS[backend]
    assert line.endswith(f"), using {default_level} (the default) instead"), start
    assert "still logged" not in after and "Logging error" not in after, after
    assert handler._compress.keywords == {level_arg: default_level}
    assert "still logged" in read_log_text(tl.logFileName)
    days = [p for p in (tmp_path / (tl.name + "_log")).iterdir() if p.is_dir()]
    assert len(days) == 1 and Path(tl.logFileName).parent == days[0], (days, tl.logFileName)
    assert list(shared.iterdir()) == []  # the private fallback directory was never tried


@pytest.mark.parametrize("backend", ["gzip", "bz2", "xz", "zstd"])
def test_a_numeric_string_level_is_taken_as_the_number(tmp_path, capsys, backend):
    # a level from a config file or the environment, as flush_interval takes '30'
    _skip_if_unavailable(backend)
    import logging

    import Tee_Logger

    tl = make_tee_logger(tmp_path, in_place_compression=backend, compression_level="5")
    start = capsys.readouterr().err
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    tl.info("still logged")
    close_tee_logger(tl)
    assert start == "", start
    assert handler._compress.keywords == {Tee_Logger._COMPRESSION_BACKENDS[backend][3]: 5}
    assert "still logged" in read_log_text(tl.logFileName)


@pytest.mark.parametrize("kwargs", [{"noLog": True}, {"systemLogFileDir": "/dev/null"}], ids=["noLog", "null directory"])
def test_a_level_is_not_checked_when_no_log_file_is_written(tmp_path, monkeypatch, capsys, kwargs):
    # only a compressed log file uses it, so no check is made, and no warning given, when none is written
    import Tee_Logger

    calls = []
    monkeypatch.setattr(Tee_Logger, "_compressor", lambda *args: calls.append(args))
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", compression_level=10, **kwargs)
    close_tee_logger(tl)
    assert calls == []
    assert capsys.readouterr().err == ""


def test_a_refusal_with_no_text_names_its_type(tmp_path, monkeypatch, capsys):
    # a MemoryError has none: xz preset 9 under a memory limit. The default level is the route that works.
    import gzip
    import logging

    real = gzip.compress

    def compress(data, compresslevel=9):
        if compresslevel != 1:
            raise MemoryError()
        return real(data, compresslevel=compresslevel)

    monkeypatch.setattr(gzip, "compress", compress)
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", compression_level=9)
    start = capsys.readouterr().err
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    tl.info("still logged")
    close_tee_logger(tl)
    assert start.splitlines() == ["[WARNING] gzip refuses compression_level 9 (MemoryError), using 1 (the default) instead"], start
    assert handler._compress.keywords == {"compresslevel": 1}
    assert "still logged" in read_log_text(tl.logFileName)


@pytest.mark.parametrize("backend, level", REFUSED_LEVELS)
def test_a_compressed_handler_made_on_its_own_fails_on_a_level_its_backend_refuses(tmp_path, backend, level):
    # when it is made, before it opens its file, not at every flush (which would drop every record); a teeLogger
    # checks the level before it makes one
    _skip_if_unavailable(backend)
    import Tee_Logger

    with pytest.raises(ValueError, match=f"^{backend} refuses compression_level "):
        Tee_Logger._CompressedFileHandler(str(tmp_path / "mine.log"), backend, level)
    assert list(tmp_path.iterdir()) == []


def test_compression_level_accepted(tmp_path):
    tl = make_tee_logger(
        tmp_path,
        programName="cmp_level",
        in_place_compression="gzip",
        compression_level=3,
    )
    tl.info("leveled")
    close_tee_logger(tl)
    content = read_log_text(find_log_files(tmp_path / "cmp_level_log")[-1])
    assert "leveled" in content


@pytest.mark.zstd
def test_zstd_marker_path(tmp_path):
    pytest.importorskip("compression.zstd")
    tl = make_tee_logger(tmp_path, programName="cmp_zstd_mark", in_place_compression="zstd")
    tl.info("zstd-msg")
    close_tee_logger(tl)
    files = find_log_files(tmp_path / "cmp_zstd_mark_log")
    assert files[-1].name.endswith(".zst")
    assert "zstd-msg" in read_log_text(files[-1])


SRC = Path(__file__).resolve().parents[1] / "src"
CRASH_BACKENDS = ["gzip", "bz2", "xz", "zstd"]


def _child(tmp_path, backend, body, crash=True, **logger_kwargs):
    """Start a child that logs with ``body``, then dies via os._exit (no handler close, no atexit)
    or, without ``crash``, exits normally."""
    script = tmp_path / "child.py"
    script.write_text(
        "import os, sys, time\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "from Tee_Logger import teeLogger\n"
        f"tag = sys.argv[1]\n"
        f"tl = teeLogger(systemLogFileDir={str(tmp_path)!r}, programName='crash', "
        f"in_place_compression={backend!r}, suppressPrintout=True, "
        f"compressLogAfterMonths=0, deleteLogAfterYears=0, **{logger_kwargs!r})\n"
        + body
        + ("os._exit(17)\n" if crash else ""),
        encoding="utf-8",
    )
    return lambda tag="A": subprocess.Popen([sys.executable, str(script), tag], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _finish(proc, crash=True):
    _out, err = proc.communicate(timeout=60)
    assert proc.returncode == (17 if crash else 0), err.decode()
    return err.decode()


def _the_log(tmp_path):
    files = find_log_files(tmp_path / "crash_log")
    assert len(files) == 1, files
    return files[0]


def _run_and_crash(tmp_path, backend, body, **logger_kwargs):
    _finish(_child(tmp_path, backend, body, **logger_kwargs)())
    return read_log_text(_the_log(tmp_path))  # a crash leaves whole members only


def _skip_if_unavailable(backend):
    if backend == "zstd":
        pytest.importorskip("compression.zstd")


@pytest.mark.parametrize("backend", CRASH_BACKENDS)
def test_warning_flushes_everything_before_a_crash(tmp_path, backend):
    _skip_if_unavailable(backend)
    text = _run_and_crash(
        tmp_path,
        backend,
        "for i in range(300):\n    tl.info('info line %d' % i)\ntl.log('warning line', 'warning')\n",
    )
    assert "info line 0\n" in text
    assert "info line 299\n" in text
    assert "warning line" in text


@pytest.mark.parametrize("backend", CRASH_BACKENDS)
def test_only_the_first_warning_of_an_interval_is_written_at_once(tmp_path, backend):
    # The first WARNING or higher goes to disk at once with the records before it, so a killed run keeps
    # it; later ones within flush_interval wait for the timer, as INFO lines do. 6.51 wrote each as a member
    # of its own: runs that logged 50 errors each made an xz log 11 to 12 times 6.40's (issue #3).
    _skip_if_unavailable(backend)
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=3600)
    path = Path(tl.logFileName)
    tl.info("an INFO line before it")
    tl.error("the first error")
    text = read_log_text(path)
    assert count_members(path) == 1 and "an INFO line before it" in text and "the first error" in text, text
    size = path.stat().st_size
    for i in range(50):
        tl.info(f"info {i}")
        tl.error(f"later error {i}")
    assert path.stat().st_size == size  # no member added
    close_tee_logger(tl)
    text = read_log_text(path)
    assert count_members(path) == 2  # the rest in one member, at close
    assert text.count("later error") == 50 and "info 49" in text, text


@pytest.mark.parametrize("backend", CRASH_BACKENDS)
def test_runs_that_log_many_errors_write_at_most_two_members_each(tmp_path, backend):
    # issue #3's workload: short runs appending to the day's file, each 200 INFO lines and 50 ERROR lines
    # mixed; 6.51 wrote a member per error, 50 a run
    _skip_if_unavailable(backend)
    body = ("for i in range(200):\n"
            "    tl.info('%s info %d' % (tag, i))\n"
            "    if i % 4 == 3:\n"
            "        tl.error('%s error %d' % (tag, i // 4))\n")
    start = _child(tmp_path, backend, body, crash=False)
    runs = 4
    for run in range(runs):
        _finish(start(f"run{run}"), crash=False)
    path = _the_log(tmp_path)
    text = read_log_text(path)
    assert count_members(path) <= 2 * runs  # the first error at once, the rest at exit
    for run in range(runs):
        assert text.count(f"run{run} info ") == 200 and text.count(f"run{run} error ") == 50, text


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize("backend, tool", [("gzip", "gzip"), ("bz2", "bzip2"), ("xz", "xz"), ("zstd", "zstd")])
def test_a_killed_run_keeps_its_first_error_and_the_lines_before_it(tmp_path, backend, tool):
    # what an OOM kill or kill -9 leaves: the first error went to disk at once with the lines before it,
    # and the file reads clean with the system's own decompressor; later errors may wait for the timer
    _skip_if_unavailable(backend)
    if not shutil.which(tool):
        pytest.skip(f"no {tool} command on this system")
    body = ("for i in range(30):\n    tl.info('info line %d' % i)\n"
            "tl.error('the first error')\n"
            "for i in range(5):\n    tl.error('a later error %d' % i)\n    tl.info('a later info line %d' % i)\n"
            "os.kill(os.getpid(), 9)\n")  # SIGKILL
    proc = _child(tmp_path, backend, body, crash=False)()
    _out, err = proc.communicate(timeout=60)
    assert proc.returncode == -signal.SIGKILL, err.decode()
    path = _the_log(tmp_path)
    done = subprocess.run([tool, "-dc", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert done.returncode == 0, done.stderr.decode()
    text = done.stdout.decode()
    assert "the first error\n" in text and all(f"info line {i}\n" in text for i in range(30)), text


@pytest.mark.parametrize("backend", CRASH_BACKENDS)
def test_idle_tail_is_flushed_by_interval(tmp_path, backend):
    _skip_if_unavailable(backend)
    text = _run_and_crash(
        tmp_path,
        backend,
        "for i in range(50):\n    tl.info('quiet line %d' % i)\ntime.sleep(1.5)\n",
        flush_interval=0.3,
    )
    assert "quiet line 0\n" in text
    assert "quiet line 49\n" in text


@pytest.mark.parametrize("backend", CRASH_BACKENDS)
def test_a_restart_after_a_crash_keeps_the_log_readable(tmp_path, backend):
    # the second run appends to the day's file the killed one left behind
    _skip_if_unavailable(backend)
    body = ("for i in range(2000):\n    tl.info('%s line %d' % (tag, i))\n"
            "tl.log('%s warning' % tag, 'warning')\n"
            "for i in range(2000):\n    tl.info('%s unwritten %d' % (tag, i))\n")
    _finish(_child(tmp_path, backend, body)("first"))
    _finish(_child(tmp_path, backend, body, crash=False)("second"), crash=False)
    text = read_log_text(_the_log(tmp_path))  # the standard reader, which stops at a broken member
    assert text.count("first line") == 2000 and "first unwritten" not in text
    assert text.count("second line") == 2000 and text.count("second unwritten") == 2000


def test_a_batch_that_cannot_be_written_at_exit_is_reported(tmp_path):
    # logging.shutdown ignores what a handler's flush() raises, so the handler must say it
    body = ("tl.info('pending at exit')\n"
            "(h,) = [h for h in tl.logger.handlers if hasattr(h, '_batch')]\n"
            "class Full:\n"
            "    def write(self, data):\n"
            "        raise OSError(28, 'No space left on device')\n"
            "    def __getattr__(self, name):\n"
            "        return getattr(real, name)\n"
            "real, h.stream = h.stream, Full()\n")
    err = _finish(_child(tmp_path, "gzip", body, crash=False)(), crash=False)
    assert "No space left on device" in err and "could not be written" in err, err


@pytest.mark.parametrize("backend", CRASH_BACKENDS)
def test_two_processes_writing_one_log_keep_it_readable(tmp_path, backend):
    _skip_if_unavailable(backend)
    body = ("for i in range(3000):\n    tl.info('%s line %d %s' % (tag, i, 'x' * (i % 50)))\n"
            "    if i % 97 == 0:\n        tl.log('%s warning %d' % (tag, i), 'warning')\n")
    start = _child(tmp_path, backend, body, crash=False, flush_interval=0.05)
    procs = [start("A"), start("B")]
    for proc in procs:
        _finish(proc, crash=False)
    text = read_log_text(_the_log(tmp_path))
    assert text.count("A line") == 3000 and text.count("B line") == 3000


def _varied_lines(n, seed=7):
    rng = random.Random(seed)
    words = ["disk", "sda", "scrub", "ok", "retry", "host", "node%02d", "latency", "ms", "write", "read", "error=0"]
    return [
        " ".join((w % rng.randint(1, 64)) if "%" in w else w for w in rng.sample(words, 6))
        + " value=%d" % rng.randint(0, 100000)
        for _ in range(n)
    ]


def _log_and_measure(tmp_path, name, lines, **kwargs):
    tl = make_tee_logger(tmp_path, programName=name, **kwargs)
    for line in lines:
        tl.info(line)
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    return path.stat().st_size, path


def test_batched_flush_compresses_better_than_per_record(tmp_path):
    lines = _varied_lines(3000)
    per_record, _ = _log_and_measure(tmp_path, "flush_each", lines, in_place_compression="gzip", flush_interval=0)
    batched, path = _log_and_measure(tmp_path, "flush_batch", lines, in_place_compression="gzip", flush_interval=30)
    assert batched < 0.75 * per_record
    assert lines[-1] in read_log_text(path)


def _random_block(size, seed=11):
    rng = random.Random(seed)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return ["".join(rng.choice(alphabet) for _ in range(100)) for _ in range(size // 100)]


@pytest.mark.parametrize(
    "backend,low,high,block",
    [
        # gzip: level 0 stores, level 9 deflates
        ("gzip", 0, 9, 50_000),
        # bz2: a block repeated 300 KB later only fits in level 9's 900 KB BWT block
        ("bz2", 1, 9, 300_000),
        # xz: preset 0 has a 256 KiB dictionary, preset 6 has 8 MiB
        ("xz", 0, 6, 300_000),
        # zstd: level 19 searches far harder than level 1
        ("zstd", 1, 19, 300_000),
    ],
)
def test_compression_level_takes_effect(tmp_path, backend, low, high, block):
    _skip_if_unavailable(backend)
    lines = _random_block(block)
    lines = lines + lines  # identical content, `block` bytes apart, in one batch (_FLUSH_BATCH_MAX)
    low_size, _ = _log_and_measure(tmp_path, f"lvl_{backend}_lo", lines, in_place_compression=backend, compression_level=low)
    high_size, _ = _log_and_measure(tmp_path, f"lvl_{backend}_hi", lines, in_place_compression=backend, compression_level=high)
    assert high_size < 0.75 * low_size
