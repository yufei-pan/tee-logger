import errno
import getpass
import logging
import os
import shutil
import stat
import sys
from pathlib import Path
from unittest import mock

import pytest

import Tee_Logger
from log_utils import close_tee_logger, find_log_files, give_away, make_tee_logger, read_log_text


def test_nolog_uses_null_handler(tmp_path):
    tl = make_tee_logger(tmp_path, programName="nolog", noLog=True)
    assert tl.noLog is True
    assert any(isinstance(h, logging.NullHandler) for h in tl.logger.handlers)
    tl.info("silent")
    assert not (tmp_path / "nolog_log").exists()
    close_tee_logger(tl)


@pytest.mark.parametrize("dev", ["/dev/null", "/dev/stdout", "/dev/stderr", pytest.param(
    Path("/dev/null"), marks=pytest.mark.skipif(os.name == "nt", reason="a Path has other separators there"))], ids=repr)
def test_dev_paths_force_nolog(tmp_path, dev):
    tl = make_tee_logger(tmp_path, programName="devpath", systemLogFileDir=dev)
    assert tl.noLog is True and tl.logFileName == "/dev/null"
    close_tee_logger(tl)


@pytest.mark.parametrize("name, expected", [("XZ", "xz"), ("gz", "gzip"), ("GZip", "gzip"), ("bzip2", "bz2"), ("LZMA", "xz")])
def test_a_compression_is_named_in_any_case_and_as_its_tool_or_suffix(tmp_path, capsys, name, expected):
    tl = make_tee_logger(tmp_path, programName="comp_name", in_place_compression=name)
    close_tee_logger(tl)
    assert tl.in_place_compression == expected and capsys.readouterr().err == ""


def _block_imports(*blocked):
    """Make importing the given modules fail, as in a Python built without them."""
    return mock.patch.dict(sys.modules, {name: None for name in blocked})


def test_inplace_true_prefers_zstd(tmp_path):
    pytest.importorskip("compression.zstd")
    tl = make_tee_logger(tmp_path, programName="comp_true", in_place_compression=True)
    assert tl.in_place_compression == "zstd"
    assert str(tl.logFileName).endswith(".zst")
    close_tee_logger(tl)


@pytest.mark.parametrize(
    "blocked,expected,suffix",
    [
        (["compression.zstd"], "xz", ".xz"),
        (["compression.zstd", "lzma"], "gzip", ".gz"),
        (["compression.zstd", "lzma", "gzip"], "bz2", ".bz2"),
        (["compression.zstd", "lzma", "gzip", "bz2"], None, ".log"),
    ],
)
def test_inplace_true_walks_fallback_chain(tmp_path, blocked, expected, suffix):
    with _block_imports(*blocked):
        tl = make_tee_logger(tmp_path, programName="comp_chain", in_place_compression=True)
    assert tl.in_place_compression == expected
    assert str(tl.logFileName).endswith(suffix)
    close_tee_logger(tl)


def test_explicit_backend_unavailable_falls_to_next_in_chain(tmp_path):
    with _block_imports("lzma"):
        tl = make_tee_logger(tmp_path, programName="comp_xz_missing", in_place_compression="xz")
    assert tl.in_place_compression == "gzip"
    close_tee_logger(tl)


def test_invalid_compression_uses_default_chain(tmp_path):
    with _block_imports("compression.zstd"):
        tl = make_tee_logger(tmp_path, programName="comp_bad", in_place_compression="nope")
    assert tl.in_place_compression == "xz"
    tl.info("still-works")
    close_tee_logger(tl)
    content = read_log_text(find_log_files(tmp_path / "comp_bad_log")[-1])
    assert "still-works" in content


def test_collapse_defaults_true_when_compressing(tmp_path):
    tl = make_tee_logger(tmp_path, programName="collapse_on", in_place_compression="gzip")
    assert tl.collapse_single_day_logs is True
    close_tee_logger(tl)


def test_collapse_defaults_false_without_compression(tmp_path):
    tl = make_tee_logger(tmp_path, programName="collapse_off")
    assert tl.collapse_single_day_logs is False
    close_tee_logger(tl)


def _private_dir_name():
    return "teeLogger-" + (str(os.getuid()) if hasattr(os, "getuid") else getpass.getuser())


def _fallback_setup(tmp_path, monkeypatch):
    """Make the primary log dir impossible (a file where a parent dir should be) and
    point the system temp dir at tmp_path/shared."""
    import Tee_Logger

    blocker = tmp_path / "not_a_dir"
    blocker.write_text("")
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(shared))
    return str(blocker / "logs"), shared


def test_unwritable_primary_falls_back_to_private_tempdir(tmp_path, monkeypatch, capsys):
    primary, shared = _fallback_setup(tmp_path, monkeypatch)
    tl = make_tee_logger(tmp_path, programName="fallback", systemLogFileDir=primary)
    tl.info("fallback-msg")
    close_tee_logger(tl)
    private = shared / _private_dir_name()
    assert tl.systemLogFileDir == str(private)
    if os.name != "nt":
        assert stat.S_IMODE(private.stat().st_mode) & 0o077 == 0
    assert "fallback-msg" in read_log_text(find_log_files(private / "fallback_log")[-1])
    captured = capsys.readouterr()
    assert "Failed to create log file" in captured.err  # reported even though printout is suppressed
    assert "Failed to create log file" not in captured.out


def test_a_program_without_any_folder_to_write_in_logs_to_stderr(tmp_path, monkeypatch, capsys):
    # no temp folder either: up to 6.58 the search for one ended the program as its logger was made
    def none():
        raise FileNotFoundError(errno.ENOENT, "No usable temporary directory found in ['/tmp', '/var/tmp', '/usr/tmp', '/']")

    primary, _ = _fallback_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", none)
    tl = make_tee_logger(tmp_path, programName="nowhere", systemLogFileDir=primary, compressLogAfterMonths=1)
    tl.info("a line")
    logging.getLogger("nowhere").error("one by the stdlib")
    close_tee_logger(tl)
    err = capsys.readouterr().err
    assert "No usable temporary directory" in err and "logging to stderr" in err
    assert "] a line\n" in err and "] one by the stdlib\n" in err


@pytest.mark.skipif(os.name == "nt", reason="Windows does not remove a current folder")
def test_a_program_whose_current_folder_was_removed_still_logs(tmp_path, monkeypatch, capsys):
    # the default place is in the current folder: up to 6.58 a program without one ended as its logger was made
    _, shared = _fallback_setup(tmp_path, monkeypatch)
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    tl = make_tee_logger(tmp_path, programName="adrift", systemLogFileDir=".")
    tl.info("a line")
    close_tee_logger(tl)
    assert "a line\n" in read_log_text(find_log_files(shared / _private_dir_name() / "adrift_log")[-1])


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_fallback_tightens_loose_permissions_on_own_dir(tmp_path, monkeypatch):
    primary, shared = _fallback_setup(tmp_path, monkeypatch)
    private = shared / _private_dir_name()
    private.mkdir()
    private.chmod(0o777)
    tl = make_tee_logger(tmp_path, programName="fb_loose", systemLogFileDir=primary)
    close_tee_logger(tl)
    assert tl.systemLogFileDir == str(private)
    assert stat.S_IMODE(private.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_fallback_refuses_planted_symlink_dir(tmp_path, monkeypatch):
    primary, shared = _fallback_setup(tmp_path, monkeypatch)
    elsewhere = tmp_path / "attacker_target"
    elsewhere.mkdir()
    (shared / _private_dir_name()).symlink_to(elsewhere)
    tl = make_tee_logger(tmp_path, programName="fb_link", systemLogFileDir=primary)
    tl.info("must-not-land-in-target")
    close_tee_logger(tl)
    assert list(elsewhere.iterdir()) == []
    assert not str(tl.logFileName).startswith(str(shared))


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="needs root to chown")
def test_fallback_refuses_dir_owned_by_another_user(tmp_path, monkeypatch):
    primary, shared = _fallback_setup(tmp_path, monkeypatch)
    private = shared / _private_dir_name()
    private.mkdir(mode=0o700)
    give_away(private, 65534, 65534)
    tl = make_tee_logger(tmp_path, programName="fb_foreign", systemLogFileDir=primary)
    tl.info("must-not-land-in-foreign-dir")
    close_tee_logger(tl)
    assert list(private.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
@pytest.mark.parametrize("backend", [None, "gzip", "bz2", "xz", "zstd"])
def test_log_file_open_does_not_follow_planted_symlink(tmp_path, monkeypatch, capsys, backend):
    if backend == "zstd":
        pytest.importorskip("compression.zstd")
    import datetime

    shared = tmp_path / "shared"
    shared.mkdir()
    import Tee_Logger

    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(shared))
    victim = tmp_path / "victim.txt"
    victim.write_text("original\n")
    day = datetime.date.today().isoformat()
    suffix = {None: "", "gzip": ".gz", "bz2": ".bz2", "xz": ".xz", "zstd": ".zst"}[backend]
    planted = tmp_path / "plant_log" / day / ("plant_" + day + ".log" + suffix)
    planted.parent.mkdir(parents=True)
    planted.symlink_to(victim)
    tl = make_tee_logger(tmp_path, programName="plant", in_place_compression=backend, collapse_single_day_logs=True)
    tl.warning("must-not-reach-victim")
    close_tee_logger(tl)
    assert victim.read_bytes() == b"original\n"
    assert planted.is_symlink()
    assert f"'{planted}'" in capsys.readouterr().err  # the whole path of the log that it could not open


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_a_days_folder_that_is_a_link_gets_no_log(tmp_path, monkeypatch, capsys):
    import datetime
    import tempfile
    import time

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(shared))
    logs = tmp_path / "day_link_log"
    logs.mkdir()
    days = [datetime.date.today() + datetime.timedelta(days=n) for n in (0, 2)]
    today, later = [logs / day.isoformat() for day in days]
    today.symlink_to(elsewhere)
    tl = make_tee_logger(tmp_path, programName="day_link")
    close_tee_logger(tl)
    assert tl.systemLogFileDir == str(shared / _private_dir_name())  # as for any folder it cannot log in
    today.unlink()
    later.symlink_to(elsewhere)
    tl = make_tee_logger(tmp_path, programName="day_link")
    with monkeypatch.context() as patch:
        now = time.time() + 2 * 86400
        patch.setattr(time, "time", lambda: now)
        tl.info("after midnight")
    close_tee_logger(tl)
    assert Path(tl.logFileName).parent == today and "after midnight" in Path(tl.logFileName).read_text()
    assert "Failed to roll over" in capsys.readouterr().err
    assert list(elsewhere.iterdir()) == []


holds_folders = pytest.mark.skipif(not Tee_Logger._HOLDS_FOLDERS, reason="needs folders held open")


def _before_creates_in_held_folders(monkeypatch, act):
    """Run ``act(real_open, name, flags, folder_fd)`` before each create of a log in a folder held open."""
    real_open = os.open

    def open_(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and flags & os.O_APPEND:
            act(real_open, path, flags, kwargs["dir_fd"])
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_)


@holds_folders
@pytest.mark.parametrize("when", ["start", "midnight"])
def test_a_log_that_another_program_creates_at_the_same_moment_is_opened(tmp_path, monkeypatch, capsys, when):
    # macOS: of two that create one file at once in a folder held open, one can be told there is no such file
    import datetime
    import time

    told = []

    def lost(real_open, name, flags, folder):
        if not told:
            fd = real_open(name, flags, 0o666, dir_fd=folder)  # the other program's
            os.write(fd, b"from the other program\n")
            os.close(fd)
            told.append(name)
            raise OSError(errno.ENOENT, os.strerror(errno.ENOENT), name)

    later = datetime.date.today() + datetime.timedelta(days=0 if when == "start" else 2)
    if when == "start":
        _before_creates_in_held_folders(monkeypatch, lost)
    tl = make_tee_logger(tmp_path, programName="both")
    with monkeypatch.context() as patch:
        if when == "midnight":
            _before_creates_in_held_folders(patch, lost)
            now = time.time() + 2 * 86400
            patch.setattr(time, "time", lambda: now)
        tl.info("from this program")
    close_tee_logger(tl)
    log = Path(tl.logFileName)
    assert told and log.parent == tmp_path / "both_log" / later.isoformat()
    assert "from the other program" in log.read_text() and "from this program" in log.read_text()
    assert capsys.readouterr().err == ""


@holds_folders
def test_a_log_whose_folder_was_removed_fails_after_one_more_try(tmp_path, monkeypatch):
    day = tmp_path / "gone_log" / "2020-06-01"
    day.mkdir(parents=True)
    tried = []

    def removed(real_open, name, flags, folder):
        tried.append(name)
        if day.exists():
            day.rmdir()

    _before_creates_in_held_folders(monkeypatch, removed)
    with pytest.raises(FileNotFoundError) as failed:
        Tee_Logger._open_append_nofollow(str(day / "a.log"))
    assert failed.value.filename == str(day / "a.log") and tried == ["a.log"] * 2


@holds_folders
def test_the_second_try_is_in_the_folder_that_is_held(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    day = tmp_path / "held_log" / "2020-06-01"
    day.mkdir(parents=True)
    told = []

    def moved(real_open, name, flags, folder):
        if not told:
            told.append(name)
            day.rename(day.with_name("moved"))
            day.symlink_to(elsewhere)
            raise OSError(errno.ENOENT, os.strerror(errno.ENOENT), name)

    _before_creates_in_held_folders(monkeypatch, moved)
    Tee_Logger._open_append_nofollow(str(day / "a.log")).close()
    assert list(elsewhere.iterdir()) == [] and (day.with_name("moved") / "a.log").exists()


@holds_folders
def test_an_error_without_a_file_name_keeps_its_own_words(tmp_path, monkeypatch):
    # a signal handler's own exception, say, that lands in the open
    (tmp_path / "2020-06-01").mkdir()

    def interrupted(real_open, name, flags, folder):
        raise TimeoutError("the program's own limit")

    _before_creates_in_held_folders(monkeypatch, interrupted)
    with pytest.raises(TimeoutError) as failed:
        Tee_Logger._open_append_nofollow(str(tmp_path / "2020-06-01" / "a.log"))
    assert str(failed.value) == "the program's own limit"


@pytest.mark.skipif(not (hasattr(os, "O_PATH") or hasattr(os, "O_SEARCH")), reason="such a folder cannot be held here")
def test_a_days_folder_that_can_be_written_but_not_listed_gets_its_log(tmp_path, capsys):
    import datetime

    day = tmp_path / "unlisted_log" / datetime.date.today().isoformat()
    day.mkdir(parents=True)
    day.chmod(0o300)
    try:
        tl = make_tee_logger(tmp_path, programName="unlisted")
        tl.info("in it")
        close_tee_logger(tl)
    finally:
        day.chmod(0o700)
    assert Path(tl.logFileName).parent == day and "in it" in Path(tl.logFileName).read_text()
    assert capsys.readouterr().err == ""


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_a_log_folder_that_is_a_link_is_logged_in_and_cleaned_up(tmp_path):
    old = tmp_path / "big_disk" / "2020-06-01"
    old.mkdir(parents=True)
    (old / "a.log").write_text("x\n")
    os.utime(str(old / "a.log"), (1591000000, 1591000000))
    (tmp_path / "moved_log").symlink_to("big_disk")
    tl = make_tee_logger(tmp_path, programName="moved", compressLogAfterMonths=1)
    tl.info("on the big disk")
    close_tee_logger(tl)
    assert "on the big disk" in (tmp_path / "big_disk" / Path(tl.logFileDir).name / Path(tl.logFileName).name).read_text()
    assert (tmp_path / "big_disk" / "2020-06-01.tar.xz").exists() and not old.exists()


def test_banner_goes_to_stderr(tmp_path, capsys):
    tl = make_tee_logger(tmp_path, programName="banner_on", suppressPrintout=False)
    captured = capsys.readouterr()
    assert "Log file: " + tl.logFileName in captured.err
    assert "Log file" not in captured.out
    close_tee_logger(tl)


def test_banner_respects_suppress_printout(tmp_path, capsys):
    tl = make_tee_logger(tmp_path, programName="banner_off", suppressPrintout=True)
    captured = capsys.readouterr()
    assert "Log file" not in captured.out + captured.err
    close_tee_logger(tl)


def test_tee_output_has_no_ansi_codes_when_not_a_tty(tmp_path, capsys):
    tl = make_tee_logger(tmp_path, programName="no_ansi", suppressPrintout=False, disable_colors=...)
    tl.teeprint("plain-text")
    assert "\x1b[" not in capsys.readouterr().out
    close_tee_logger(tl)


def test_default_program_name_drops_extension(tmp_path):
    from Tee_Logger import teeLogger

    tl = teeLogger(systemLogFileDir=str(tmp_path), suppressPrintout=True, compressLogAfterMonths=0, deleteLogAfterYears=0)
    assert tl.name == "test_init_config"
    assert (tmp_path / "test_init_config_log").is_dir()
    close_tee_logger(tl)
