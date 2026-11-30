import logging
import os
from pathlib import Path

import pytest

from Tee_Logger import teeLogger
from log_utils import close_tee_logger, find_log_files, make_tee_logger, read_log_text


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


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig"])
def test_a_text_mode_log_has_one_byte_order_mark_at_its_start(tmp_path, encoding):
    # as a text file opened for appending: the mark only at the start of a new file, none when a
    # later run appends to it
    name = "mark_" + encoding.replace("-", "")
    first = make_tee_logger(tmp_path, programName=name, binary_mode=False, encoding=encoding, collapse_single_day_logs=True)
    first.info("first run")
    close_tee_logger(first)
    second = make_tee_logger(tmp_path, programName=name, binary_mode=False, encoding=encoding, collapse_single_day_logs=True)
    second.info("second run")
    close_tee_logger(second)
    assert first.logFileName == second.logFileName
    data = Path(first.logFileName).read_bytes()
    mark = "".encode(encoding)
    assert data.startswith(mark) and data.count(mark) == 1, data
    text = data.decode(encoding)
    assert "﻿" not in text and "first run" in text and "second run" in text, text


def test_two_text_mode_logs_opening_a_new_file_write_one_mark(tmp_path):
    # the mark goes in only while the file is empty, so a second writer that opened it at the same
    # time adds none once the first has written (6.48's text layer decided at the open, and both wrote one)
    path = tmp_path / "shared.log"
    first, second = (teeLogger.BinFileHandler(str(path), "a", "utf-16") for _ in range(2))
    for handler, msg in ((first, "from the first"), (second, "from the second")):
        handler.emit(logging.makeLogRecord({"msg": msg}))
        handler.close()
    data = path.read_bytes()
    assert data.count("".encode("utf-16")) == 1 and data.startswith("".encode("utf-16")), data
    assert data.decode("utf-16").split(os.linesep)[:2] == ["from the first", "from the second"], data


def test_a_text_mode_log_drops_a_record_its_encoding_cannot_hold(tmp_path):
    # strict, as a text file: the record is dropped with a logging error (a binary log escapes the
    # character instead), and the next one is written
    tl = make_tee_logger(tmp_path, binary_mode=False, encoding="ascii")
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    errors = []
    handler.handleError = lambda record: errors.append(__import__("sys").exc_info()[1])
    tl.info("café")
    tl.info("after")
    close_tee_logger(tl)
    assert len(errors) == 1 and isinstance(errors[0], UnicodeEncodeError), errors
    text = Path(tl.logFileName).read_text(encoding="ascii")
    assert "caf" not in text and "after" in text, text


def test_a_text_mode_log_with_an_unknown_encoding_says_so(tmp_path, capsys):
    # 6.48 opened the file through a text layer, whose failure closed the file descriptor before
    # teeLogger closed it again: "[Errno 9] Bad file descriptor", or a descriptor another thread
    # had just opened. Now the name is checked before the file is opened.
    tl = make_tee_logger(tmp_path, binary_mode=False, encoding="no-such-codec")
    err = capsys.readouterr().err
    handlers = list(tl.logger.handlers)
    close_tee_logger(tl)
    assert "unknown encoding: no-such-codec" in err and "Bad file descriptor" not in err, err
    assert not any(isinstance(h, logging.FileHandler) for h in handlers), handlers  # no log file, as with 6.48


def test_a_bin_file_handler_of_ones_own_defaults_to_a_text_log_in_the_locales_encoding(tmp_path, monkeypatch):
    # teeLogger.BinFileHandler(path) is a text-mode log, as a text file opened without an encoding: the
    # locale's encoding (not utf-8) and the platform's line ends (not a binary log's "\n")
    import locale

    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "latin-1")
    monkeypatch.setattr(os, "linesep", "\r\n")
    path = tmp_path / "mine.log"
    handler = teeLogger.BinFileHandler(str(path))
    logger = logging.getLogger("bin_file_handler_defaults")
    logger.addHandler(handler)
    try:
        logger.warning("caf\u00e9")
    finally:
        logger.removeHandler(handler)
        handler.close()
    monkeypatch.undo()
    assert path.read_bytes() == b"caf\xe9\r\n"


def test_a_text_mode_log_takes_the_encoding_named_locale(tmp_path, capsys):
    # "locale" is what a text file takes as the name of the locale's encoding (Python 3.10 and later),
    # and 6.48's text layer took it; str.encode() knows no such codec
    import locale

    tl = make_tee_logger(tmp_path, binary_mode=False, encoding="locale")
    tl.info("in the locale's encoding")
    handlers = list(tl.logger.handlers)
    close_tee_logger(tl)
    assert "unknown encoding" not in capsys.readouterr().err
    assert any(isinstance(h, logging.FileHandler) for h in handlers), handlers
    assert "in the locale's encoding" in Path(tl.logFileName).read_text(encoding=locale.getpreferredencoding(False))
