import functools
import io
import logging
import os
import sys
import threading
from pathlib import Path

import pytest

from Tee_Logger import teeLogger
from log_utils import close_tee_logger, find_log_files, make_tee_logger, read_log_bytes, read_log_text


def test_same_program_name_replaces_file_handler(tmp_path):
    tl1 = make_tee_logger(tmp_path, programName="dup_handlers")
    tl2 = make_tee_logger(tmp_path, programName="dup_handlers")
    logger = logging.getLogger("dup_handlers")
    file_handlers = [h for h in logger.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers) == 1
    tl1.info("once")
    tl2.info("twice")
    content = read_log_text(find_log_files(tmp_path / "dup_handlers_log")[-1])
    assert content.count("once") == 1
    assert content.count("twice") == 1
    close_tee_logger(tl1)
    close_tee_logger(tl2)


def test_a_line_logged_while_a_second_logger_of_the_name_opens_its_log_is_kept(tmp_path, monkeypatch):
    # up to 6.58 the first one's handler was gone by then: a line of another thread was in neither log
    import Tee_Logger

    first, real_open = make_tee_logger(tmp_path / "first", programName="second_one"), Tee_Logger._open_append_nofollow

    def open_slowly(path):
        first.logger.info("meanwhile")
        return real_open(path)

    with monkeypatch.context() as patch:
        patch.setattr(Tee_Logger, "_open_append_nofollow", open_slowly)
        second = make_tee_logger(tmp_path / "second", programName="second_one")
    first.info("afterwards")
    close_tee_logger(second)
    assert "meanwhile\n" in read_log_text(Path(first.logFileName))
    assert "afterwards\n" in read_log_text(Path(second.logFileName))


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_latest_symlink_points_at_active_log(tmp_path):
    tl = make_tee_logger(tmp_path, programName="symlink_me")
    latest = tmp_path / "symlink_me_log" / "symlink_me_latest.log"
    assert latest.is_symlink()
    target = Path(os.path.join(latest.parent, os.readlink(latest))).resolve()
    assert target.exists()
    assert "symlink_me" in target.name
    close_tee_logger(tl)


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_symlink_failure_keeps_logging_in_place(tmp_path, monkeypatch, capsys):
    def no_symlinks(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "symlink", no_symlinks)
    tl = make_tee_logger(tmp_path, programName="nolink")
    tl.info("kept-here")
    assert str(tl.logFileName).startswith(str(tmp_path))
    assert "kept-here" in read_log_text(find_log_files(tmp_path / "nolink_log")[-1])
    assert "nolink_latest.log" in capsys.readouterr().err
    close_tee_logger(tl)


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_latest_link_switches_suffix_and_drops_stale_one(tmp_path):
    first = make_tee_logger(tmp_path, programName="relink", in_place_compression="gzip")
    close_tee_logger(first)
    second = make_tee_logger(tmp_path, programName="relink")
    logs = tmp_path / "relink_log"
    assert not os.path.lexists(logs / "relink_latest.log.gz")
    target = Path(os.path.join(logs, os.readlink(logs / "relink_latest.log")))
    assert target.resolve() == Path(second.logFileName).resolve()
    close_tee_logger(second)


@pytest.mark.parametrize("backend", [None, "gzip"])
def test_rollover_at_midnight_moves_to_new_day(tmp_path, monkeypatch, backend):
    import datetime
    import time

    tl = make_tee_logger(tmp_path, programName="roll", in_place_compression=backend)
    tl.info("before-midnight")
    first_file = Path(tl.logFileName)
    handlers = list(tl.logger.handlers)
    real_time = time.time
    later = real_time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    tl.info("after-midnight")
    monkeypatch.setattr(time, "time", real_time)
    second_file = Path(tl.logFileName)
    # the same handler, now writing the new file
    assert tl.logger.handlers == handlers
    (ours,) = [h for h in handlers if isinstance(h, logging.FileHandler)]
    assert ours.baseFilename == str(second_file)
    close_tee_logger(tl)

    new_day = datetime.date.fromtimestamp(later).isoformat()
    assert second_file.parent.name == new_day
    assert first_file != second_file
    old_text, new_text = read_log_text(first_file), read_log_text(second_file)
    assert "before-midnight" in old_text and "after-midnight" not in old_text
    assert "after-midnight" in new_text
    if os.name != "nt":
        suffix = "" if backend is None else ".gz"
        latest = tmp_path / "roll_log" / ("roll_latest.log" + suffix)
        assert Path(os.path.join(latest.parent, os.readlink(latest))).resolve() == second_file.resolve()


@pytest.fixture
def skips_and_repeats_midnight(monkeypatch):
    """A zone whose clock goes from 24:00 to 01:00 on one day of 2026, and from 24:00 back to 23:00 on another."""
    import time

    if not hasattr(time, "tzset"):
        pytest.skip("needs time.tzset")
    was = os.environ.get("TZ")
    os.environ["TZ"] = "AAA3BBB,M9.1.0/0,M4.1.0/0"
    time.tzset()
    yield {"skipped": time.mktime((2026, 9, 5, 12, 0, 0, 0, 0, -1)), "twice": time.mktime((2026, 4, 4, 12, 0, 0, 0, 0, -1))}
    os.environ.pop("TZ")
    if was is not None:
        os.environ["TZ"] = was
    time.tzset()


def _musl_mktime(real):
    """mktime() as musl has it: for a midnight beside a clock change, one that is an hour early."""
    import time

    def mktime(when):
        moment = real(when)
        skipped = tuple(time.localtime(moment)[:5]) != tuple(when[:5])
        return moment - 3600 * (skipped or time.localtime(moment - 3601).tm_isdst != time.localtime(moment).tm_isdst)

    return mktime


@pytest.mark.parametrize("library", ["this one", "musl"])
@pytest.mark.parametrize("day", ["skipped", "twice"])
def test_the_next_midnight_is_the_first_moment_of_the_next_day(monkeypatch, skips_and_repeats_midnight, day, library):
    # 6.58 took what mktime() answers: with musl a moment that was over, for the whole hour before the change
    import time

    import Tee_Logger

    if library == "musl":
        monkeypatch.setattr(time, "mktime", _musl_mktime(time.mktime))
    noon = int(skips_and_repeats_midnight[day])
    moments = range(noon, noon + 3 * 86400, 900)
    dates = {moment: time.localtime(moment)[:3] for moment in moments}
    for now in range(noon, noon + 2 * 86400 - 6 * 3600, 900):
        first = next(moment for moment in moments if dates[moment] > dates[now])
        assert Tee_Logger._next_midnight(now) == first, time.ctime(now)


def test_a_log_call_in_the_hour_before_a_midnight_that_is_skipped_is_written(tmp_path, monkeypatch, skips_and_repeats_midnight):
    # each switch to the new day's file logs a line, and that line began the next switch: a RecursionError in the program
    import time

    monkeypatch.setattr(time, "mktime", _musl_mktime(time.mktime))
    now = skips_and_repeats_midnight["skipped"] + 11 * 3600 + 1800  # 23:30
    monkeypatch.setattr(time, "time", lambda: now)
    tl = make_tee_logger(tmp_path, programName="skipped")
    first = Path(tl.logFileName)
    tl.info("before the change")
    assert Path(tl.logFileName) == first
    now += 3600
    tl.info("after the change")
    monkeypatch.undo()
    close_tee_logger(tl)
    assert "before the change\n" in read_log_text(first) and "after the change\n" in read_log_text(Path(tl.logFileName))
    assert Path(tl.logFileName).parent.name == "2026-09-06"


def test_a_users_own_file_handler_is_kept(tmp_path):
    first = make_tee_logger(tmp_path, programName="keep_mine")
    mine = logging.FileHandler(str(tmp_path / "mine.log"))
    first.logger.addHandler(mine)
    second = make_tee_logger(tmp_path, programName="keep_mine")
    handlers = list(second.logger.handlers)
    second.logger.removeHandler(mine)
    mine.close()
    close_tee_logger(second)
    assert mine in handlers and len(handlers) == 2


def test_midnight_switches_teeloggers_handler_not_a_users_own(tmp_path, monkeypatch):
    import time

    from Tee_Logger import teeLogger as TL

    mine_path = tmp_path / "mine.log"
    mine = TL.BinFileHandler(str(mine_path), "ab", "utf-8")  # a user's own, before the teeLogger
    logging.getLogger("not_mine").addHandler(mine)
    tl = make_tee_logger(tmp_path, programName="not_mine")
    first = tl.logFileName
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    tl.info("after-midnight")
    monkeypatch.undo()
    second = tl.logFileName
    tl.logger.removeHandler(mine)
    mine.close()
    close_tee_logger(tl)
    assert mine.baseFilename == str(mine_path)
    assert second != first and "after-midnight" in read_log_text(Path(second))


def test_nolog_twice_keeps_one_null_handler(tmp_path):
    make_tee_logger(tmp_path, programName="nolog_twice", noLog=True)
    tl = make_tee_logger(tmp_path, programName="nolog_twice", noLog=True)
    assert sum(isinstance(h, logging.NullHandler) for h in tl.logger.handlers) == 1
    close_tee_logger(tl)


def test_stderr_fallback_handler_is_replaced_on_reinit(tmp_path, monkeypatch, capsys):
    import Tee_Logger

    blocker = tmp_path / "not_a_dir"
    blocker.write_text("")
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(blocker / "tmp"))
    make_tee_logger(tmp_path, programName="leak", systemLogFileDir=str(blocker / "logs"))
    monkeypatch.undo()
    tl = make_tee_logger(tmp_path, programName="leak")
    capsys.readouterr()
    tl.info("only-in-file")
    assert "only-in-file" not in capsys.readouterr().err
    assert all(isinstance(h, logging.FileHandler) for h in tl.logger.handlers)
    close_tee_logger(tl)


@pytest.mark.skipif(not hasattr(os, "O_NONBLOCK"), reason="nothing to clear")
@pytest.mark.parametrize("compression", [None, "gzip"])
def test_a_write_to_a_log_waits_where_the_file_system_can_make_it(tmp_path, compression):
    # Lustre fails a write to a file opened with O_NONBLOCK while another program has a group lock on the file: the record was lost
    tl = make_tee_logger(tmp_path, programName="waits", in_place_compression=compression)
    tl.warning("written at once")
    handler = next(h for h in tl.logger.handlers if isinstance(h, logging.FileHandler))
    assert os.get_blocking(handler.stream.fileno())
    close_tee_logger(tl)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs pipes with names")
@pytest.mark.parametrize("read", [False, True], ids=["nobody reads it", "read"])
def test_a_pipe_in_a_logs_place_is_refused_at_once(tmp_path, read):
    pipe = str(tmp_path / "a.log")
    os.mkfifo(pipe)
    reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK) if read else None
    refused = []

    def make():
        with pytest.raises(OSError) as error:
            teeLogger.BinFileHandler(pipe, "ab", "utf-8")
        refused.append(error.value)

    thread = threading.Thread(target=make, daemon=True)
    thread.start()
    thread.join(20)
    if read:
        os.close(reader)
    assert len(refused) == 1


def test_the_stderr_fallback_writes_a_record_and_its_line_end_at_once(tmp_path, monkeypatch):
    # up to Python 3.7.1 the standard library's handler writes the line end by itself, and another thread's output could
    # land between the two
    import Tee_Logger

    class Stderr(io.StringIO):
        def write(self, text):
            writes.append(text)
            return len(text)

    writes = []
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("")
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(blocker / "tmp"))
    monkeypatch.setattr(sys, "stderr", Stderr())
    tl = make_tee_logger(tmp_path, programName="whole", systemLogFileDir=str(blocker / "logs"))
    del writes[:]
    tl.info("a line")
    try:
        1 / 0
    except ZeroDivisionError:
        tl.exception("one with a traceback")
    close_tee_logger(tl)
    lines = [text for text in writes if text]
    assert len(lines) == 2 and all(text.endswith("\n") and not text.endswith("\n\n") for text in lines), writes
    assert "a line\n" in lines[0] and lines[1].endswith("ZeroDivisionError: division by zero\n"), writes


def test_a_record_without_a_file_name_or_a_line_number_is_written_with_a_sign_for_it(tmp_path):
    # one that a program builds itself and hands to the logger: up to 6.60 it got a TypeError
    tl = make_tee_logger(tmp_path, programName="bare")
    name = tl.logger.name
    tl.logger.handle(logging.LogRecord(name, logging.INFO, None, None, "neither", None, None))
    tl.logger.handle(logging.LogRecord(name, logging.INFO, "/srv/job.py", None, "no line", None, None))
    tl.logger.handle(logging.LogRecord(name, logging.INFO, None, 7, "no file", None, None))
    tl.logger.handle(logging.makeLogRecord({"msg": "from a dict", "levelno": logging.WARNING, "levelname": "WARNING"}))
    close_tee_logger(tl)
    text = read_log_text(find_log_files(tmp_path / "bare_log")[-1])
    for caller, message in (("?:?", "neither"), ("job:?", "no line"), ("?:7", "no file"), ("?:0", "from a dict")):
        assert "[{}] {}\n".format(caller.ljust(15), message) in text


# --- a text-mode plain log (binary_mode=False) is encoded in emit() and written unbuffered (6.49) ---

@pytest.mark.parametrize("binary_mode", [True, False])
def test_a_text_mode_log_writes_the_platforms_line_ends(tmp_path, monkeypatch, binary_mode):
    # as a text file does: every "\n" of a text-mode log is os.linesep ("\r\n" on Windows), the
    # ones inside a record too; a binary log keeps "\n"
    import Tee_Logger

    monkeypatch.setattr(Tee_Logger.os, "linesep", "\r\n")
    tl = make_tee_logger(tmp_path, binary_mode=binary_mode)
    tl.info("first line\nsecond line")
    monkeypatch.undo()
    close_tee_logger(tl)
    data = Path(tl.logFileName).read_bytes()
    if binary_mode:
        assert b"\r" not in data and data.count(b"\n") == 3, data
    else:
        assert data.count(b"\r\n") == data.count(b"\n") == 3, data
        assert data.endswith(b"first line\r\nsecond line\r\n"), data


def test_a_text_mode_log_drops_a_record_its_encoding_cannot_hold(tmp_path):
    # strict, as a text file: the record is dropped with a logging error (a binary log escapes the
    # character instead), and the next one is written
    # a name of its own: the random one can hold "caf" in its hex digits, in the start line
    tl = make_tee_logger(tmp_path, programName="drop_unencodable", binary_mode=False, encoding="ascii")
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    errors = []
    handler.handleError = lambda record: errors.append(__import__("sys").exc_info()[1])
    tl.info("café")
    tl.info("after")
    close_tee_logger(tl)
    assert len(errors) == 1 and isinstance(errors[0], UnicodeEncodeError), errors
    text = Path(tl.logFileName).read_text(encoding="ascii")
    assert "caf" not in text and "after" in text, text


# --- the encoding, in every kind of log: binary, text mode and each compressed one (text mode 6.49, the rest 6.50) ---

LOG_KINDS = ["binary", "text", "gzip", "bz2", "xz", "zstd"]


def _log_kind(kind):
    """teeLogger's arguments for a kind of log (zstd needs Python 3.14)."""
    if kind == "zstd":
        pytest.importorskip("compression.zstd")
    if kind in ("binary", "text"):
        return {"binary_mode": kind == "binary"}
    return {"in_place_compression": kind}


@pytest.mark.parametrize("kind", LOG_KINDS)
@pytest.mark.parametrize("encoding", ["utf-16", "utf-32", "utf-8-sig"])
def test_a_log_has_one_byte_order_mark_at_the_start_of_each_file(tmp_path, monkeypatch, kind, encoding):
    # as a text file opened for appending: the mark at the start of a new file, none when a later run
    # appends to it, one at the start of the next day's file; a compressed log's members are read as one
    # text, so only its first member has it. 6.49's binary and compressed logs put it before every record:
    # read back as text, each line after the first began with U+FEFF, and `grep '^20'` found one line.
    import time

    def run(msg):
        tl = make_tee_logger(tmp_path, programName="mark", encoding=encoding, collapse_single_day_logs=True,
                             **_log_kind(kind))
        tl.info(msg)
        tl.warning(msg + " again")  # a compressed log writes a member here
        return tl

    first = run("first run")  # starts the day's file, so it writes the mark; then it crosses midnight
    real_time = time.time
    later = real_time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    first.info("next day")
    monkeypatch.setattr(time, "time", real_time)
    close_tee_logger(first)
    second = run("second run")  # appends to the first day's file
    close_tee_logger(second)
    assert second.logFileName != first.logFileName
    mark = "".encode(encoding)
    texts = []
    for path in (second.logFileName, first.logFileName):  # the first day's file, then the next day's
        data = read_log_bytes(path)
        assert data.startswith(mark) and data.count(mark) == 1, data
        text = data.decode(encoding)
        assert "\ufeff" not in text and all(line.startswith("20") for line in text.splitlines()), text
        texts.append(text)
    assert "first run" in texts[0] and "second run" in texts[0] and "next day" in texts[1], texts


@pytest.mark.parametrize("mode", ["a", "ab"])
def test_two_plain_logs_opening_a_new_file_write_one_mark(tmp_path, mode):
    # the mark goes in only while the file is empty, so a second writer that opened it at the same
    # time adds none once the first has written (6.48's text layer decided at the open, and both wrote one)
    path = tmp_path / "shared.log"
    first, second = (teeLogger.BinFileHandler(str(path), mode, "utf-16") for _ in range(2))
    for handler, msg in ((first, "from the first"), (second, "from the second")):
        handler.emit(logging.makeLogRecord({"msg": msg}))
        handler.close()
    data = path.read_bytes()
    assert data.count("".encode("utf-16")) == 1 and data.startswith("".encode("utf-16")), data
    assert data.decode("utf-16").splitlines() == ["from the first", "from the second"], data


@pytest.mark.parametrize("kind", LOG_KINDS[2:])
def test_two_compressed_logs_opening_a_new_file_write_one_mark(tmp_path, kind):
    # the mark is decided by the file's size at each write, not at the open: a second writer of the new
    # file adds none once the first has written, and a first member cut back on a full disk is marked again
    import Tee_Logger

    backend = _log_kind(kind)["in_place_compression"]
    path = tmp_path / ("shared.log" + Tee_Logger._COMPRESSION_BACKENDS[backend][1])
    first, second = (Tee_Logger._CompressedFileHandler(str(path), backend, encoding="utf-16") for _ in range(2))
    for handler, msg in ((first, "from the first"), (second, "from the second")):
        handler.emit(logging.makeLogRecord({"msg": msg, "levelno": logging.WARNING}))  # a WARNING is written at once
        handler.close()
    data = read_log_bytes(path)
    assert data.count("".encode("utf-16")) == 1 and data.startswith("".encode("utf-16")), data
    assert data.decode("utf-16").splitlines() == ["from the first", "from the second"], data


@pytest.mark.parametrize("kind", LOG_KINDS[2:])
def test_a_midnight_switch_during_a_compressed_flush_leaves_the_new_file_its_mark(tmp_path, kind):
    # A signal handler that logs the first record after midnight switches the handler while the main thread
    # compresses a batch, so the batch goes to the new day's file: the mark is decided on that file, after
    # the compress (6.50's first build decided it on the old file before: the new file had none, where
    # 6.49's had one in each member).
    import Tee_Logger

    backend = _log_kind(kind)["in_place_compression"]
    suffix = Tee_Logger._COMPRESSION_BACKENDS[backend][1]
    old, new = tmp_path / ("old.log" + suffix), tmp_path / ("new.log" + suffix)
    handler = Tee_Logger._CompressedFileHandler(str(old), backend, flush_interval=float("inf"), encoding="utf-16")
    reports = []

    def emit(msg, levelno):
        handler.emit(logging.makeLogRecord({"msg": msg, "levelno": levelno}))

    emit("first", logging.WARNING)  # written at once: the old file's first member, with its mark
    emit("second", logging.INFO)  # waits in the batch
    compress, switched = handler._compress, []

    def compress_and_switch(data):
        if not switched:
            switched.append(True)
            handler.switch_to(str(new), reports.append)
        return compress(data)

    handler._compress = compress_and_switch
    emit("third", logging.WARNING)  # writes second and third
    handler.close()
    mark = "".encode("utf-16")
    assert switched == [True] and reports == [], reports
    for path, lines in ((old, ["first"]), (new, ["second", "third"])):
        data = read_log_bytes(path)
        assert data.startswith(mark) and data.count(mark) == 1, (path.name, data)
        assert data.decode("utf-16").splitlines() == lines, (path.name, data)


class _SwitchAfterACall:
    """A handler's stream, in whose first call a midnight switch runs once the call has returned.

    That is where a signal handler that logs the first record after midnight can interrupt the main thread
    (from Python 3.11 only after a call; earlier ones at more places). The switch closes the old
    stream, so whatever the interrupted write took from it before, a descriptor or the stream itself, is closed.
    """

    def __init__(self, real, switch):
        self.real, self.switch = real, switch

    def __getattr__(self, name):
        attr = getattr(self.real, name)
        if not callable(attr) or self.switch is None:
            return attr

        def call(*args):
            result = attr(*args)
            switch, self.switch = self.switch, None
            switch()
            return result

        return call


@pytest.mark.parametrize("kind", LOG_KINDS)
def test_a_midnight_switch_after_a_call_on_the_stream_loses_no_record(tmp_path, kind):
    # a record that has called something on the stream (to decide on the mark) when the switch comes goes
    # to the file the handler writes to now; that file can lack its mark then. 6.49's binary log kept the
    # record (it called nothing before the write), its text mode lost it, and 6.50's first build held the
    # old stream, and a descriptor read from it, across that call: the write or the look failed on the
    # closed one, with a logging error.
    import Tee_Logger

    marked = "utf-16"
    old, new = tmp_path / "old.log", tmp_path / "new.log"
    if kind in ("binary", "text"):
        handler = teeLogger.BinFileHandler(str(old), "ab" if kind == "binary" else "a", marked)
    else:
        backend = _log_kind(kind)["in_place_compression"]
        suffix = Tee_Logger._COMPRESSION_BACKENDS[backend][1]
        old, new = tmp_path / ("old.log" + suffix), tmp_path / ("new.log" + suffix)
        # with no timer each WARNING is written at once, the second too
        handler = Tee_Logger._CompressedFileHandler(str(old), backend, flush_interval=float("inf"), encoding=marked)
    errors = []
    handler.handleError = lambda record: errors.append(sys.exc_info()[1])

    def emit(msg):
        handler.emit(logging.makeLogRecord({"msg": msg, "levelno": logging.WARNING}))  # a compressed log writes it at once

    emit("first")
    handler.stream = _SwitchAfterACall(handler.stream, lambda: handler.switch_to(str(new), errors.append))
    emit("second")
    switched = handler.baseFilename
    handler.close()
    mark = "".encode(marked)
    assert errors == [] and switched == str(new), (errors, switched)
    texts = []
    for path in (old, new):
        data = read_log_bytes(path) if path.stat().st_size else b""  # (an empty bz2, xz or zstd file is not readable)
        texts.append((mark + data.replace(mark, b"")).decode(marked).splitlines())  # the mark, or none: the text is the point
    assert texts[0][:1] == ["first"] and sorted(texts[0] + texts[1]) == ["first", "second"], texts


@pytest.mark.parametrize("kind", LOG_KINDS)
def test_an_unknown_encoding_is_reported_once_and_the_log_is_written_in_utf8(tmp_path, monkeypatch, capsys, kind):
    # checked in the constructor before any directory is tried, and replaced by utf-8 (not the locale's), as an
    # invalid in_place_compression takes the default chain. 6.50 took it for a directory that cannot be written:
    # "unknown encoding: utf-8-bom" twice, with "Failed to create log file! Trying a private directory ..." and
    # "Failed to create a fallback log file", an empty day folder in the log directory and in the fallback one,
    # and records on stderr only (6.48's text mode said "[Errno 9] Bad file descriptor" instead).
    import locale

    import Tee_Logger

    shared = tmp_path / "shared"  # the system temp dir, where the private fallback directory goes
    shared.mkdir()
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(shared))
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "latin-1")
    if hasattr(locale, "getencoding"):
        monkeypatch.setattr(locale, "getencoding", lambda: "latin-1")
    tl = make_tee_logger(tmp_path, encoding="utf-8-bom", **_log_kind(kind))  # Python's name is utf-8-sig
    start = capsys.readouterr().err
    tl.info("caf\u00e9 still logged")
    close_tee_logger(tl)
    after = capsys.readouterr().err
    assert start.splitlines() == ["[WARNING] Unknown encoding 'utf-8-bom', using utf-8 instead"], start
    assert "still logged" not in after and "Logging error" not in after, after
    assert tl.encoding == "utf-8"
    assert "caf\u00e9 still logged".encode("utf-8") in read_log_bytes(tl.logFileName)
    days = [p for p in (tmp_path / (tl.name + "_log")).iterdir() if p.is_dir()]
    assert len(days) == 1 and Path(tl.logFileName).parent == days[0], (days, tl.logFileName)
    assert list(shared.iterdir()) == []  # the private fallback directory was never tried


@pytest.mark.parametrize("name", ["undefined", "rot13", 123])
def test_a_name_that_is_no_text_encoding_is_taken_as_an_unknown_one(tmp_path, capsys, name):
    # not only a LookupError: "undefined" raises UnicodeError and a name that is no str TypeError, and neither
    # may leave the constructor (6.50 logged to stderr for them)
    tl = make_tee_logger(tmp_path, encoding=name)
    start = capsys.readouterr().err
    tl.info("caf\u00e9 still logged")
    close_tee_logger(tl)
    assert start.splitlines() == [f"[WARNING] Unknown encoding {name!r}, using utf-8 instead"], start
    assert tl.encoding == "utf-8"
    assert "caf\u00e9 still logged".encode("utf-8") in read_log_bytes(tl.logFileName)


@pytest.mark.parametrize("kind", ["binary", "text"] + LOG_KINDS[2:])
def test_a_handler_made_on_its_own_fails_on_an_unknown_encoding_before_it_opens_its_file(tmp_path, kind):
    # with the error a text file's open raises, and no empty file left behind as that open leaves; a teeLogger
    # checks the name before it makes one, so only a handler that a program makes itself
    # (teeLogger.BinFileHandler) meets this
    import Tee_Logger

    path = tmp_path / "mine.log"
    if kind in ("binary", "text"):
        make = functools.partial(teeLogger.BinFileHandler, str(path), "ab" if kind == "binary" else "a")
    else:
        make = functools.partial(Tee_Logger._CompressedFileHandler, str(path), _log_kind(kind)["in_place_compression"])
    with pytest.raises(LookupError):
        make(encoding="utf-8-bom")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("given, in_use", [(None, "utf-8"), ("UTF8", "UTF8"), ("utf-16", "utf-16"), ("latin-1", "latin-1")])
def test_a_logger_names_the_encoding_its_log_is_written_in(tmp_path, given, in_use):
    # a name Python knows is kept as given, and none is utf-8, teeLogger's default (6.50 the same); for "locale"
    # and an unknown name, see the tests beside this one
    tl = make_tee_logger(tmp_path, encoding=given)
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    close_tee_logger(tl)
    assert tl.encoding == handler.encoding == in_use


@pytest.mark.parametrize("kind", LOG_KINDS)
def test_a_log_takes_the_encoding_named_locale(tmp_path, monkeypatch, capsys, kind):
    # "locale" is what a text file takes as the name of the locale's encoding (Python 3.10 and later),
    # and 6.48's text layer took it; str.encode() knows no such codec, so 6.49's binary and compressed
    # logs failed each record
    import locale

    # Python 3.11 and later ask locale.getencoding(), which Python's UTF-8 mode leaves alone; older ones
    # have only getpreferredencoding(), which says utf-8 in that mode (as a text file does there)
    monkeypatch.setattr(locale, "getpreferredencoding",
                        lambda do_setlocale=True: "utf-8" if hasattr(locale, "getencoding") else "latin-1")
    if hasattr(locale, "getencoding"):
        monkeypatch.setattr(locale, "getencoding", lambda: "latin-1")
    tl = make_tee_logger(tmp_path, encoding="locale", **_log_kind(kind))
    monkeypatch.undo()
    tl.info("caf\u00e9 in the locale's encoding")
    close_tee_logger(tl)
    err = capsys.readouterr().err
    assert "unknown encoding" not in err.lower() and "Logging error" not in err, err
    assert tl.encoding == "latin-1"  # the encoding in use, its name as the locale gives it (6.50 kept "locale")
    assert b"caf\xe9 in the locale's encoding" in read_log_bytes(tl.logFileName)


@pytest.mark.parametrize("mode, line_end", [("a", b"\r\n"), ("ab", b"\n")])
def test_a_bin_file_handler_of_ones_own_defaults_to_a_text_files_encoding(tmp_path, monkeypatch, mode, line_end):
    # teeLogger.BinFileHandler(path) is a text-mode log, as a text file opened without an encoding: that
    # file's default encoding (not always utf-8) and the platform's line ends (not a binary log's "\n"). In
    # binary mode no encoding is the same default (6.49 failed each record: str.encode() takes no None).
    import locale

    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "latin-1")
    if hasattr(locale, "getencoding"):  # not asked: with no encoding a text file is utf-8 in Python's UTF-8 mode
        monkeypatch.setattr(locale, "getencoding", lambda: "utf-8")
    monkeypatch.setattr(os, "linesep", "\r\n")
    path = tmp_path / "mine.log"
    handler = teeLogger.BinFileHandler(str(path), mode)
    logger = logging.getLogger("bin_file_handler_defaults")
    logger.addHandler(handler)
    try:
        logger.warning("caf\u00e9")
    finally:
        logger.removeHandler(handler)
        handler.close()
    monkeypatch.undo()
    assert path.read_bytes() == b"caf\xe9" + line_end


# Where an object that logs from its __del__ is freed while the interpreter exits, after logging.shutdown has closed
# the log file. "gc": a cycle, collected at exit before the modules go. "module": held by a module only sys.modules
# holds, freed as exit empties sys.modules: an import fails then ("import of io halted", which 6.51's reopen met on
# Python 3.11, the issue's case). "builtins": held by builtins, freed as exit puts the builtins back: the builtin
# open() is gone then.
_EXIT_HOLDERS = {
    "gc": "gc.collect()\nobj.me = obj",  # (collected first: no collection of its own before exit)
    "module": "sys.modules['exit_holder'] = types.ModuleType('exit_holder')\nsys.modules['exit_holder'].obj = obj",
    "builtins": "builtins.exit_holder = obj",
}
_EXIT_KINDS = {"bin": {}, "text": {"binary_mode": False}, "gzip": {"in_place_compression": "gzip"},
               "bz2": {"in_place_compression": "bz2"}, "xz": {"in_place_compression": "xz"},
               "zstd": {"in_place_compression": "zstd"}}


def _log_while_exiting(tmp_path, holder, kwargs, records, after_midnight=False, method="info"):
    """Run a program whose object logs ``records`` records from its __del__ as the interpreter exits.

    Each is logged with the teeLogger's ``method``, while an exception is being handled. Returns the finished
    process and the program's log files.
    """
    import subprocess

    kwargs = {"suppressPrintout": True, "compressLogAfterMonths": 0, "deleteLogAfterYears": 0, **kwargs}
    script = tmp_path / "exits.py"
    script.write_text(
        "import builtins, gc, sys, types\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})\n"
        "from Tee_Logger import teeLogger\n"
        f"tl = teeLogger(systemLogFileDir={str(tmp_path)!r}, programName='exits', **{kwargs!r})\n"
        "class LogsWhenFreed:\n"
        "    def __init__(self):\n"
        "        self.tl, self.finalizing = tl, sys.is_finalizing  # module globals may be gone at exit\n"
        "    def __del__(self):\n"
        f"        for i in range({records}):\n"
        "            try:\n"
        "                raise ValueError('boom')  # what teeexception reports\n"
        "            except ValueError:\n"
        f"                getattr(self.tl, {method!r})('freed %d, finalizing=%s' % (i, self.finalizing()))\n"
        "obj = LogsWhenFreed()\n"
        f"{_EXIT_HOLDERS[holder]}\n"
        "del obj\n"
        # the next record is the first after midnight (an attribute set under an old name would test nothing)
        + ("assert hasattr(tl, '_next_rollover')\ntl._next_rollover = 0\n" if after_midnight else ""),
        encoding="utf-8",
    )
    # 60 s: a run takes well under a second; the cap turns 6.51's hang (a thread started at exit, Python 3.8 to
    # 3.11) into a failure
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return proc, find_log_files(tmp_path / "exits_log")


@pytest.mark.parametrize("holder", ["module", "builtins"])
@pytest.mark.parametrize("kind", sorted(_EXIT_KINDS))
def test_a_record_logged_while_python_exits_is_written_without_a_traceback(tmp_path, kind, holder):
    # 6.51 reopened the closed file with os.fdopen, which imports io: "import of io halted" (or, later in the
    # exit, "sys.meta_path is None"), a 45-line logging error on stderr, and the record lost. The first record
    # reopens the closed file, the second finds it open.
    if kind == "zstd":
        pytest.importorskip("compression.zstd")
    proc, files = _log_while_exiting(tmp_path, holder, _EXIT_KINDS[kind], records=2)
    assert proc.returncode == 0 and not proc.stderr, proc.stderr.decode(errors="replace")
    assert len(files) == 1, files
    text = read_log_text(files[0])
    for i in range(2):
        assert f"freed {i}, finalizing=True\n" in text, text


@pytest.mark.parametrize("holder", ["gc", "module"])
def test_the_first_record_after_midnight_logged_while_python_exits_stays_in_the_days_file(tmp_path, holder):
    # 6.51 switched to the new day's file there: the switch's date.timetuple() imports time, which failed
    # ("import of time halted": the record lost, a traceback from the caller's __del__), or, earlier in the
    # exit, the cleanup thread it started was refused ("Failed to start the cleanup", 3.12+) or waited for
    # forever (3.8 to 3.11)
    proc, files = _log_while_exiting(tmp_path, holder, {}, records=1, after_midnight=True)
    assert proc.returncode == 0 and not proc.stderr, proc.stderr.decode(errors="replace")
    assert len(files) == 1, files
    assert "freed 0, finalizing=True\n" in read_log_text(files[0])


@pytest.mark.parametrize("kind", ["gzip", "xz"])
def test_a_program_ends_when_its_flushers_timer_runs_out_during_the_last_write(tmp_path, kind):
    # up to 6.58 the flusher waited then for the handler's lock, got it as the write was done, and Python cut the thread
    # with the lock in its hand: a record that a __del__ logged later waited for ever. The last write takes 0.6 s here.
    import subprocess

    script = tmp_path / "ends.py"
    script.write_text(
        "import sys, time, types\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})\n"
        "from Tee_Logger import teeLogger\n"
        f"tl = teeLogger({str(tmp_path)!r}, 'ends', in_place_compression={kind!r}, flush_interval=0.3, suppressPrintout=True)\n"
        "handler, = tl.logger.handlers\n"
        "handler._compress = lambda data, sleep=time.sleep, compress=handler._compress: (sleep(0.6), compress(data))[1]\n"
        "class LogsWhenFreed:\n"
        "    def __init__(self):\n"
        "        self.tl = tl\n"
        "    def __del__(self):\n"
        "        self.tl.info('freed at the exit')\n"
        "holder = sys.modules['exit_holder'] = types.ModuleType('exit_holder')\n"
        "holder.obj = LogsWhenFreed()\n"
        "del holder\n"
        "tl.info('the last line')\n",
        encoding="utf-8",
    )
    # 60 s turn a program that does not end into a failure
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert proc.returncode == 0 and not proc.stderr, proc.stderr.decode(errors="replace")
    (log,) = find_log_files(tmp_path / "ends_log")
    text = read_log_text(log)
    assert text.index("the last line\n") < text.index("freed at the exit\n"), text


@pytest.mark.parametrize("kind", [None, "gzip"])
def test_a_program_ends_when_a_thread_was_cut_while_it_logged(tmp_path, kind):
    # so it is with a daemon thread of the program's own that logs to the very end, with Python's own FileHandler too. Here
    # one takes the handler's lock after logging.shutdown (which runs before what was registered before logging's import)
    import subprocess

    script = tmp_path / "cut.py"
    script.write_text(
        "import atexit, sys, threading, time, types\n"
        "taken = threading.Event()\n"
        "atexit.register(taken.wait, 20)\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})\n"
        "from Tee_Logger import teeLogger\n"
        f"tl = teeLogger({str(tmp_path)!r}, 'cut', in_place_compression={kind!r}, suppressPrintout=True)\n"
        "handler, = tl.logger.handlers\n"
        "def logs():\n"
        "    while handler.stream is not None:\n"
        "        time.sleep(0.001)\n"
        "    handler.acquire()\n"
        "    taken.set()\n"
        "    time.sleep(1000)\n"
        "threading.Thread(target=logs, daemon=True).start()\n"
        "class LogsWhenFreed:\n"
        "    def __init__(self):\n"
        "        self.tl = tl\n"
        "    def __del__(self):\n"
        "        self.tl.info('freed at the exit')\n"
        "holder = sys.modules['exit_holder'] = types.ModuleType('exit_holder')\n"
        "holder.obj = LogsWhenFreed()\n"
        "del holder\n"
        "tl.info('the last line')\n",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert proc.returncode == 0 and not proc.stderr, proc.stderr.decode(errors="replace")
    (log,) = find_log_files(tmp_path / "cut_log")
    text = read_log_text(log)
    assert text.index("the last line\n") < text.index("freed at the exit\n"), text


@pytest.mark.parametrize("holder", ["module", "builtins"])
def test_teeexception_while_python_exits_prints_its_line(tmp_path, holder):
    # 6.51 imported traceback for the printed summary there: the import failed, the line was not printed, and
    # the caller's __del__ got the error (a traceback on stderr)
    proc, files = _log_while_exiting(tmp_path, holder, {"suppressPrintout": False}, records=1, method="teeexception")
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    errors = proc.stderr.decode(errors="replace").splitlines()
    assert len(errors) == 1 and errors[0].startswith("[INFO] Log file: "), errors  # the banner only
    assert proc.stdout.decode().splitlines() == ["[ERROR] freed 0, finalizing=True: ValueError: boom"], proc.stdout
    assert len(files) == 1, files
    text = read_log_text(files[0])
    assert "freed 0, finalizing=True\n" in text and "ValueError: boom" in text, text
