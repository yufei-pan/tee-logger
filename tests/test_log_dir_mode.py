"""log_dir_mode: the mode of the folders Tee_Logger makes; and who can read the archives made of them."""
import errno
import os
import shutil
import stat
import struct
import tarfile
import time
from pathlib import Path

import pytest

import Tee_Logger
from Tee_Logger import compress_folder
from log_utils import close_tee_logger, find_log_files, give_away, make_tee_logger, read_log_text

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")


@pytest.fixture(params=[0o027, 0], ids=["umask027", "umask0"])
def umask(request):
    before = os.umask(request.param)
    yield request.param
    os.umask(before)


@pytest.fixture
def born(monkeypatch):
    """The mode each folder had as its mkdir returned, by path."""
    modes = {}
    real_mkdir = os.mkdir

    def mkdir(path, *args, **kwargs):
        real_mkdir(path, *args, **kwargs)
        modes[str(path)] = stat.S_IMODE(os.stat(path, dir_fd=kwargs.get("dir_fd")).st_mode) & 0o777

    monkeypatch.setattr(os, "mkdir", mkdir)
    return modes


def _mode(path):
    return stat.S_IMODE(os.stat(str(path)).st_mode) & 0o777


def _folders(tl, root):
    """The day's folder and those above it, up to ``root``."""
    day = Path(tl.logFileDir)
    return [day] + [parent for parent in day.parents if root in parent.parents]


def _log_later(tl, monkeypatch, msg, days=2):
    later = time.time() + days * 86400
    with monkeypatch.context() as patch:
        patch.setattr(time, "time", lambda: later)
        tl.info(msg)
        close_tee_logger(tl)


@pytest.mark.parametrize("given", [None, 0o700, 0o770, 0o2770], ids=["None", "0o700", "0o770", "0o2770"])
def test_every_folder_made_at_the_start_has_the_mode_less_the_umask(tmp_path, umask, born, given):
    root = tmp_path / "missing" / "logs"
    tl = make_tee_logger(tmp_path, programName="mode_start", systemLogFileDir=str(root), log_dir_mode=given)
    close_tee_logger(tl)
    folders = _folders(tl, tmp_path)
    assert [f.name for f in folders[1:]] == ["mode_start_log", "logs", "missing"]
    expected = (0o777 if given is None else given & 0o777) & ~umask
    assert {str(f): _mode(f) for f in folders} == {str(f): expected for f in folders}
    assert born == {str(f): expected for f in folders}  # at no moment wider


def test_a_folder_that_is_there_keeps_its_mode_todays_too(tmp_path, umask):
    earlier = make_tee_logger(tmp_path, programName="mode_there")
    close_tee_logger(earlier)
    close_tee_logger(make_tee_logger(tmp_path, programName="mode_there", log_dir_mode=0o700))
    assert [_mode(f) for f in _folders(earlier, tmp_path)] == [0o777 & ~umask] * 2


@pytest.mark.parametrize("removed", [False, True], ids=["there", "removed"])
def test_the_folders_made_at_midnight_have_the_mode(tmp_path, monkeypatch, umask, born, removed):
    root = tmp_path / "logs"
    tl = make_tee_logger(tmp_path, programName="mode_midnight", systemLogFileDir=str(root), log_dir_mode=0o700)
    first_day = tl.logFileDir
    if removed:
        shutil.rmtree(str(root))
        tl.info("goes to the file that was removed")
        assert not root.exists()  # nothing makes a folder before midnight
    born.clear()
    _log_later(tl, monkeypatch, "after-midnight")
    assert tl.logFileDir != first_day and "after-midnight" in read_log_text(Path(tl.logFileName))
    assert born == {str(f): 0o700 for f in (_folders(tl, tmp_path) if removed else [Path(tl.logFileDir)])}


def test_a_root_that_is_not_there_ends_the_walk_to_it(monkeypatch):
    # a Windows drive that is not there: a root is its own parent
    looks = []

    def refuse(path, *args, **kwargs):
        raise FileNotFoundError(path)

    with monkeypatch.context() as patch:
        patch.setattr(os.path, "lexists", lambda path: bool(looks.append(path)))
        patch.setattr(os, "makedirs", refuse)
        with pytest.raises(FileNotFoundError) as raised:
            Tee_Logger._make_log_dirs("/a/b", 0o777)
    assert raised.value.args == ("/",) and looks == ["/a", "/"]


def test_a_log_folder_that_is_a_link_to_nowhere_is_reported_as_without_the_mode(tmp_path):
    (tmp_path / "app_log").symlink_to("nowhere")
    day = str(tmp_path / "app_log" / "2019-01-01")
    with pytest.raises(FileNotFoundError) as raised:
        Tee_Logger._make_log_dirs(day, 0o777)
    assert raised.value.filename == day


def test_the_private_fallback_is_closed_whatever_the_mode(tmp_path, monkeypatch, umask):
    (tmp_path / "a_file").write_text("")
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(tmp_path))
    tl = make_tee_logger(tmp_path, programName="mode_fallback", systemLogFileDir=str(tmp_path / "a_file" / "logs"),
                         log_dir_mode=0o750)
    close_tee_logger(tl)
    day, logs, private = _folders(tl, tmp_path)
    assert private.name.startswith("teeLogger-") and _mode(private) == 0o700
    assert _mode(day) == _mode(logs) == 0o750


@pytest.mark.parametrize("umask", [0], indirect=True)
@pytest.mark.parametrize("found", ["nothing", "no temp folder", "an open folder", "a link"])
def test_the_private_fallback_is_closed_at_each_midnight_too(tmp_path, monkeypatch, capsys, umask, found):
    (tmp_path / "a_file").write_text("")
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(temp))
    tl = make_tee_logger(tmp_path, programName="mode_midnight", systemLogFileDir=str(tmp_path / "a_file" / "logs"))
    private, first = Path(tl.systemLogFileDir), tl.logFileName
    private.rename(tmp_path / "taken away")  # by the user, or by whatever tidies the temp folder
    if found == "no temp folder":  # (a job's own, which goes with the job)
        temp.rmdir()
    elif found == "an open folder":
        private.mkdir()
        assert _mode(private) == 0o777
    elif found == "a link":
        (tmp_path / "elsewhere").mkdir()
        private.symlink_to(tmp_path / "elsewhere")
    capsys.readouterr()
    _log_later(tl, monkeypatch, "after midnight")
    err = capsys.readouterr().err
    if found == "a link":  # refused, as at the start: the log in use is written on
        assert not list((tmp_path / "elsewhere").iterdir()) and tl.logFileName == first
        assert "Failed to roll over" in err and "it is not a directory" in err
        assert "after midnight\n" in read_log_text(Path(str(first).replace(str(private), str(tmp_path / "taken away"))))
    else:
        assert _mode(private) == 0o700 and Path(tl.logFileDir).parent.parent == private and err == ""
        assert "after midnight\n" in read_log_text(Path(tl.logFileName))


@pytest.mark.parametrize("umask", [0], indirect=True)
@pytest.mark.parametrize("given, in_use", [
    ("700", 0o700), ("0o700", 0o700), (0o750, 0o750), ("0750", 0o750), ("2750", 0o750), (0o1777, 0o777),
], ids=repr)
def test_a_mode_is_a_number_or_an_octal_string(tmp_path, capsys, umask, given, in_use):
    tl = make_tee_logger(tmp_path, programName="mode_form", log_dir_mode=given)
    close_tee_logger(tl)
    assert _mode(tl.logFileDir) == in_use
    assert capsys.readouterr().err == ""


# 700 is 0o1274, whose owner cannot enter the folder and whose group can; with 0o600 nobody can enter it
@pytest.mark.parametrize("umask", [0], indirect=True)
@pytest.mark.parametrize("given", [700, 750, 0o600, 0o10700, -1, True, "", "789", "rwx------", [0o700]], ids=repr)
def test_a_value_that_is_no_mode_is_reported_once_and_closes_the_folders(tmp_path, monkeypatch, capsys, umask, given):
    tl = make_tee_logger(tmp_path, programName="mode_wrong", log_dir_mode=given)
    _log_later(tl, monkeypatch, "logged in place")
    assert [_mode(f) for f in _folders(tl, tmp_path)] == [0o700, 0o700]
    assert "logged in place" in read_log_text(find_log_files(tmp_path)[-1])
    assert capsys.readouterr().err == (
        "[WARNING] log_dir_mode {!r} is not between 0o700 and 0o777, using 0o700 instead\n".format(given))


def _seed(folder):
    folder.mkdir(parents=True)
    (folder / "a.log").write_text("x\n")
    return folder


@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("given, claim, archive", [
    ({}, 0o755, 0o644), ({"mode": 0o700}, 0o700, 0o600), ({"mode": 0o750}, 0o750, 0o640),
], ids=["as the umask", "0o700", "0o750"])
def test_an_archive_and_its_claim_are_no_wider_open_than_the_mode(tmp_path, umask, born, given, claim, archive):
    folder = _seed(tmp_path / "2019-01-01")
    born.clear()
    assert compress_folder(str(folder), disable_colors=True, **given) is True
    assert list(born.values()) == [claim]
    assert _mode(tmp_path / "2019-01-01.tar.xz") == archive


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_the_archive_of_a_killed_runs_claim_is_closed_too(tmp_path, umask):
    claim = tmp_path / "2019-01-01.compressing-99999"
    _seed(claim / "2019-01-01")
    (claim / (claim.name + ".tmp")).write_text("half an archive, at 0644")
    assert compress_folder(str(claim), disable_colors=True, mode=0o700) is True
    assert [p.name for p in tmp_path.iterdir()] == ["2019-01-01.tar.xz"] and _mode(tmp_path / "2019-01-01.tar.xz") == 0o600


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_an_archive_that_cannot_be_made_puts_the_folder_back(tmp_path, monkeypatch, capsys, umask):
    folder = _seed(tmp_path / "2019-01-01")

    def refuse(*args):
        raise MemoryError  # which says nothing itself

    monkeypatch.setattr(Tee_Logger, "_write_archive", refuse)
    assert compress_folder(str(folder), disable_colors=True, mode=0o700) is False
    assert [p.name for p in tmp_path.iterdir()] == ["2019-01-01"] and (folder / "a.log").exists()
    assert "MemoryError" in capsys.readouterr().err


@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("make", [os.symlink, os.link])
def test_the_archive_goes_to_a_file_of_its_own(tmp_path, umask, make):
    # what has its name is not written to: the day is put back, and the next run archives it
    claim, other = tmp_path / "2019-01-01.compressing-99999", tmp_path / "other"
    _seed(claim / "2019-01-01")
    other.write_text("x")
    make(str(other), str(claim / f"2019-01-01.compressing-{os.getpid()}.tmp"))
    assert compress_folder(str(claim), disable_colors=True) is False
    assert other.read_text() == "x" and _mode(other) == 0o644
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2019-01-01", "other"]
    assert compress_folder(str(tmp_path / "2019-01-01"), disable_colors=True) is True
    with tarfile.open(str(tmp_path / "2019-01-01.tar.xz")) as tar:
        assert tar.extractfile("2019-01-01/a.log").read() == b"x\n"


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_the_days_archived_in_an_open_log_folder_are_closed(tmp_path, monkeypatch, umask):
    earlier = make_tee_logger(tmp_path, programName="mode_year")  # without the mode: its folders are open
    close_tee_logger(earlier)
    old_day, logs = _folders(earlier, tmp_path)
    tl = make_tee_logger(tmp_path, programName="mode_year", log_dir_mode=0o700, compressLogAfterMonths=2)
    _log_later(tl, monkeypatch, "a hundred days on", days=100)
    assert _mode(logs) == 0o755 and not old_day.exists()
    assert _mode(logs / (old_day.name + ".tar.xz")) == 0o600


# --- nobody can read an archive who could not read all that was in the day's folder (6.58) ---

@pytest.mark.parametrize("umask", [0o002, 0o022, 0o027], indirect=True)
@pytest.mark.parametrize("what, mode, readers", [
    ("a.log", 0o644, 0o044), ("a.log", 0o600, 0), ("a.log", 0o640, 0o040), ("a.log", 0o604, 0o004), ("a.log", 0o400, 0),
    ("", 0o700, 0), ("sub", 0o750, 0o040), ("sub", 0o744, 0), ("sub", 0o711, 0),  # (a folder's reader needs both its bits)
], ids=lambda value: value if isinstance(value, str) else oct(value))
def test_an_archive_is_open_to_those_alone_who_could_read_all_that_is_in_it(tmp_path, umask, what, mode, readers):
    folder = _seed(tmp_path / "2019-01-01")
    _seed(folder / "sub")
    (folder / "b.log").write_text("open to all\n")
    (folder / "link").symlink_to("b.log")
    for path, open_ in ((folder, 0o755), (folder / "sub", 0o755), (folder / "sub" / "a.log", 0o644), (folder / "b.log", 0o644), (folder / "a.log", 0o644)):
        path.chmod(open_)
    (folder / what).chmod(mode)
    assert compress_folder(str(folder), disable_colors=True) is True
    # who cannot read it cannot write it either; who can writes as the umask lets
    assert _mode(tmp_path / "2019-01-01.tar.xz") == 0o600 | (readers | readers >> 1) & ~umask


@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("lzma", [True, False])
def test_an_archive_is_closed_until_its_readers_are_known(tmp_path, monkeypatch, umask, lzma):
    if not lzma:
        if not shutil.which("xz"):
            pytest.skip("needs xz")
        monkeypatch.setattr(Tee_Logger, "_compression_available", lambda name: False)
    folder = _seed(tmp_path / "2019-01-01")
    (folder / "a.log").chmod(0o640)
    modes = []
    real_addfile = tarfile.TarFile.addfile

    def addfile(self, *args):
        modes.extend(_mode(path) for end in ("tmp", "tar") for path in tmp_path.glob("*/*." + end))
        return real_addfile(self, *args)

    monkeypatch.setattr(tarfile.TarFile, "addfile", addfile)
    assert compress_folder(str(folder), disable_colors=True) is True
    assert modes == [0o600] * (2 if lzma else 4) and _mode(tmp_path / "2019-01-01.tar.xz") == 0o640


@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("claim_mode", [0o700, 0o755, 0o777], ids=oct)
def test_the_archive_of_another_runs_claim_has_this_runs_umask(tmp_path, umask, claim_mode):
    claim = tmp_path / "2019-01-01.compressing-99999"
    _seed(claim / "2019-01-01")
    claim.chmod(claim_mode)
    assert compress_folder(str(claim), disable_colors=True) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == 0o644


def _refuse(*args):
    raise OSError(errno.ENOTSUP, "simulated")


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_an_archive_is_made_where_the_file_system_takes_no_mode(tmp_path, monkeypatch, umask):
    folder = _seed(tmp_path / "2019-01-01")
    (folder / "a.log").chmod(0o640)
    monkeypatch.setattr(os, "fchmod", _refuse)
    assert compress_folder(str(folder), disable_colors=True) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == 0o600


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_an_archive_that_is_the_logs_owners_already_is_not_given_to_them(tmp_path, monkeypatch, umask):
    # (a systemd unit with SystemCallFilter=~@privileged ends a program at an fchown, needed or not)
    folder = _seed(tmp_path / "2019-01-01")
    (folder / "a.log").chmod(0o640)
    monkeypatch.setattr(os, "fchown", lambda *args: pytest.fail("fchown was called"))
    assert compress_folder(str(folder), disable_colors=True) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == 0o640


_AS_ROOT = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="only root can give a file away")


@_AS_ROOT
@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_an_archive_that_cannot_go_to_the_logs_group_is_open_to_no_other(tmp_path, monkeypatch, umask):
    folder = _seed(tmp_path / "2019-01-01")
    (folder / "a.log").chmod(0o640)
    give_away(folder / "a.log", 0, 2001)
    monkeypatch.setattr(os, "fchown", _refuse)
    assert compress_folder(str(folder), disable_colors=True) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == 0o600


@_AS_ROOT
@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_an_archive_is_open_to_the_logs_group_where_root_may_change_the_mode_of_its_own_files_alone(tmp_path, monkeypatch, umask):
    # (a root without CAP_FOWNER, as in some containers)
    folder = _seed(tmp_path / "2019-01-01")
    (folder / "a.log").chmod(0o640)
    for path in (folder / "a.log", folder):
        give_away(path, 1001, 2001)
    real_fchmod = os.fchmod

    def fchmod(fd, mode):
        if os.fstat(fd).st_uid != 0:
            raise PermissionError("simulated")
        real_fchmod(fd, mode)

    monkeypatch.setattr(os, "fchmod", fchmod)
    assert compress_folder(str(folder), disable_colors=True) is True
    made = (tmp_path / "2019-01-01.tar.xz").stat()
    assert (made.st_uid, made.st_gid, stat.S_IMODE(made.st_mode)) == (1001, 2001, 0o640)


@_AS_ROOT
@pytest.mark.parametrize("umask, day_of, logs, archive", [
    (0o022, 1001, [(1001, 2001, 0o644)], (0, 0, 0o644)),  # as ever
    (0o022, 1001, [(1001, 2001, 0o600)], (1001, 2001, 0o600)),
    (0o022, 1001, [(1001, 2001, 0o640), (0, 0, 0o644)], (1001, 2001, 0o640)),
    (0o022, 0, [(1001, 2001, 0o600)], (1001, 2001, 0o600)),
    (0o022, 0, [(1001, 2001, 0o600), (0, 0, 0o644)], (0, 2001, 0o600)),  # the owner of an archive can change all that is in it
    (0o022, 1001, [(1001, 2001, 0o640), (1002, 2001, 0o640)], (0, 2001, 0o640)),
    (0o022, 1001, [(1001, 2001, 0o640), (1001, 2002, 0o640)], (1001, 0, 0o600)),
    (0o022, 1001, [(1001, 2001, 0o600), (0, 0, 0o600)], (0, 0, 0o600)),
    (0o022, 65534, [(65534, 65534, 0o640)], (0, 0, 0o600)),  # a container shows every user and group that it does not know as this one
    (0o002, 1001, [(1001, 2001, 0o640)], (1001, 2001, 0o640)),  # the group could not write them either
    (0o027, 1001, [(1001, 2001, 0o644)], (1001, 0, 0o640)),  # it is root's umask that closes these two
    (0o077, 1001, [(1001, 2001, 0o644)], (1001, 0, 0o600)),
    (0o077, 0, [(1001, 2001, 0o644)], (1001, 0, 0o600)),
    (0o077, 0, [(1001, 2001, 0o644), (0, 0, 0o644)], (0, 0, 0o600)),
], ids=["open", "one user's", "one user's and an open one", "in root's folder", "in root's folder and an open one", "a group's", "two groups'", "two users'",
        "nobody's", "umask 002", "umask 027", "umask 077", "umask 077 in root's folder", "umask 077 in root's folder and one of root's"], indirect=["umask"])
def test_an_archive_that_root_makes_stays_readable_for_the_owner_of_the_logs(tmp_path, umask, day_of, logs, archive):
    give_away(tmp_path, 0, 0)  # where $TMPDIR is setgid, the archive has the group of this folder
    folder = tmp_path / "2019-01-01"
    folder.mkdir()
    folder.chmod(0o755)
    for i, (owner, group, mode) in enumerate(logs):
        log = folder / "{}.log".format(i)
        log.write_text("x\n")
        log.chmod(mode)
        give_away(log, owner, group)
    give_away(folder, day_of, 0)
    assert compress_folder(str(folder), disable_colors=True) is True
    made = (tmp_path / "2019-01-01.tar.xz").stat()
    assert (made.st_uid, made.st_gid, stat.S_IMODE(made.st_mode)) == archive


_OWNER, _USER, _GROUP, _ANOTHER_GROUP, _MASK, _OTHERS, _NOBODY = 1, 2, 4, 8, 16, 32, 0xFFFFFFFF


def _set_acl(path, kind, *entries):
    """Give ``path`` an ACL of ``(what it is for, rights, whose id)`` entries, as Linux stores it; ``kind`` is access, or default (for what is made in it)."""
    data = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
    try:
        os.setxattr(str(path), "system.posix_acl_" + kind, data)
    except OSError as e:
        pytest.skip("no ACLs on this file system: {}".format(e))


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="Linux's ACLs")
@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("what", ["a.log", ""], ids=["a log", "the folder"])
@pytest.mark.parametrize("group, one_user, one_group, others, archive", [
    (0, 4, 4, 0, 0o600),  # the mode says 0640, as if its group could
    (0, 4, 4, 4, 0o600),  # here and in the next two the mode says 0644, as if everybody could
    (4, 0, 4, 4, 0o600),
    (4, 4, 0, 4, 0o600),
    (4, 4, 4, 4, 0o644),
], ids=["one user and one group more", "its group less", "one user less", "one group less", "everybody"])
def test_an_archive_is_as_closed_as_the_acl_of_what_is_in_it(tmp_path, umask, what, group, one_user, one_group, others, archive):
    folder = _seed(tmp_path / "2019-01-01")
    entries = [(_OWNER, 6, _NOBODY), (_USER, one_user, 1001), (_GROUP, group, _NOBODY), (_ANOTHER_GROUP, one_group, 2001),
               (_MASK, 4, _NOBODY), (_OTHERS, others, _NOBODY)]
    if not what:  # who can read a folder can enter it too
        entries = [(kind, rights | rights >> 2, who) for kind, rights, who in entries]
    _set_acl(folder / what, "access", *entries)
    assert compress_folder(str(folder), disable_colors=True) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == archive


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="Linux's ACLs")
@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("one_user, one_log, archive", [
    (5, "has it too", 0o660),  # as ever: the logs and the archive have the folder's ACL alike
    (5, "has none", 0o600),
    (5, "names another user", 0o600),
    (5, "is older, and so is the day", 0o600),  # the archive alone has it
    (4, "has it too", 0o600),  # who can read each log, but enter no folder
], ids=["alike", "a log lacks it", "a log names another user", "the day lacks it", "no way into the folder"])
def test_an_archive_in_a_folder_with_a_default_acl(tmp_path, umask, one_user, one_log, archive):
    logs = tmp_path / "logs"
    folder = logs / "2019-01-01"
    if one_log == "is older, and so is the day":
        (_seed(folder) / "a.log").chmod(0o640)
    else:
        logs.mkdir()
    _set_acl(logs, "default", (_OWNER, 7, _NOBODY), (_USER, one_user, 1001), (_GROUP, 5, _NOBODY), (_MASK, 7, _NOBODY), (_OTHERS, 0, _NOBODY))
    if not folder.exists():
        _seed(folder)
    if one_log == "has none":
        (tmp_path / "b.log").write_text("x\n")
        (tmp_path / "b.log").chmod(0o640)
        (tmp_path / "b.log").rename(folder / "b.log")
    elif one_log == "names another user":
        _set_acl(folder / "a.log", "access", (_OWNER, 6, _NOBODY), (_USER, one_user, 1002), (_GROUP, 5, _NOBODY), (_MASK, 6, _NOBODY), (_OTHERS, 0, _NOBODY))
    assert compress_folder(str(folder), disable_colors=True) is True
    assert _mode(logs / "2019-01-01.tar.xz") == archive


@pytest.mark.skipif(not hasattr(os, "getxattr"), reason="Linux's ACLs")
@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("code, archive", [(errno.ENODATA, 0o644), (errno.EOPNOTSUPP, 0o644), (errno.EIO, 0o600)], ids=["none", "not supported", "not read"])
def test_an_acl_that_cannot_be_read_closes_the_archive(tmp_path, monkeypatch, capsys, umask, code, archive):
    folder = _seed(tmp_path / "2019-01-01")
    real_getxattr = os.getxattr

    def getxattr(fd, name):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            return real_getxattr(fd, name)
        raise OSError(code, os.strerror(code))  # of the log, and of the archive

    monkeypatch.setattr(os, "getxattr", getxattr)
    assert compress_folder(str(folder), disable_colors=True) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == archive and capsys.readouterr().err == ""
