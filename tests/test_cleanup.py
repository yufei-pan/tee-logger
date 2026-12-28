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
import unicodedata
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


def _seed_yesterday(logs_dir: Path):
    """The folder of the day before, as nearly every program has one: where no other day is recent, no log is deleted."""
    return _seed_day(logs_dir, (datetime.date.today() - datetime.timedelta(days=1)).isoformat())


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


@pytest.fixture(params=["lzma", "xz"])
def archiver(request, monkeypatch):
    """What compresses an archive: Python's lzma, or the system's xz in a Python that was built without it."""
    if request.param == "xz":
        if not shutil.which("xz"):
            pytest.skip("no xz on PATH")
        monkeypatch.setattr(Tee_Logger, "_compression_available", lambda name: False)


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
    _seed_yesterday(logs_dir)
    tl = make_tee_logger(tmp_path, programName="rep")

    def broken_rmtree(path, *a, **k):
        raise PermissionError("simulated")

    monkeypatch.setattr(Tee_Logger.shutil, "rmtree", broken_rmtree)
    tl.deleteLogAfterYears = 1
    tl.cleanup_old_logs()
    assert "simulated" in capsys.readouterr().err
    close_tee_logger(tl)


@pytest.mark.skipif(os.name == "nt", reason="fake xz is a shell script")
@pytest.mark.parametrize("xz, reason", [
    ("echo half an archive; echo simulated failure >&2; exit 1", "simulated failure"),
    ("echo half an archive; kill -9 $$", "xz ended early"),  # as the kernel does when memory runs out: not a word
    (None, "nor xz is there"),
], ids=["fails", "killed", "not there"])
@pytest.mark.parametrize("ignored", [False, True])
def test_a_python_without_lzma_keeps_the_day_when_the_systems_xz_does_not_end_well(tmp_path, monkeypatch, capsys, ignored, xz, reason):
    monkeypatch.setattr(Tee_Logger, "_compression_available", lambda name: False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if xz:
        (bin_dir / "xz").write_text("#!/bin/sh\n" + xz + "\n")
        (bin_dir / "xz").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")

    # where a program ignores SIGCHLD, Python reads 0 for every child: a cut archive was taken for the day
    before = signal.signal(signal.SIGCHLD, signal.SIG_IGN if ignored else signal.SIG_DFL)
    try:
        assert compress_folder(str(folder), disable_colors=True) is False
    finally:
        signal.signal(signal.SIGCHLD, before)
    assert (folder / "sample_2019-01-01.log").read_text() == "precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01"]
    assert reason in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_an_archive_holds_what_tarfile_makes_of_the_folder(tmp_path, archiver):
    day = tmp_path / "2019-01-01"
    (day / "sub" / "empty").mkdir(parents=True)
    (day / "a.log").write_bytes(b"x" * 3000000)  # more than one read
    (day / "sub" / "b.log").write_bytes(b"")
    (day / "sub" / "\u65e5 \u00e9.log").write_bytes(b"named")
    (day / ("long" * 40)).write_bytes(b"a name longer than a tar header's field")
    try:
        with open(os.path.join(os.fsencode(str(day)), b"\xff.log"), "wb") as fh:
            fh.write(b"no UTF-8")
    except OSError:
        pass  # macOS takes no such name
    os.link(str(day / "a.log"), str(day / "sub" / "c.log"))
    os.symlink("../a.log", str(day / "sub" / "link"))
    os.symlink("nowhere", str(day / "dangling"))
    os.symlink(".", str(day / "loop"))
    (day / "a.log").chmod(0o640)
    (day / "sub").chmod(0o2750)
    for path in (day / "a.log", day / "sub", day):
        _backdate(path, "2019-01-01")
    by_tarfile = io.BytesIO()
    with tarfile.open(fileobj=by_tarfile, mode="w", format=tarfile.GNU_FORMAT) as tar:
        tar.add(str(day), "2019-01-01")
    by_tarfile.seek(0)

    def listed(tar):
        # (a file with two names is stored at the first of them, whose order tarfile left to the disk up to 3.6)
        return {m.name: (m.isreg() or m.islnk() or m.type, m.mode, m.uid, m.gid, m.uname if not m.issym() else "", m.mtime, m.issym() and m.linkname,
                         (m.isreg() or m.islnk()) and tar.extractfile(m).read()) for m in tar}

    with tarfile.open(fileobj=by_tarfile) as tar:
        expected = listed(tar)
    assert compress_folder(str(day), disable_colors=True) is True
    with tarfile.open(str(tmp_path / "2019-01-01.tar.xz")) as tar:
        assert listed(tar) == expected and len(expected) >= 11
        assert tar.pax_headers == {} and tar.getmember("2019-01-01/sub/\u65e5 \u00e9.log").pax_headers == {}  # (which not every reader knows)


@pytest.mark.skipif(os.name == "nt", reason="Windows does not remove a program's current folder")
def test_a_program_whose_current_folder_was_removed_archives_too(tmp_path, monkeypatch, archiver):
    folder = _seed_day(tmp_path / "logs", "2019-01-01")
    (tmp_path / "start").mkdir()
    with monkeypatch.context() as patch:
        patch.chdir(tmp_path / "start")
        (tmp_path / "start").rmdir()
        assert compress_folder(str(folder), disable_colors=True) is True


@pytest.mark.parametrize("change", ["grows", "is cut"])
def test_a_day_whose_log_changes_while_it_is_archived_is_put_back(tmp_path, monkeypatch, capsys, change):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    real_addfile = tarfile.TarFile.addfile

    def addfile(self, info, fileobj=None):
        if info.isreg():  # its size is taken, what it holds is not yet
            with open(str(next(logs.glob("*/2019-01-01/*.log"))), "ab") as fh:
                fh.write(b"one more\n") if change == "grows" else fh.truncate(3)
        return real_addfile(self, info, fileobj)

    monkeypatch.setattr(tarfile.TarFile, "addfile", addfile)
    assert compress_folder(str(folder), disable_colors=True) is False
    assert (folder / "sample_2019-01-01.log").read_text() == ("precious\none more\n" if change == "grows" else "pre")
    assert [p.name for p in logs.iterdir()] == ["2019-01-01"]
    assert f"Failed to compress folder {folder} due to" in capsys.readouterr().err  # (which of a machine's log folders)


@pytest.mark.parametrize("in_the_way", ["2019-01-01", "2019-01-01.tar.xz"])
def test_a_day_that_cannot_be_archived_is_put_back_or_else_stays_in_its_claim(tmp_path, monkeypatch, in_the_way):
    # a folder is there anew where the day is put back to, or where its archive goes
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    write_archive = Tee_Logger._write_archive

    def meanwhile(*args):
        write_archive(*args)
        _seed_day(logs, in_the_way, text="new", fresh=True)
        if in_the_way == folder.name:
            raise OSError("simulated")

    monkeypatch.setattr(Tee_Logger, "_write_archive", meanwhile)
    assert compress_folder(str(folder), disable_colors=True) is False
    kept = folder if in_the_way != folder.name else next(logs.glob("*.compressing-*")) / folder.name
    assert (kept / "sample_2019-01-01.log").read_text() == "precious\n"
    assert (logs / in_the_way / f"sample_{in_the_way}.log").read_text() == "new\n"


@pytest.mark.skipif(not hasattr(os, "O_NONBLOCK"), reason="nothing to clear")
def test_the_reads_and_writes_of_a_cleanup_wait_where_the_file_system_can_make_them(tmp_path, monkeypatch, archiver):
    # Lustre fails those of a file opened with O_NONBLOCK while another program has a group lock on the file
    folder = _seed_day(tmp_path / "logs", "2019-01-01")
    waits = {}
    real_open = Tee_Logger._Folder.open

    def open_(self, name, *args):
        file = real_open(self, name, *args)
        waits[name] = os.get_blocking(file.fileno())
        return file

    monkeypatch.setattr(Tee_Logger._Folder, "open", open_)
    assert compress_folder(str(folder), disable_colors=True) is True
    assert "sample_2019-01-01.log" in waits and len(waits) > 1 and all(waits.values())


@pytest.mark.skipif(not hasattr(os, "mkfifo") or not Tee_Logger._HOLDS_FOLDERS, reason="needs pipes with names")
@pytest.mark.parametrize("put", ["before", "meanwhile"])
def test_a_pipe_in_a_day_does_not_hold_the_cleanup_up(tmp_path, monkeypatch, put):
    folder = _seed_day(tmp_path / "logs", "2019-01-01", text="precious")
    os.mkfifo(str(folder / "a-pipe"))
    (folder / "one.log").write_text("the place that the pipe takes\n")
    real_open = Tee_Logger._Folder.open

    def open_(self, name, *args):
        if name == "one.log" and put == "meanwhile":
            os.replace("a-pipe", name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        return real_open(self, name, *args)

    monkeypatch.setattr(Tee_Logger._Folder, "open", open_)
    result = []
    thread = threading.Thread(target=lambda: result.append(compress_folder(str(folder), disable_colors=True)), daemon=True)
    thread.start()
    thread.join(20)
    assert result == [True]
    members = _archive_members(tmp_path / "logs" / "2019-01-01.tar.xz")
    assert members["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert members["2019-01-01/one.log"] == (None if put == "meanwhile" else b"the place that the pipe takes\n")


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.filterwarnings("ignore:.*fork.*:DeprecationWarning")
def test_a_child_forked_while_an_archive_is_written_does_not_hold_it_up(tmp_path, monkeypatch, archiver):
    # (the archive would wait for a child that lives on, if a pipe led to it)
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01")
    for i in range(4):
        (folder / f"{i}.log").write_bytes(os.urandom(100000))
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    reached, go_on = threading.Event(), threading.Event()
    real_open = Tee_Logger._Folder.open

    def open_(self, name, *args):
        if name == "2.log":
            reached.set()
            go_on.wait(30)
        return real_open(self, name, *args)

    monkeypatch.setattr(Tee_Logger._Folder, "open", open_)
    thread = threading.Thread(target=compress_folder, args=(str(folder),))
    thread.start()
    assert reached.wait(30)
    wait_here, end = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(end)
        os.read(wait_here, 1)
        os._exit(0)
    go_on.set()
    thread.join(30)
    ended = not thread.is_alive()
    os.close(end)
    os.close(wait_here)
    os.waitpid(pid, 0)
    assert ended, "the archive waits for the child"
    members = _archive_members(logs / "2019-01-01.tar.xz")
    assert {name.split("/", 1)[1]: data for name, data in members.items() if "/" in name} == before


def test_of_two_that_take_a_claim_over_at_once_one_gets_it_with_the_claims_own_pid_too(tmp_path, monkeypatch):
    # containers that share a log folder: the pid of each is 1, and so was that of the run which left the claim
    logs = tmp_path / "logs"
    claim = logs / f"2019-01-01.compressing-{os.getpid()}"
    _seed_day(claim, "2019-01-01", text="precious")
    real_fsync, second, claims = os.fsync, [], []

    def fsync(fd):
        if not second:  # the first has written its archive, and moves it next
            second.append(None)
            claims.extend(p.name for p in logs.iterdir())
            second[0] = compress_folder(str(claim), disable_colors=True)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    assert [compress_folder(str(claim), disable_colors=True)] + second == [True, False]
    # renamed, to a name that no pid has: with the 0 behind it, the claim of pid 1 would be pid 10's
    assert claims == [f"2019-01-01.compressing-0{os.getpid()}"]
    assert _archive_members(logs / "2019-01-01.tar.xz")["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert [p.name for p in logs.iterdir()] == ["2019-01-01.tar.xz"]


def test_compress_folder_missing_folder_writes_nothing(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    assert compress_folder(str(logs / "2019-01-01"), disable_colors=True) is False
    assert list(logs.iterdir()) == []


@pytest.fixture(params=["links", "no links"])
def hard_links(request, monkeypatch):
    """A log folder on a file system that has hard links, and on one that has none (FAT, some network ones)."""
    if request.param == "no links":
        def link(*args, **kwargs):
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))

        monkeypatch.setattr(os, "link", link)


@pytest.mark.parametrize("archive", [None, "its own", "another"])
def test_cleanup_resumes_stale_compression_claim(tmp_path, capsys, hard_links, archive):
    name = "claim_stale"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    claim = logs_dir / "2020-06-01.compressing-99999"
    _seed_day(claim, "2020-06-01", text="half-done")
    _backdate(claim, "2020-06-01")
    there = logs_dir / "2020-06-01.tar.xz"
    if archive == "its own":  # a run that was killed with its archive in place: its claim is finished, not put back
        shutil.copytree(str(claim / "2020-06-01"), str(tmp_path / "2020-06-01"))
        assert compress_folder(str(tmp_path / "2020-06-01"))
        (tmp_path / "2020-06-01.tar.xz").rename(there)
    elif archive:
        there.write_bytes(b"another")
    tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert not claim.exists()
    if archive == "another":
        assert there.read_bytes() == b"another"
        assert (logs_dir / "2020-06-01" / "sample_2020-06-01.log").read_text() == "half-done\n"
    else:
        assert _archive_members(there)["2020-06-01/sample_2020-06-01.log"] == b"half-done\n"
        assert not (logs_dir / "2020-06-01").exists() and capsys.readouterr().err == ""


@pytest.mark.parametrize("claim_is", ["a day old", "new"])
def test_a_day_that_is_there_twice_loses_neither(tmp_path, capsys, hard_links, claim_is):
    # beside the claim that a killed cleanup left, a new folder of that day: put back by hand, or made under a clock that
    # repeats the date. 6.59 archived both, and the second archive took the place of the first, whose logs were gone
    tl = make_tee_logger(tmp_path, programName="twice", compressLogAfterMonths=1)
    logs_dir = tmp_path / "twice_log"
    day = _seed_day(logs_dir, "2020-06-01", text="the folder's")
    claim = logs_dir / "2020-06-01.compressing-99999"
    _seed_day(claim, "2020-06-01", text="the claim's")
    if claim_is == "new":  # it waits for a day, while the folder is archived
        tl.cleanup_old_logs()
    _backdate(claim, "2020-06-01")
    for _ in range(2):  # nothing more comes of the second one
        tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert _archive_members(logs_dir / "2020-06-01.tar.xz")["2020-06-01/sample_2020-06-01.log"] == b"the folder's\n"
    assert (day / "sample_2020-06-01.log").read_text() == "the claim's\n"
    assert not list(logs_dir.glob("*ing-*"))
    err = capsys.readouterr().err
    assert err == f"[ERROR] Failed to compress folder {claim} due to 2020-06-01.tar.xz is there and differs, so both are kept\n"


def test_a_claim_beside_the_archive_and_a_folder_of_its_day_waits(tmp_path, capsys):
    # it could neither get the archive's name nor be put back: each cleanup packed it again, and left that copy in it
    tl = make_tee_logger(tmp_path, programName="thrice", compressLogAfterMonths=1)
    logs_dir = tmp_path / "thrice_log"
    day = _seed_day(logs_dir, "2020-06-01", text="the archive's")
    assert compress_folder(str(day))
    _seed_day(logs_dir, "2020-06-01", text="the folder's")
    claim = logs_dir / "2020-06-01.compressing-99999"
    _seed_day(claim, "2020-06-01", text="the claim's")
    _backdate(claim, "2020-06-01")
    before = sorted(logs_dir.rglob("2020-*"))
    empty = logs_dir / "2020-06-01.compressing-99998"  # of a run that was killed as it had put its day back: this one goes
    empty.mkdir()
    _backdate(empty, "2020-06-01")
    tl.cleanup_old_logs()
    assert sorted(logs_dir.rglob("2020-*")) == before and capsys.readouterr().err == ""
    shutil.rmtree(str(day))
    tl.cleanup_old_logs()  # now it can be put back
    close_tee_logger(tl)
    assert not claim.exists() and (day / "sample_2020-06-01.log").read_text() == "the claim's\n"


def test_of_two_that_archive_one_day_at_once_neither_replaces_the_others_archive(tmp_path, monkeypatch):
    # one has the folder, the other the claim beside it: the second archive is put in place just before the first would be
    folder = _seed_day(tmp_path, "2020-06-01", text="the folder's")
    claim = tmp_path / "2020-06-01.compressing-99999"
    _seed_day(claim, "2020-06-01", text="the claim's")
    second = []

    def just_before(real):
        def call(src, dst, **kwargs):
            if str(dst).endswith(".tar.xz") and not second:
                second.append(None)
                with monkeypatch.context() as patch:
                    patch.setattr(os, "getpid", lambda: 4242)  # it is another program's
                    second[0] = compress_folder(str(claim), disable_colors=True)
            return real(src, dst, **kwargs)
        return call

    monkeypatch.setattr(os, "link", just_before(os.link))
    monkeypatch.setattr(os, "replace", just_before(os.replace))
    assert [compress_folder(str(folder), disable_colors=True)] + second == [False, True]
    assert _archive_members(tmp_path / "2020-06-01.tar.xz")["2020-06-01/sample_2020-06-01.log"] == b"the claim's\n"
    assert (folder / "sample_2020-06-01.log").read_text() == "the folder's\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2020-06-01", "2020-06-01.tar.xz"]


@pytest.mark.parametrize("archived", [False, True])
def test_a_claim_with_no_day_in_it_is_removed_and_no_archive_is_claimed_for_it(tmp_path, archived):
    # a run that ended before it moved the day in
    (tmp_path / "2020-06-01.compressing-99999").mkdir()
    if archived:
        (tmp_path / "2020-06-01.tar.xz").write_bytes(b"whole")
    assert compress_folder(str(tmp_path / "2020-06-01.compressing-99999"), disable_colors=True) is archived
    assert [(p.name, p.read_bytes()) for p in tmp_path.iterdir()] == [("2020-06-01.tar.xz", b"whole")] * archived


# HFS+ lists an accented letter as two characters; FAT and SMB keep no dot at a name's end
_LISTED = {"caf\u00e9": lambda name: unicodedata.normalize("NFD", name), "logs.": lambda name: name.rstrip(".")}


@pytest.mark.parametrize("name", sorted(_LISTED))
def test_a_folder_is_archived_whatever_form_a_listing_gives_its_name_in(tmp_path, monkeypatch, hard_links, name):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "a.log").write_bytes(b"first\n")
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda where: [_LISTED[name](entry) for entry in real_listdir(where)])
    assert compress_folder(str(folder), disable_colors=True) is True
    archive = tmp_path / (name + ".tar.xz")
    assert _archive_members(archive)[name + "/a.log"] == b"first\n"
    folder.mkdir()  # another folder of that name: it does not get the first one's archive
    (folder / "a.log").write_bytes(b"second\n")
    assert compress_folder(str(folder), disable_colors=True) is False
    assert _archive_members(archive)[name + "/a.log"] == b"first\n" and (folder / "a.log").read_bytes() == b"second\n"


@pytest.mark.parametrize("left", ["a run's own files", "something else"])
def test_a_claim_without_its_day_goes_only_when_all_in_it_is_a_runs_own(tmp_path, capsys, left):
    claim = tmp_path / "2020-06-01.compressing-99999"
    claim.mkdir()
    for own in ("compressing-7.tmp", "compressing-7.tmp.mode", "compressing-7.tmp.tar", "tar.xz.tmp"):  # the last one of 6.56 or older
        (claim / ("2020-06-01." + own)).write_bytes(b"part")
    if left == "something else":
        (claim / "not the day").mkdir()
        (claim / "not the day" / "a.log").write_bytes(b"precious")
    assert compress_folder(str(claim), disable_colors=True) is False
    err = capsys.readouterr().err
    if left == "something else":
        assert b"precious" in _held(tmp_path) and "holds what was not archived, so it is kept" in err
    else:
        assert list(tmp_path.iterdir()) == [] and err == ""


def test_a_claim_that_cannot_be_read_is_not_taken_for_an_empty_one(tmp_path, monkeypatch, capsys):
    # a network file system's "Stale file handle", say: 6.56 removed the claim, with the day in it
    folder = _seed_day(tmp_path / "logs", "2020-06-01", text="precious")
    real_stat = os.stat

    def stale(path, *args, **kwargs):
        if path == "2020-06-01" and kwargs.get("dir_fd") is not None:  # the day, asked for in the claim
            raise OSError(errno.ESTALE, os.strerror(errno.ESTALE))
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", stale)
        assert compress_folder(str(folder), disable_colors=True) is False
    assert _held(tmp_path) == [b"precious\n"]
    assert f"Failed to compress folder {folder} due to" in capsys.readouterr().err  # (which of a machine's log folders)


@pytest.mark.parametrize("error", ["ENOENT", "ESTALE"])
def test_an_archive_is_not_replaced_where_the_look_for_it_fails(tmp_path, monkeypatch, error):
    # Windows says "not found" of a network share that is away for a moment, too
    folder = _seed_day(tmp_path, "2020-06-01", text="precious")
    (tmp_path / "2020-06-01.tar.xz").write_bytes(b"another")
    real_stat = os.stat

    def link(*args, **kwargs):
        raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))

    def away(path, *args, **kwargs):
        if str(path).endswith(".tar.xz"):
            raise OSError(getattr(errno, error), os.strerror(getattr(errno, error)))
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", link)
        patch.setattr(os, "stat", away)
        assert compress_folder(str(folder), disable_colors=True) is False
    assert (tmp_path / "2020-06-01.tar.xz").read_bytes() == b"another"
    assert (folder / "sample_2020-06-01.log").read_text() == "precious\n"


def test_cleanup_leaves_fresh_claim_alone(tmp_path):
    name = "claim_fresh"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1, deleteLogAfterYears=1)
    _seed_yesterday(logs_dir)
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


def test_cleanup_leaves_a_folder_named_after_no_real_date_alone_without_a_word(tmp_path, capsys):
    # it is no day-folder, as "notes" is none; 6.44 to 6.57 said so on stderr at each start and each midnight
    name = "bad_date"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, compressLogAfterMonths=1)
    _seed_day(logs_dir, "2020-13-45", fresh=True)  # its age can only come from its name
    _seed_day(logs_dir, "2020-06-01")
    tl.cleanup_old_logs()
    assert (logs_dir / "2020-13-45").is_dir()
    assert (logs_dir / "2020-06-01.tar.xz").exists()  # the rest is still cleaned up
    assert "2020-13-45" not in capsys.readouterr().err
    close_tee_logger(tl)


@pytest.mark.parametrize("setting", ["compressLogAfterMonths", "deleteLogAfterYears"])
def test_cleanup_skips_recently_written_folder(tmp_path, setting):
    name = "busy_" + setting
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, **{setting: 1})
    _seed_yesterday(logs_dir)
    _seed_day(logs_dir, "2020-06-01", text="still being written", fresh=True)
    tl.cleanup_old_logs()
    assert (logs_dir / "2020-06-01" / "sample_2020-06-01.log").read_text() == "still being written\n"
    assert not (logs_dir / "2020-06-01.tar.xz").exists()
    close_tee_logger(tl)


@pytest.mark.parametrize("setting", ["compressLogAfterMonths", "deleteLogAfterYears"])
def test_a_day_that_another_program_takes_away_meanwhile_is_passed_over(tmp_path, monkeypatch, capsys, setting):
    # 6.57 raised FileNotFoundError into the program, and left the other days undone
    tl = make_tee_logger(tmp_path, programName="taken", **{setting: 1})
    logs_dir = tmp_path / "taken_log"
    _seed_yesterday(logs_dir)
    first = _seed_day(logs_dir, "2020-06-01")
    _seed_day(logs_dir, "2020-06-02")
    real_access = os.access

    def access(path, *args, **kwargs):
        there = real_access(path, *args, **kwargs)
        if path == str(first):  # listed, and gone before its files' times are read
            shutil.rmtree(path)
        return there

    with monkeypatch.context() as patch:
        patch.setattr(os, "access", access)
        tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert [p.name for p in logs_dir.glob("2020-*")] == ["2020-06-02.tar.xz"] * (setting == "compressLogAfterMonths")
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("work", ["compressing", "deleting"])
def test_a_claim_that_another_program_finishes_meanwhile_is_passed_over(tmp_path, monkeypatch, capsys, work):
    tl = make_tee_logger(tmp_path, programName="finished", compressLogAfterMonths=1)
    logs_dir = tmp_path / "finished_log"
    claim = _seed_day(logs_dir / f"2020-06-01.{work}-77", "2020-06-01").parent
    _seed_day(logs_dir, "2020-06-02")
    real_getmtime = os.path.getmtime

    def getmtime(path):
        if path == str(claim):  # listed, and gone before its time is read
            shutil.rmtree(path)
        return real_getmtime(path)

    with monkeypatch.context() as patch:
        patch.setattr(os.path, "getmtime", getmtime)
        tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert [p.name for p in logs_dir.glob("2020-*")] == ["2020-06-02.tar.xz"]
    assert capsys.readouterr().err == ""


def test_a_log_folder_that_cannot_be_listed_is_reported_not_raised(tmp_path, monkeypatch, capsys):
    tl = make_tee_logger(tmp_path, programName="unlisted", compressLogAfterMonths=1)

    def refuse(path):
        raise PermissionError("simulated")

    with monkeypatch.context() as patch:
        patch.setattr(os, "listdir", refuse)
        tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert capsys.readouterr().err == f"[ERROR] Failed to scan {tmp_path / 'unlisted_log'} for old logs: simulated\n"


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
    _seed_yesterday(logs_dir)
    tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert not archive.exists() and not day.exists()
    assert f"Skipping {day} as its archive is there" in Path(tl.logFileName).read_text(encoding="utf-8")


def test_an_archive_that_cannot_be_looked_at_is_not_replaced(tmp_path, monkeypatch):
    # an error of a network file system for one look: 6.58 took it for "no archive there"
    tl = make_tee_logger(tmp_path, programName="stale", compressLogAfterMonths=1)
    logs_dir = tmp_path / "stale_log"
    _seed_day(logs_dir, "2020-06-01", text="unpacked")
    archive = logs_dir / "2020-06-01.tar.xz"
    archive.write_text("the whole day")
    real_exists, real_stat = os.path.exists, os.stat

    def look(path, *args, **kwargs):
        if path == str(archive):
            raise OSError(errno.ESTALE, "Stale file handle")
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", look)
        patch.setattr(os.path, "exists", lambda path: path != str(archive) and real_exists(path))  # (C code in newer Pythons)
        tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert archive.read_text() == "the whole day" and (logs_dir / "2020-06-01").is_dir()


@pytest.mark.parametrize("setting", ["compressLogAfterMonths", "deleteLogAfterYears"])
def test_a_negative_limit_is_never(tmp_path, setting):
    # up to 6.58 every day, today's too, was older than that
    tl = make_tee_logger(tmp_path, programName="never", **{setting: -1})
    logs_dir = tmp_path / "never_log"
    _seed_day(logs_dir, "2020-06-01")
    _seed_yesterday(logs_dir)
    (logs_dir / "2020-05-01.tar.xz").write_text("an archive")
    before = sorted(os.listdir(str(logs_dir)))
    tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert sorted(os.listdir(str(logs_dir))) == before


@pytest.mark.parametrize("years", [2, 0.02])
def test_a_start_with_the_clock_years_ahead_deletes_no_log(tmp_path, monkeypatch, capsys, years):
    # a slip in a date, or a clock that is set right only later: 6.58 deleted all that the program had logged, as too old
    logs_dir = tmp_path / "ahead_log"
    _seed_yesterday(logs_dir)
    _seed_day(logs_dir, (datetime.date.today() - datetime.timedelta(days=20)).isoformat())
    (logs_dir / "2020-06-01.tar.xz").write_text("an archive")
    before = sorted(os.listdir(str(logs_dir)))
    later = time.time() + 30 * 365 * 86400
    with monkeypatch.context() as patch:
        patch.setattr(time, "time", lambda: later)
        for _ in range(2):  # one more on the same day finds the folder that the first made
            tl = make_tee_logger(tmp_path, programName="ahead", deleteLogAfterYears=years, suppressPrintout=False)
            tl._next_rollover = 0  # (the constructor asks another clock for the day: this makes the wrong day's folder, and scans)
            tl.info("under the wrong clock")
            close_tee_logger(tl)
    today = time.strftime("%Y-%m-%d", time.localtime(later))
    assert (logs_dir / today).is_dir()
    left = sorted(name for name in os.listdir(str(logs_dir)) if name[0].isdigit() and name != today)
    assert left == sorted(set(before + [datetime.date.today().isoformat()]))
    assert "Not deleting old log dirs" in capsys.readouterr().err
    assert "[WARNING ]" in Path(tl.logFileName).read_text(encoding="utf-8")


@pytest.mark.parametrize("days, years", [(30, 0.02), (366, 1)], ids=["once a month", "once a year"])
def test_a_short_limit_deletes_the_logs_of_a_program_that_seldom_runs(tmp_path, days, years):
    logs_dir = tmp_path / "seldom_log"
    for runs in (1, 2):
        _seed_day(logs_dir, (datetime.date.today() - datetime.timedelta(days=days * runs)).isoformat())
    tl = make_tee_logger(tmp_path, programName="seldom", deleteLogAfterYears=years)
    close_tee_logger(tl)
    assert [p.name for p in logs_dir.iterdir() if p.is_dir()] == [datetime.date.today().isoformat()]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can write anywhere")
def test_only_a_folder_that_is_due_is_asked_for_and_one_that_is_gone_is_passed_over(tmp_path, monkeypatch):
    # up to 6.58 each start asked the file system for every day there was, and called a day "not writable" that another
    # program's cleanup had just claimed
    tl = make_tee_logger(tmp_path, programName="due", compressLogAfterMonths=1)
    logs_dir = tmp_path / "due_log"
    young, taken, closed = _seed_yesterday(logs_dir), _seed_day(logs_dir, "2020-06-01"), _seed_day(logs_dir, "2020-06-02")
    young.chmod(0o500)
    closed.chmod(0o500)
    asked, real_listdir, real_access = [], os.listdir, os.access

    def listdir(path="."):
        names = real_listdir(path)
        if path == str(logs_dir) and taken.exists():
            shutil.rmtree(str(taken))
        return names

    with monkeypatch.context() as patch:
        patch.setattr(os, "listdir", listdir)
        patch.setattr(os, "access", lambda path, mode: asked.append(path) or real_access(path, mode))
        tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert asked == [str(taken), str(closed)]
    lines = [line for line in Path(tl.logFileName).read_text(encoding="utf-8").splitlines() if "Skipping" in line]
    assert len(lines) == 1 and f"Skipping {closed} as it is not writable" in lines[0], lines


@pytest.mark.parametrize("suppressed", [False, True])
def test_the_cleanups_lines_go_to_stderr(tmp_path, capsys, suppressed):
    # they came between the lines of a tool whose stdout another program reads
    logs_dir = tmp_path / "tidy_log"
    due = (datetime.date.today() - datetime.timedelta(days=400)).isoformat()
    _seed_day(logs_dir, due)
    _seed_day(logs_dir, "2010-06-01")
    _seed_yesterday(logs_dir)
    tl = make_tee_logger(tmp_path, programName="tidy", compressLogAfterMonths=1, deleteLogAfterYears=12, suppressPrintout=suppressed)
    tl.teeprint("the tool's own line")
    close_tee_logger(tl)
    out, err = capsys.readouterr()
    assert out == ("" if suppressed else "[INFO] the tool's own line\n")
    lines = ["Deleting log dir 2010-06-01 as it is older than 12 years", f"Compressing log dir {due} as it is older than 1 months"]
    assert err.splitlines()[1:] == ([] if suppressed else ["[INFO] " + line for line in lines])
    text = Path(tl.logFileName).read_text(encoding="utf-8")
    assert all(line + "\n" in text for line in lines), text


# --- the archive is on disk before the logs go (6.45) ---

@pytest.fixture
def record_compression():
    """Start recording fsync, how the archive gets its name, the rename for deletion and rmtree, still running each for real.

    ``start(parent, fsync_errors)`` returns the event list; ``parent`` is the folder holding the archive,
    so a directory fsync is "fsync-dir" for it and "fsync-other-dir" for any other directory.
    ``fsync_errors`` maps "file" or "dir" to an errno that kind of fsync raises instead. ``start.synced``
    holds the size of each file as it was synced; ``start.stop()`` undoes only these patches.
    """
    mp = pytest.MonkeyPatch()

    def start(parent, fsync_errors=None):
        events = []
        real_fsync, real_link, real_replace, real_rmtree = os.fsync, os.link, os.replace, shutil.rmtree

        def fsync(fd):
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode):
                kind = "file"
                events.append("fsync-file")
                start.synced.append(info.st_size)
            else:
                kind = "dir"
                events.append("fsync-dir" if os.path.samestat(info, os.stat(str(parent))) else "fsync-other-dir")
            if fsync_errors and kind in fsync_errors:
                raise OSError(fsync_errors[kind], os.strerror(fsync_errors[kind]))
            return real_fsync(fd)

        def link(src, dst, **kwargs):
            real_link(src, dst, **kwargs)
            events.append("named")

        def replace(src, dst, **kwargs):
            if str(dst).endswith(".tar.xz"):
                events.append("named")
            elif ".deleting-" in str(dst):
                events.append("rename-to-deleting")
            return real_replace(src, dst, **kwargs)

        def rmtree(path, *args, **kwargs):
            events.append("rmtree")
            return real_rmtree(path, *args, **kwargs)

        mp.setattr(Tee_Logger.os, "fsync", fsync)
        mp.setattr(Tee_Logger.os, "link", link)
        mp.setattr(Tee_Logger.os, "replace", replace)
        mp.setattr(Tee_Logger.shutil, "rmtree", rmtree)
        return events

    start.stop = mp.undo
    start.synced = []
    yield start
    mp.undo()


# Windows cannot open a directory to sync it, so there the directory fsync is skipped.
_DIR_SYNC = ["fsync-dir"] if os.name != "nt" else []
_ORDER = ["fsync-file", "named"] + _DIR_SYNC + ["rename-to-deleting", "rmtree"]


def test_compress_folder_syncs_archive_before_it_has_its_name_and_directory_before_removal(tmp_path, record_compression, archiver, hard_links):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs)
    assert compress_folder(str(folder), disable_colors=True) is True
    # the directory synced is the one holding the archive, not the claim inside it
    assert events[:len(_ORDER)] == _ORDER
    assert events.count("fsync-file") == 1 and "fsync-other-dir" not in events
    assert record_compression.synced == [(logs / "2019-01-01.tar.xz").stat().st_size]  # whole by then
    members = _archive_members(logs / "2019-01-01.tar.xz")
    assert members["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


def test_compress_folder_archive_fsync_error_puts_the_folder_back(tmp_path, record_compression, capsys):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs, {"file": errno.EIO})
    assert compress_folder(str(folder), disable_colors=True) is False
    assert "named" not in events and "rename-to-deleting" not in events
    assert (folder / "sample_2019-01-01.log").read_text() == "precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01"]  # no archive, no claim, no temp file
    assert "Failed to compress folder" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="Windows does not sync a directory")
def test_compress_folder_directory_fsync_error_keeps_the_logs_and_a_later_run_finishes(tmp_path, record_compression, capsys):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs, {"dir": errno.EIO})
    assert compress_folder(str(folder), disable_colors=True) is False
    assert "rename-to-deleting" not in events and "rmtree" not in events
    claim = logs / f"2019-01-01.compressing-{os.getpid()}"
    assert (claim / "2019-01-01" / "sample_2019-01-01.log").read_text() == "precious\n"
    assert "Failed to compress folder" in capsys.readouterr().err
    record_compression.stop()  # from here on for real
    # a later cleanup takes over the claim (what a stale one gets) and finishes
    assert compress_folder(str(claim), disable_colors=True) is True
    members = _archive_members(logs / "2019-01-01.tar.xz")
    assert members["2019-01-01/sample_2019-01-01.log"] == b"precious\n"
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOSYS, getattr(errno, "ENOTSUP", errno.EINVAL)])
def test_compress_folder_carries_on_where_fsync_is_unsupported(tmp_path, record_compression, code):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    events = record_compression(logs, {"file": code, "dir": code})
    assert compress_folder(str(folder), disable_colors=True) is True
    assert events[:len(_ORDER)] == _ORDER
    assert sorted(p.name for p in logs.iterdir()) == ["2019-01-01.tar.xz"]


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot open a folder")
@pytest.mark.parametrize("code", [errno.EACCES, errno.EMFILE])
def test_compress_folder_leaves_the_day_where_it_is_when_the_log_folder_cannot_be_opened(tmp_path, monkeypatch, capsys, code):
    logs = tmp_path / "logs"
    folder = _seed_day(logs, "2019-01-01", text="precious")
    real_open = os.open

    def open_(path, *args, **kwargs):
        if path == str(logs):
            raise OSError(code, os.strerror(code))
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_)
        assert compress_folder(str(folder), disable_colors=True) is False
    assert [p.name for p in logs.iterdir()] == ["2019-01-01"] and [p.name for p in folder.iterdir()] == ["sample_2019-01-01.log"]
    assert "Failed to compress folder" in capsys.readouterr().err


# --- no link in the log folder is followed, whoever puts it there and whenever (6.57) ---

def _elsewhere(tmp_path):
    """A folder that is no business of this log folder's."""
    folder = tmp_path / "elsewhere"
    _backdate(_seed_day(folder, "2020-06-01", text="secret").parent, "2020-06-01")
    return folder


def _tree(folder):
    return {str(p): None if p.is_dir() else p.read_bytes() for p in folder.rglob("*")}


def _held(folder):
    """What every file under ``folder``, and in an archive there, holds; no link is followed."""
    held = []
    for path in folder.rglob("*"):
        if path.is_file() and not path.is_symlink():
            held += _archive_members(path).values() if path.suffix == ".xz" else [path.read_bytes()]
    return held


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
@pytest.mark.parametrize("pid", ["99999", "own"])
def test_a_link_with_the_name_of_a_claim_is_removed_and_the_day_keeps_its_own_logs(tmp_path, pid):
    # (no run's claim is a link)
    elsewhere = _elsewhere(tmp_path)
    before = _tree(elsewhere)
    tl = make_tee_logger(tmp_path, programName="link_claim", compressLogAfterMonths=1)
    logs_dir = tmp_path / "link_claim_log"
    _seed_day(logs_dir, "2020-06-01", text="the day's own")
    link = logs_dir / ("2020-06-01.compressing-" + (str(os.getpid()) if pid == "own" else pid))
    link.symlink_to(elsewhere)
    tl.cleanup_old_logs()
    assert b"the day's own\n" in _held(logs_dir) and b"secret\n" not in _held(logs_dir)
    assert not os.path.lexists(str(link)) and _tree(elsewhere) == before
    tl.cleanup_old_logs()  # (a link with the name of this process's own claim held the day up)
    close_tee_logger(tl)
    assert [p.name for p in logs_dir.glob("2020-*")] == ["2020-06-01.tar.xz"]
    assert b"the day's own\n" in _held(logs_dir)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
@pytest.mark.parametrize("name", [
    "2020-06-01", "2020-06-01.deleting-9", "2020-06-01.compressing-9",
    "2020-06-01.compressing-9/2020-06-01", "2020-06-01.compressing-9/2020-06-01/sub", "2020-06-01/sub",
])
def test_a_cleanup_reads_and_moves_nothing_behind_a_link(tmp_path, monkeypatch, name):
    # every name in the log folder that a cleanup works at, as a link: with the disk full, which puts back what it took, then with room
    elsewhere = _elsewhere(tmp_path)
    before = _tree(elsewhere)
    tl = make_tee_logger(tmp_path, programName="link_any", compressLogAfterMonths=1)
    logs_dir = tmp_path / "link_any_log"
    link = logs_dir / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(elsewhere)
    for folder in link.parents:
        if logs_dir in folder.parents:
            _backdate(folder, "2020-06-01")
    with monkeypatch.context() as full:
        full.setattr(Tee_Logger, "_write_archive", mock.Mock(side_effect=OSError("simulated")))
        tl.cleanup_old_logs()
    tl.cleanup_old_logs()
    close_tee_logger(tl)
    assert _tree(elsewhere) == before and b"secret\n" not in _held(logs_dir)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_day_that_is_a_link_is_archived_as_one_with_no_look_at_the_files_behind_it(tmp_path):
    elsewhere = _elsewhere(tmp_path)
    (elsewhere / "new.log").write_text("written now\n")  # which keeps a folder from being archived
    _backdate(elsewhere, "2020-06-01")
    tl = make_tee_logger(tmp_path, programName="link_day", compressLogAfterMonths=1)
    (tmp_path / "link_day_log" / "2020-06-01").symlink_to(elsewhere)
    tl.cleanup_old_logs()
    close_tee_logger(tl)
    with tarfile.open(str(tmp_path / "link_day_log" / "2020-06-01.tar.xz")) as tar:
        assert [(m.name, m.linkname) for m in tar] == [("2020-06-01", str(elsewhere))]


def _swap(path, elsewhere, aside):
    os.rename(str(path), str(aside))
    os.symlink(str(elsewhere), str(path))


@pytest.mark.skipif(not Tee_Logger._HOLDS_FOLDERS, reason="names are looked up by path here")
@pytest.mark.parametrize("name", ["claim", "2020-06-01", "sub", "sample_2020-06-01.log"])
def test_a_link_in_the_place_of_what_a_cleanup_opens_next_is_not_followed(tmp_path, monkeypatch, name):
    elsewhere = _elsewhere(tmp_path)
    before = _tree(elsewhere)
    logs = tmp_path / "logs"
    (_seed_day(logs, "2020-06-01", text="the day's own") / "sub").mkdir()
    claim = logs / f"2020-06-01.compressing-{os.getpid()}"
    name = claim.name if name == "claim" else name
    path = {claim.name: claim, "2020-06-01": claim / name}.get(name, claim / "2020-06-01" / name)
    real_open, swapped = os.open, []

    def open_(what, *args, **kwargs):
        if what == name and not swapped:
            swapped.append(True)
            _swap(path, elsewhere / "2020-06-01" / name if name.endswith(".log") else elsewhere, tmp_path / "aside")
        return real_open(what, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_)
        assert compress_folder(str(logs / "2020-06-01"), disable_colors=True) is False
    assert swapped and _tree(elsewhere) == before
    assert b"the day's own\n" in _held(tmp_path) and b"secret\n" not in _held(logs)


@pytest.mark.skipif(not Tee_Logger._HOLDS_FOLDERS, reason="names are looked up by path here")
@pytest.mark.parametrize("error", [None, OSError("simulated")], ids=["archived", "put back"])
def test_a_link_in_the_claims_place_once_the_archive_is_written_is_not_followed(tmp_path, monkeypatch, error):
    elsewhere = _elsewhere(tmp_path)
    before = _tree(elsewhere)
    logs = tmp_path / "logs"
    _seed_day(logs, "2020-06-01", text="the day's own")
    write_archive = Tee_Logger._write_archive

    def swapped_meanwhile(claim, *args):
        write_archive(claim, *args)
        _swap(claim.name, elsewhere, tmp_path / "aside")
        if error:
            raise error

    monkeypatch.setattr(Tee_Logger, "_write_archive", swapped_meanwhile)
    assert compress_folder(str(logs / "2020-06-01"), disable_colors=True) is (error is None)
    assert _tree(elsewhere) == before
    if error:
        assert (logs / "2020-06-01" / "sample_2020-06-01.log").read_text() == "the day's own\n"
    else:
        assert _archive_members(logs / "2020-06-01.tar.xz")["2020-06-01/sample_2020-06-01.log"] == b"the day's own\n"
    assert b"secret\n" not in _held(logs)


def test_cleanup_leaves_a_folder_named_with_other_digits(tmp_path):
    # a day-folder's date is ASCII digits only: 6.47 skipped "２０２０-０６-０１" with an error, and
    # read with int() it would be dated 2020-06-01 and deleted
    name = "other_digits"
    logs_dir = tmp_path / f"{name}_log"
    tl = make_tee_logger(tmp_path, programName=name, deleteLogAfterYears=1)
    _seed_yesterday(logs_dir)
    old = _seed_day(logs_dir, "2020-06-01")
    others = [logs_dir / "２０２０-０６-０１", logs_dir / "٢٠٢٠-٠٦-٠١"]
    for other in others:
        shutil.copytree(str(old), str(other))  # copy2 keeps the backdated times
    tl.cleanup_old_logs()
    assert not old.exists()
    assert all(other.is_dir() for other in others)
    close_tee_logger(tl)


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="needs SIGUSR1")
def test_a_signal_handlers_midnight_cleans_up_when_it_interrupted_a_stderr_write(tmp_path, monkeypatch):
    # the first record after midnight begins that day's cleanup, and a signal handler's record does
    # it inside whatever its thread was doing. 6.48 scanned the folder right there: inside a write to the
    # stream that the scan's "Compressing log dir" line goes to (stdout then, stderr from 6.59), that line
    # meets "reentrant call". The signal is sent from inside stderr's raw write.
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

    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BufferedWriter(SignalingRaw(), 16), encoding="utf-8",
                                                        write_through=True))
    tl = make_tee_logger(tmp_path, program_name=name, suppressPrintout=False, compressLogAfterMonths=1)
    assert (logs_dir / day).is_dir()
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    old = signal.signal(signal.SIGUSR1, lambda signum, frame: tl.info("after-midnight"))
    armed.append(True)
    try:
        print("a line of the program's own, longer than the buffer", file=sys.stderr)
    finally:
        sent = not armed
        del armed[:]  # a print held back in a buffer sends no signal once the handler is gone
        signal.signal(signal.SIGUSR1, old)
    wait_for_cleanup()
    sys.stderr.flush()
    monkeypatch.undo()
    close_tee_logger(tl)
    said = b"".join(printed).decode("utf-8")
    assert sent, "the signal was not sent"
    assert "Failed" not in said and "Logging error" not in said, said
    assert (logs_dir / f"{day}.tar.xz").exists() and not (logs_dir / day).exists()
    assert f"Compressing log dir {day}" in said, said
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
