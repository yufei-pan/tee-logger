"""log_dir_mode: the mode of the folders Tee_Logger makes, and of the archives made of them."""
import lzma
import os
import shutil
import stat
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import Tee_Logger
from Tee_Logger import compress_folder
from log_utils import close_tee_logger, find_log_files, make_tee_logger, read_log_text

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
        modes[str(path)] = _mode(path)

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
@pytest.mark.parametrize("backend", ["tar-cli", "tarfile", "failing-tar"])
def test_an_archive_and_its_claim_are_no_wider_open_than_the_mode(tmp_path, monkeypatch, umask, born, backend, given, claim, archive):
    if backend == "tarfile":
        monkeypatch.setattr(Tee_Logger.shutil, "which", lambda name: None)
    elif backend == "failing-tar":
        monkeypatch.setattr(Tee_Logger.shutil, "which", lambda name: name)
        monkeypatch.setattr(Tee_Logger.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=2, stderr=b"simulated"))
    elif not (shutil.which("tar") and shutil.which("xz")):
        pytest.skip("no tar and xz on PATH")
    folder = _seed(tmp_path / "2019-01-01")
    folder.chmod(0o700)  # by hand: the claim and the archive follow the mode given, not the folder's
    born.clear()
    assert compress_folder(str(folder), disable_colors=True, **given) is True
    assert list(born.values()) == [claim]
    assert _mode(tmp_path / "2019-01-01.tar.xz") == archive


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_the_archive_of_a_killed_runs_claim_is_closed_too(tmp_path, umask):
    claim = tmp_path / "2019-01-01.compressing-99999"
    _seed(claim / "2019-01-01")
    (claim / "2019-01-01.tar.xz.tmp").write_text("half an archive, at 0644")
    assert compress_folder(str(claim), disable_colors=True, mode=0o700) is True
    assert _mode(tmp_path / "2019-01-01.tar.xz") == 0o600


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_an_archive_that_cannot_be_made_puts_the_folder_back(tmp_path, monkeypatch, capsys, umask):
    folder = _seed(tmp_path / "2019-01-01")

    def refuse(path, mode):
        raise PermissionError("simulated")

    monkeypatch.setattr(Tee_Logger, "_new_file", refuse)
    assert compress_folder(str(folder), disable_colors=True, mode=0o700) is False
    assert [p.name for p in tmp_path.iterdir()] == ["2019-01-01"] and (folder / "a.log").exists()
    assert "simulated" in capsys.readouterr().err


@pytest.mark.parametrize("umask", [0o022], indirect=True)
@pytest.mark.parametrize("backend", ["tar-cli", "tarfile"])
def test_the_archive_goes_to_a_file_of_its_own(tmp_path, monkeypatch, umask, backend):
    if backend == "tarfile":
        monkeypatch.setattr(Tee_Logger.shutil, "which", lambda name: None)
    claim, other = tmp_path / "2019-01-01.compressing-99999", tmp_path / "other"
    _seed(claim / "2019-01-01")
    other.write_text("x")
    (claim / "2019-01-01.tar.xz.tmp").symlink_to(other)
    assert compress_folder(str(claim), disable_colors=True, mode=0o700) is True
    assert other.read_text() == "x" and _mode(other) == 0o644
    archive = tmp_path / "2019-01-01.tar.xz"
    assert not archive.is_symlink() and _mode(archive) == 0o600
    with tarfile.open(str(archive)) as tar:
        assert tar.extractfile("2019-01-01/a.log").read() == b"x\n"  # (macOS can add a ._a.log beside it)
    lzma.decompress(archive.read_bytes())  # (fails on an archive that tar padded with NULs, as macOS's does what goes to "-")


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_a_file_put_at_the_archives_name_meanwhile_is_not_written_to(tmp_path, monkeypatch, umask):
    claim, other = tmp_path / "2019-01-01.compressing-99999", tmp_path / "other"
    _seed(claim / "2019-01-01")
    other.write_text("x")
    (claim / "2019-01-01.tar.xz.tmp").symlink_to(other)
    monkeypatch.setattr(Tee_Logger, "_remove_quietly", lambda path: None)  # as one put there just after the removal
    assert compress_folder(str(claim), disable_colors=True) is False
    assert other.read_text() == "x" and (tmp_path / "2019-01-01" / "a.log").read_text() == "x\n"


@pytest.mark.parametrize("umask", [0o022], indirect=True)
def test_the_days_archived_in_an_open_log_folder_are_closed(tmp_path, monkeypatch, umask):
    earlier = make_tee_logger(tmp_path, programName="mode_year")  # without the mode: its folders are open
    close_tee_logger(earlier)
    old_day, logs = _folders(earlier, tmp_path)
    tl = make_tee_logger(tmp_path, programName="mode_year", log_dir_mode=0o700, compressLogAfterMonths=2)
    _log_later(tl, monkeypatch, "a hundred days on", days=100)
    assert _mode(logs) == 0o755 and not old_day.exists()
    assert _mode(logs / (old_day.name + ".tar.xz")) == 0o600
