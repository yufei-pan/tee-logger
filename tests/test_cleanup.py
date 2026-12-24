import datetime
import errno
import io
import os
import shutil
import signal
import stat
import sys
import tarfile
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

import Tee_Logger
from Tee_Logger import compress_folder
from log_utils import close_tee_logger, make_tee_logger, wait_for_cleanup

def _backdate(path: Path, day: str):
    stamp = datetime.datetime.strptime(day, "%Y-%m-%d").timestamp() + 12 * 3600
    os.utime(path, (stamp, stamp))


def _seed_day(logs_dir: Path, day: str, text: str = "old", fresh: bool = False):
    """Create a day folder whose file looks like it was last written on that day."""
    day_dir = logs_dir / day
    day_dir.mkdir(parents=True, exist_ok=True)
    log = day_dir / f"sample_{day}.log"
    log.write_text(text + "\n", encoding="utf-8")
    if not fresh:
        _backdate(log, day)
        _backdate(day_dir, day)
    return day_dir


def _archive_members(archive: Path):
    with tarfile.open(archive, "r:xz") as tar:
        return {m.name: (tar.extractfile(m).read() if m.isfile() else None) for m in tar.getmembers()}


def _wait_until(predicate, timeout=2.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_delete_old_year_folders(tmp_path):
    name = "clean_del"
    tl = make_tee_logger(
        tmp_path,
        programName=name,
        deleteLogAfterYears=1,
        compressLogAfterMonths=0,
    )
    logs_dir = tmp_path / f"{name}_log"
    _seed_day(logs_dir, "2000-01-01")
    _seed_day(logs_dir, "2099-01-01")  # far future keeps; or use today
    tl.cleanup_old_logs()
    assert _wait_until(lambda: not (logs_dir / "2000-01-01").exists())
    assert (logs_dir / "2099-01-01").exists()
    close_tee_logger(tl)


def test_compress_old_month_folders(tmp_path):
    name = "clean_cmp"
    tl = make_tee_logger(
        tmp_path,
        programName=name,
        deleteLogAfterYears=0,
        compressLogAfterMonths=1,
    )
    logs_dir = tmp_path / f"{name}_log"
    # ~1 year old day folder name triggers compress when months=1
    _seed_day(logs_dir, "2020-06-01")
    tl.cleanup_old_logs()
    assert _wait_until(lambda: not (logs_dir / "2020-06-01").exists())
    assert (logs_dir / "2020-06-01.tar.xz").exists()
    close_tee_logger(tl)


def test_maintenance_disabled_with_zero(tmp_path):
    name = "clean_off"
    tl = make_tee_logger(
        tmp_path,
        programName=name,
        deleteLogAfterYears=0,
        compressLogAfterMonths=0,
    )
    logs_dir = tmp_path / f"{name}_log"
    _seed_day(logs_dir, "2000-01-01")
    tl.cleanup_old_logs()
    assert (logs_dir / "2000-01-01").exists()
    close_tee_logger(tl)


def test_compress_folder_tarfile_fallback(tmp_path):
    folder = tmp_path / "2019-01-01"
    folder.mkdir()
    (folder / "a.log").write_text("x\n", encoding="utf-8")
    with mock.patch("Tee_Logger.shutil.which", return_value=None):
        assert compress_folder(str(folder), disable_colors=True) is True
    assert not folder.exists()
    assert (tmp_path / "2019-01-01.tar.xz").exists()


def test_constructor_does_not_wait_for_cleanup(tmp_path, monkeypatch):
    logs_dir = tmp_path / "bg_log"
    _seed_day(logs_dir, "2020-06-01")
    started, release = threading.Event(), threading.Event()

    def slow_compress(path, **kwargs):
        started.set()
        release.wait(10)
        return True

    monkeypatch.setattr(Tee_Logger, "compress_folder", slow_compress)
    tl = make_tee_logger(tmp_path, programName="bg", compressLogAfterMonths=1)
    try:
        assert started.wait(5), "cleanup never ran in this process"
    finally:
        release.set()
        close_tee_logger(tl)


def test_cleanup_failure_is_reported(tmp_path, monkeypatch, capsys):
    logs_dir = tmp_path / "rep_log"
    _seed_day(logs_dir, "2000-01-01")
    tl = make_tee_logger(tmp_path, programName="rep")

    def broken_rmtree(path, *a, **k):
        raise PermissionError("simulated")

    monkeypatch.setattr(Tee_Logger.shutil, "rmtree", broken_rmtree)
    tl.deleteLogAfterYears = 1
    tl.cleanup_old_logs()
    assert "simulated" in capsys.readouterr().err
    close_tee_logger(tl)


@pytest.mark.skipif(os.name == "nt", reason="fake tar is a shell script")
@pytest.mark.parametrize("ignored", [False, True])
def test_compress_folder_survives_failing_tar(tmp_path, monkeypatch, ignored):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_tar = bin_dir / "tar"
    # Behaves like GNU tar dying halfway: honours --remove-files, then fails.
    fake_tar.write_text(
        "#!/bin/sh\n"
        "for a in \"$@\"; do [ \"$a\" = --remove-files ] && rm -rf ./*/*; done\n"
        "echo 'tar: simulated failure' >&2\n"
        "exit 2\n"
    )
    fake_tar.chmod(0o755)
    (bin_dir / "xz").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "xz").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")

    # where a program ignores SIGCHLD, Python reads 0 for every child: the empty archive was taken for the day
    before = signal.signal(signal.SIGCHLD, signal.SIG_IGN if ignored else signal.SIG_DFL)
    try:
        assert compress_folder(str(folder), disable_colors=True) is True
    finally:
        signal.signal(signal.SIGCHLD, before)
    assert not folder.exists()
    members = _archive_members(logs / "2019-01-01.tar.xz")
    assert members["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


def test_compress_folder_missing_folder_writes_nothing(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    assert compress_folder(str(logs / "2019-01-01"), disable_colors=True) is False
    assert list(logs.iterdir()) == []


@pytest.mark.parametrize("archived", [False, True])
def test_cleanup_resumes_stale_compression_claim(tmp_path, archived):
    name = "claim_stale"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    claim = logs_dir / "2020-06-01.compressing-99999"
    _seed_day(claim, "2020-06-01", text="half-done")
    _backdate(claim, "2020-06-01")
    if archived:  # a run that crashed with its archive in place: its claim is finished, not left alone as a day-folder is
        (logs_dir / "2020-06-01.tar.xz").write_bytes(b"")
    tl.cleanup_old_logs()
    assert not claim.exists()
    members = _archive_members(logs_dir / "2020-06-01.tar.xz")
    assert members["2020-06-01/sample_2020-06-01.log"] == b"half-done\n"
    close_tee_logger(tl)


def test_cleanup_leaves_fresh_claim_alone(tmp_path):
    name = "claim_fresh"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1, deleteLogAfterYears=1)
    claim = logs_dir / "2020-06-01.compressing-99999"
    _seed_day(claim, "2020-06-01")  # claim dir itself keeps a fresh mtime: someone is working on it
    tl.cleanup_old_logs()
    assert (claim / "2020-06-01" / "sample_2020-06-01.log").exists()
    assert not (logs_dir / "2020-06-01.tar.xz").exists()
    close_tee_logger(tl)


def test_cleanup_finishes_stale_deletion(tmp_path):
    name = "del_stale"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    leftover = logs_dir / "2020-06-01.deleting-99999"
    _seed_day(leftover, "2020-06-01")
    _backdate(leftover, "2020-06-01")
    tl.cleanup_old_logs()
    assert not leftover.exists()
    close_tee_logger(tl)


def test_cleanup_ages_folders_by_name_not_ctime(tmp_path):
    name = "by_name"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    _seed_day(logs_dir, "2020-06-01")  # mtime backdated, but ctime is now (like a restored backup)
    tl.cleanup_old_logs()
    assert (logs_dir / "2020-06-01.tar.xz").exists()
    close_tee_logger(tl)


def test_cleanup_skips_a_folder_named_after_no_real_date(tmp_path, capsys):
    name = "bad_date"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    _seed_day(logs_dir, "2020-13-45", fresh=True)  # its age can only come from its name
    _seed_day(logs_dir, "2020-06-01")
    tl.cleanup_old_logs()
    assert (logs_dir / "2020-13-45").is_dir()
    assert (logs_dir / "2020-06-01.tar.xz").exists()  # the rest is still cleaned up
    assert "2020-13-45" in capsys.readouterr().err
    close_tee_logger(tl)


@pytest.mark.parametrize("setting", ["compressLogAfterMonths", "deleteLogAfterYears"])
def test_cleanup_skips_recently_written_folder(tmp_path, setting):
    name = "busy_" + setting
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, **{setting: 1})
    _seed_day(logs_dir, "2020-06-01", text="still being written", fresh=True)
    tl.cleanup_old_logs()
    assert (logs_dir / "2020-06-01" / "sample_2020-06-01.log").read_text() == "still being written\n"
    assert not (logs_dir / "2020-06-01.tar.xz").exists()
    close_tee_logger(tl)


def test_a_log_unpacked_beside_its_days_archive_does_not_replace_the_archive(tmp_path):
    # 6.55 archived the folder with the one log in it, over the archive that held them all
    tl = make_tee_logger(tmp_path, programName="unpacked", compressLogAfterMonths=1)
    logs_dir = tmp_path / "unpacked_log"
    day = _seed_day(logs_dir, "2020-06-01")
    (day / "other.log").write_text("the rest of the day\n")
    _backdate(day / "other.log", "2020-06-01")
    tl.cleanup_old_logs()
    archive = logs_dir / "2020-06-01.tar.xz"
    before = archive.read_bytes()
    assert _archive_members(archive)["2020-06-01/other.log"] == b"the rest of the day\n" and not day.exists()
    _seed_day(logs_dir, "2020-06-01")  # one of the two, unpacked with the time it had
    tl.cleanup_old_logs()
    assert archive.read_bytes() == before and [p.name for p in day.iterdir()] == ["sample_2020-06-01.log"]
    tl.deleteLogAfterYears = 1
    tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert not archive.exists() and not day.exists()
    assert f"Skipping {day} as its archive is there" in Path(tl.logFileName).read_text(encoding="utf-8")


# --- the archive is on disk before the logs go (6.45) ---

@pytest.fixture
def record_compression():
    """Start recording fsync, replace, the rename for deletion and rmtree, still running each for real.

    ``start(parent, fsync_errors)`` returns the event list; ``parent`` is the folder holding the archive,
    so a directory fsync is "fsync-dir" for it and "fsync-other-dir" for any other directory.
    ``fsync_errors`` maps "file" or "dir" to an errno that kind of fsync raises instead. ``start.stop()``
    undoes only these patches, so a ``tar_backend`` patch stays.
    """
    mp = pytest.MonkeyPatch()

    def start(parent, fsync_errors=None):
        events = []
        real_fsync, real_replace, real_rename, real_rmtree = os.fsync, os.replace, os.rename, shutil.rmtree

        def fsync(fd):
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode):
                kind = "file"
                events.append("fsync-file")
            else:
                kind = "dir"
                events.append("fsync-dir" if os.path.samestat(info, os.stat(str(parent))) else "fsync-other-dir")
            if fsync_errors and kind in fsync_errors:
                raise OSError(fsync_errors[kind], os.strerror(fsync_errors[kind]))
            return real_fsync(fd)

        def replace(src, dst):
            events.append("replace")
            return real_replace(src, dst)

        def rename(src, dst):
            if ".deleting-" in str(dst):
                events.append("rename-to-deleting")
            return real_rename(src, dst)

        def rmtree(path, *args, **kwargs):
            events.append("rmtree")
            return real_rmtree(path, *args, **kwargs)

        mp.setattr(Tee_Logger.os, "fsync", fsync)
        mp.setattr(Tee_Logger.os, "replace", replace)
        mp.setattr(Tee_Logger.os, "rename", rename)
        mp.setattr(Tee_Logger.shutil, "rmtree", rmtree)
        return events

    start.stop = mp.undo
    yield start
    mp.undo()


@pytest.fixture(params=["tar-cli", "tarfile"])
def tar_backend(request, monkeypatch):
    if request.param == "tarfile":
        monkeypatch.setattr(Tee_Logger.shutil, "which", lambda name: None)
    elif os.name == "nt" or not (shutil.which("tar") and shutil.which("xz")):
        pytest.skip("no tar and xz on PATH")
    return request.param


# Windows cannot open a directory to sync it, so there the directory fsync is skipped.
_DIR_SYNC = ["fsync-dir"] if os.name != "nt" else []
_ORDER = ["fsync-file", "replace"] + _DIR_SYNC + ["rename-to-deleting", "rmtree"]


def test_compress_folder_syncs_archive_before_replace_and_directory_before_removal(tmp_path, record_compression, tar_backend):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs)
    assert compress_folder(str(folder), disable_colors=True) is True
    # the directory synced is the one holding the archive, not the claim inside it
    assert events[:len(_ORDER)] == _ORDER
    assert events.count("fsync-file") == 1 and "fsync-other-dir" not in events
    members = _archive_members(logs / "2019-01-01.tar.xz")
    assert members["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


def test_compress_folder_archive_fsync_error_puts_the_folder_back(tmp_path, record_compression, tar_backend, capsys):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs, {"file": errno.EIO})
    assert compress_folder(str(folder), disable_colors=True) is False
    assert "replace" not in events and "rename-to-deleting" not in events
    assert (folder / "sample_2019-01-01.log").read_text() == "precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01"]  # no archive, no claim, no temp file
    assert "Failed to sync the archive" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="Windows does not sync a directory")
def test_compress_folder_directory_fsync_error_keeps_the_logs_and_a_later_run_finishes(tmp_path, record_compression, tar_backend, capsys):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs, {"dir": errno.EIO})
    assert compress_folder(str(folder), disable_colors=True) is False
    assert "rename-to-deleting" not in events and "rmtree" not in events
    claim = logs / f"2019-01-01.compressing-{os.getpid()}"
    assert (claim / "2019-01-01" / "sample_2019-01-01.log").read_text() == "precious\n"
    assert "Failed to compress folder" in capsys.readouterr().err
    record_compression.stop()  # the tar backend stays
    # a later cleanup takes over the claim (what a stale one gets) and finishes
    assert compress_folder(str(claim), disable_colors=True) is True
    members = _archive_members(logs / "2019-01-01.tar.xz")
    assert members["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOSYS, getattr(errno, "ENOTSUP", errno.EINVAL)])
def test_compress_folder_carries_on_where_fsync_is_unsupported(tmp_path, record_compression, tar_backend, code):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs, {"file": code, "dir": code})
    assert compress_folder(str(folder), disable_colors=True) is True
    assert events[:len(_ORDER)] == _ORDER
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


def _fail_opening(monkeypatch, logs, code):
    real_open = os.open

    def open_(path, flags, *args, **kwargs):
        if os.fspath(path) == str(logs):
            raise OSError(code, os.strerror(code))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(Tee_Logger.os, "open", open_)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM])
def test_compress_folder_carries_on_where_a_directory_cannot_be_opened(tmp_path, monkeypatch, tar_backend, code):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    _fail_opening(monkeypatch, logs, code)  # a mode 0300 directory, or Windows
    assert compress_folder(str(folder), disable_colors=True) is True
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


@pytest.mark.skipif(os.name == "nt", reason="Windows does not open a directory to sync it")
@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE, errno.EIO, errno.ENOMEM])
def test_compress_folder_keeps_the_logs_when_a_directory_open_fails_for_real(tmp_path, monkeypatch, tar_backend, code, capsys):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    _fail_opening(monkeypatch, logs, code)
    assert compress_folder(str(folder), disable_colors=True) is False
    claim = logs / f"2019-01-01.compressing-{os.getpid()}"
    assert (claim / "2019-01-01" / "sample_2019-01-01.log").read_text() == "precious\n"
    assert "Failed to compress folder" in capsys.readouterr().err


def test_cleanup_leaves_a_folder_named_with_other_digits(tmp_path):
    # a day-folder's date is ASCII digits only: 6.47 skipped "２０２０-０６-０１" with an error, and
    # read with int() it would be dated 2020-06-01 and deleted
    name = "other_digits"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, deleteLogAfterYears=1)
    old = _seed_day(logs_dir, "2020-06-01")
    others = [logs_dir / "２０２０-０６-０１", logs_dir / "٢٠٢٠-٠٦-٠١"]
    for other in others:
        shutil.copytree(str(old), str(other))  # copy2 keeps the backdated times
    tl.cleanup_old_logs()
    assert not old.exists()
    assert all(other.is_dir() for other in others)
    close_tee_logger(tl)


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="needs SIGUSR1")
def test_a_signal_handlers_midnight_cleans_up_when_it_interrupted_a_stdout_write(tmp_path, monkeypatch):
    # the first record after midnight begins that day's cleanup, and a signal handler's record does
    # it inside whatever its thread was doing. 6.48 scanned the folder right there: inside a stdout
    # write, the scan's "Compressing log dir" line met "reentrant call", and the cleanup waited for
    # the next midnight. The signal is sent from inside stdout's raw write.
    name = "sig_cleanup"
    logs_dir = tmp_path / f"{name}_log"
    day = (datetime.date.today() - datetime.timedelta(days=29)).isoformat()
    _seed_day(logs_dir, day)  # compressed after 30 days: at the midnight two days on, not at the start
    printed, armed = [], []

    class SignalingRaw(io.RawIOBase):
        def writable(self):
            return True

        def write(self, data):
            if armed:
                armed.pop()
                os.kill(os.getpid(), signal.SIGUSR1)  # the handler runs here, inside BufferedWriter.write
            printed.append(bytes(data))
            return len(data)

    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BufferedWriter(SignalingRaw(), 16), encoding="utf-8",
                                                        write_through=True))
    tl = make_tee_logger(tmp_path, program_name=name, suppressPrintout=False, compressLogAfterMonths=1)
    assert (logs_dir / day).is_dir()
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    old = signal.signal(signal.SIGUSR1, lambda signum, frame: tl.info("after-midnight"))
    armed.append(True)
    try:
        print("a line of the program's own, longer than the buffer")
    finally:
        sent = not armed
        del armed[:]  # a print held back in a buffer sends no signal once the handler is gone
        signal.signal(signal.SIGUSR1, old)
    wait_for_cleanup()
    monkeypatch.undo()
    close_tee_logger(tl)
    assert sent, "the signal was not sent"
    assert "Failed" not in errors.getvalue() and "Logging error" not in errors.getvalue(), errors.getvalue()
    assert (logs_dir / f"{day}.tar.xz").exists() and not (logs_dir / day).exists()
    assert f"Compressing log dir {day}".encode() in b"".join(printed)
    text = Path(tl.logFileName).read_text(encoding="utf-8")  # the new day's file holds both records
    assert "after-midnight" in text and f"Compressing log dir {day}" in text, text


def test_the_cleanups_lines_name_this_module_as_their_caller(tmp_path):
    # the cleanup thread scans the folder, so its lines come from no line of the program's: they name
    # the module's own, as the cleanup's error lines and the "Continued from" line do
    import re

    name = "cleanup_caller"
    logs_dir = tmp_path / f"{name}_log"
    _seed_day(logs_dir, "2020-06-01")
    _seed_day(logs_dir, "2020-07-01", fresh=True)
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    close_tee_logger(tl)
    lines = [l for l in Path(tl.logFileName).read_text(encoding="utf-8").splitlines() if "log dir" in l or "Skipping" in l]
    assert len(lines) == 2, lines
    assert all(re.search(r"\[Tee_Logger:\d+ *\] (Compressing log dir 2020-06-01|Skipping .*2020-07-01)", l) for l in lines), lines


def test_a_cleanup_that_cannot_start_a_thread_is_reported(tmp_path, monkeypatch):
    # a process at its thread limit: the logger still starts, and the record that crosses midnight is
    # still written, each saying the cleanup did not start (6.48 raised from the constructor, or from
    # the program's own log call)
    name = "no_thread"
    _seed_day(tmp_path / f"{name}_log", "2020-06-01")  # something to do at the start

    def cannot_start(self):
        raise RuntimeError("can't start new thread")

    errors = io.StringIO()
    monkeypatch.setattr(sys, "stderr", errors)
    monkeypatch.setattr(threading.Thread, "start", cannot_start)
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    tl.info("after midnight")
    monkeypatch.undo()
    close_tee_logger(tl)
    assert errors.getvalue().count("Failed to start the cleanup") == 2, errors.getvalue()
    assert "can't start new thread" in errors.getvalue()
    assert "after midnight" in Path(tl.logFileName).read_text(encoding="utf-8")


def test_a_start_with_nothing_to_clean_starts_no_thread(tmp_path, monkeypatch):
    # a daemon that forks right after the constructor must not fork a thread of ours along: Python
    # 3.12 and later warn about a fork with threads, and a lock such a thread holds stays held in
    # the child. Midnight's scan runs in the thread; the start's runs in the constructor.
    started = []
    real_start = threading.Thread.start

    def start(self):
        started.append(self.name)
        return real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    tl = make_tee_logger(tmp_path, compressLogAfterMonths=1, deleteLogAfterYears=1)
    monkeypatch.undo()
    close_tee_logger(tl)
    assert "teeLogger-cleanup" not in started, started


def test_the_cleanup_thread_is_no_daemon_when_a_daemon_thread_starts_it(tmp_path, monkeypatch):
    # a thread takes "daemon" from the thread that starts it: when a daemon thread logged the first
    # record after midnight, the exit did not wait for the cleanup and cut an archive off
    daemons = []
    real_start = threading.Thread.start

    def start(self):
        if self.name == "teeLogger-cleanup":
            daemons.append(self.daemon)
        return real_start(self)

    tl = make_tee_logger(tmp_path)
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    monkeypatch.setattr(threading.Thread, "start", start)
    worker = threading.Thread(target=tl.info, args=("after midnight",), daemon=True)
    worker.start()
    worker.join()
    monkeypatch.undo()
    close_tee_logger(tl)
    assert daemons == [False], daemons
