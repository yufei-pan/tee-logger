"""A teeLogger that is handed to a worker process, or loaded from a pickle, writes to the log of the one it was made from."""
import copy
import logging
import multiprocessing
import os
import pickle
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import Tee_Logger
from Tee_Logger import teeLogger
from log_utils import close_tee_logger, find_log_files, make_tee_logger, read_log_text

pytestmark = pytest.mark.skipif(sys.version_info < (3, 7), reason="Python 3.6 cannot pickle a logging.Logger, and says so")

TESTS = Path(__file__).resolve().parent


@pytest.mark.parametrize("backend", [None, "xz"])
@pytest.mark.parametrize("method", ["fork", "spawn", "forkserver"])
def test_a_worker_writes_to_its_parents_log(tmp_path, method, backend):
    # 6.58 wrote no line of a worker that spawn or forkserver started: nothing logs under the name in its process
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"no {method} here")
    script = tmp_path / "parent.py"
    script.write_text(
        "import logging, multiprocessing, os, sys, threading\n"
        f"sys.path[:0] = [{str(TESTS.parent / 'src')!r}, {str(TESTS)!r}]\n"
        "from Tee_Logger import teeLogger\n"
        "def work(tl, n):\n"
        "    tl.info('worker %d by itself' % n)\n"
        "    logging.getLogger('app').info('worker %d by the stdlib' % n)\n"
        "    assert not any(t.name == 'teeLogger-cleanup' for t in threading.enumerate())\n"
        "if __name__ == '__main__':\n"
        f"    tl = teeLogger({str(tmp_path)!r}, 'app', suppressPrintout=False, in_place_compression={backend!r},\n"
        "                   compressLogAfterMonths=1, flush_interval=60)\n"
        f"    os.makedirs({str(tmp_path / 'app_log' / '2020-06-01')!r})  # for the next start's cleanup, not for a worker's\n"
        f"    context = multiprocessing.get_context({method!r})\n"
        "    workers = [context.Process(target=work, args=(tl, n)) for n in range(3)]\n"
        "    for worker in workers:\n"
        "        worker.start()\n"
        "    for worker in workers:\n"
        "        worker.join(60)\n"
        "    tl.info('back in the parent')\n"
        "    sys.exit(0 if [worker.exitcode for worker in workers] == [0, 0, 0] else 1)\n",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    errors = proc.stderr.decode()
    assert proc.returncode == 0, errors
    (log,) = find_log_files(tmp_path / "app_log")  # one run is one log
    text = read_log_text(log)
    for n in range(3):
        assert text.count(f"worker {n} by itself\n") == text.count(f"worker {n} by the stdlib\n") == 1, text
    assert text.count(">Starting app at ") == text.count("back in the parent\n") == 1, text
    assert errors == f"[INFO] Log file: {log}\n"  # said once, by the parent
    assert (tmp_path / "app_log" / "2020-06-01").is_dir()


def _in_a_new_process(tl):
    """What a process in which nothing logs under ``tl``'s name yet makes of its pickle."""
    data = pickle.dumps(tl)
    for handler in list(tl.logger.handlers):
        tl.logger.removeHandler(handler)
        handler.close()
    tl.logger.setLevel(logging.NOTSET)
    tl.logger.propagate = True
    return pickle.loads(data)


@pytest.mark.parametrize("again", [copy.copy, copy.deepcopy, lambda tl: pickle.loads(pickle.dumps(tl))],
                         ids=["copy", "deepcopy", "pickle"])
def test_a_copy_in_one_process_shares_the_open_log(tmp_path, monkeypatch, again):
    # so does what a Pool hands back, and an argument of a forked Pool's task, which is a pickle too
    tl = make_tee_logger(tmp_path, programName="copies")
    handlers = list(tl.logger.handlers)
    monkeypatch.setattr(Tee_Logger, "_open_append_nofollow", None)  # nothing opens a log
    other = again(tl)
    other.info("from the copy")
    monkeypatch.undo()
    close_tee_logger(tl)
    assert other is not tl and other.logger is tl.logger
    assert handlers and "from the copy\n" in read_log_text(Path(tl.logFileName))


def test_a_loaded_logger_takes_the_log_of_a_logger_that_the_process_made_itself(tmp_path):
    first = make_tee_logger(tmp_path / "first", programName="own")
    data = pickle.dumps(first)
    second = make_tee_logger(tmp_path / "second", programName="own")
    pickle.loads(data).info("where the process logs")
    close_tee_logger(second)
    assert "where the process logs\n" in read_log_text(Path(second.logFileName))
    assert "where the process logs\n" not in read_log_text(Path(first.logFileName))


@pytest.mark.parametrize("seconds, order, logs", [
    ((1, 2), "AB", "AB"),  # the next job's logger
    ((1, 2), "AABBA", "AABBB"),  # and a late task of the job before: as in the parent, whose lines all go to the newest one's log
    ((1, 2), "BAB", "BBB"),  # a checkpoint that holds the logger of an older run
    ((1, 1), "ABB", "ABB"),  # two that were made in the same second
])
def test_of_the_loggers_that_a_worker_is_handed_the_newest_has_the_log(tmp_path, seconds, order, logs):
    # a Pool's worker lives on; the first one had the log for good, and after one with noLog all later lines were lost
    data, files = {}, {}
    for name, second in zip("AB", seconds):
        tl = make_tee_logger(tmp_path / name, programName="jobs")
        tl.currentDateTime = tl.currentDateTime[:11] + "00-00-0%d" % second
        tl._make_day_folder()  # as if it had been made then
        data[name], files[name] = pickle.dumps(tl), Path(tl.logFileName)
        close_tee_logger(tl)
    open_now = None
    for n, name in enumerate(order):
        loaded = pickle.loads(data[name])
        loaded.info("line %d" % n)
        before, (open_now,) = open_now, loaded.logger.handlers
        assert (open_now is before) == (n > 0 and logs[n] == logs[n - 1])  # opened once, not for each task
    close_tee_logger(loaded)
    texts = {name: read_log_text(path) if path.exists() else "" for name, path in files.items()}
    assert "".join(name for n in range(len(order)) for name in "AB" if "line %d\n" % n in texts[name]) == logs, texts


@pytest.mark.parametrize("silent_first", [True, False])
def test_a_worker_that_was_handed_a_logger_without_a_log_too_writes_to_the_others(tmp_path, silent_first):
    silent = make_tee_logger(tmp_path, programName="next", noLog=True)
    tl = make_tee_logger(tmp_path, programName="next")
    silent.currentDateTime = tl.currentDateTime  # made in one second, as two at the top of a script are
    data = [pickle.dumps(silent), pickle.dumps(tl)]
    close_tee_logger(tl)
    loaded = [pickle.loads(one) for one in (data if silent_first else data[::-1])]
    for one in loaded:
        one.info("nowhere" if one.noLog else "in the log")
    close_tee_logger(loaded[0])
    text = read_log_text(Path(tl.logFileName))
    assert "in the log\n" in text and "nowhere" not in text


def test_two_threads_that_load_a_logger_at_once_open_one_log(tmp_path, monkeypatch):
    # each found none, and both logs stayed: every later line was in the file twice
    tl = make_tee_logger(tmp_path, programName="at_once")
    data = pickle.dumps(tl)
    close_tee_logger(tl)
    both, real_open, real_look = threading.Barrier(2), Tee_Logger._open_append_nofollow, teeLogger._own_handlers

    def opened_together(path):
        both.wait(20)
        return real_open(path)

    def looked_slowly(self):  # without the lock the other thread looks too, before this one has attached its own
        own = real_look(self)
        time.sleep(0.2)
        return own

    with monkeypatch.context() as patch:
        patch.setattr(Tee_Logger, "_open_append_nofollow", opened_together)
        patch.setattr(teeLogger, "_own_handlers", looked_slowly)
        threads = [threading.Thread(target=pickle.loads, args=(data,)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
    assert len(tl.logger.handlers) == 1 and not both.broken
    tl.info("once")
    close_tee_logger(tl)
    assert read_log_text(Path(tl.logFileName)).count("once\n") == 1


@pytest.mark.parametrize("backend", [None, "gzip"])
def test_a_loaded_logger_holds_its_file_open_from_its_first_record_on(tmp_path, backend):
    # jobs that make a logger each and are handed back by a pool: the parent ran out of files that it may open
    loaded = _in_a_new_process(make_tee_logger(tmp_path, programName="handed_back", in_place_compression=backend))
    (handler,) = loaded.logger.handlers
    assert handler.stream is None
    loaded.info("the first")
    loaded.info("the second")
    assert handler.stream is not None
    close_tee_logger(loaded)
    text = read_log_text(Path(loaded.logFileName))
    assert text.index("Starting") < text.index("the first\n") < text.index("the second\n")


def test_a_users_own_handler_stays_beside_the_log_of_a_loaded_logger(tmp_path):
    tl = make_tee_logger(tmp_path, programName="beside")
    data, seen = pickle.dumps(tl), []
    close_tee_logger(tl)

    class Seen(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    mine = Seen()
    tl.logger.addHandler(mine)
    loaded = pickle.loads(data)
    loaded.info("to both")
    tl.logger.removeHandler(mine)
    close_tee_logger(loaded)
    assert seen == ["to both"] and "to both\n" in read_log_text(Path(tl.logFileName))


@pytest.mark.skipif(os.name == "nt", reason="symlinks not asserted on Windows")
def test_a_worker_leaves_the_latest_link_to_a_newer_run(tmp_path):
    tl = make_tee_logger(tmp_path, programName="linked")
    latest = tmp_path / "linked_log" / "linked_latest.log"
    latest.unlink()
    latest.symlink_to("a newer run's log")
    close_tee_logger(_in_a_new_process(tl))
    assert os.readlink(str(latest)) == "a newer run's log"


@pytest.mark.parametrize("backend", [None, "gzip"])
def test_a_logger_loaded_after_midnight_begins_the_new_days_file(tmp_path, monkeypatch, backend):
    # and does not make the old day's folder again, which a cleanup may have archived since
    import shutil

    tl = make_tee_logger(tmp_path, programName="late", in_place_compression=backend)
    old = Path(tl.logFileName)
    data = pickle.dumps(tl)
    close_tee_logger(tl)
    shutil.rmtree(str(old.parent))
    later = time.time() + 2 * 86400
    with monkeypatch.context() as patch:
        patch.setattr(Tee_Logger.datetime, "datetime", _clock_at(later))
        patch.setattr(time, "time", lambda: later)
        loaded = pickle.loads(data)
        loaded.info("the day after next")
        close_tee_logger(loaded)
    new = Path(loaded.logFileName)
    assert new.parent.name == time.strftime("%Y-%m-%d", time.localtime(later)) and not old.parent.exists()
    lines = read_log_text(new).splitlines()
    assert len(lines) == 2 and f"Continued from {old}" in lines[0] and "the day after next" in lines[1], lines
    if os.name != "nt":
        latest = tmp_path / "late_log" / ("late_latest.log" + (".gz" if backend else ""))
        assert latest.resolve() == new.resolve()


@pytest.mark.parametrize("backend", [None, "gzip"])
def test_a_worker_on_another_host_writes_a_file_of_its_own_beside(tmp_path, monkeypatch, backend):
    # two hosts that append to one file of a network file system write over each other's lines
    tl = make_tee_logger(tmp_path, programName="hosts", in_place_compression=backend)
    data = pickle.dumps(tl)
    close_tee_logger(tl)
    monkeypatch.setattr(Tee_Logger, "_HOST", "node2")
    loaded = pickle.loads(data)
    loaded.info("from node2")
    again = pickle.dumps(loaded)
    close_tee_logger(loaded)
    second = pickle.loads(again)  # and hands it on there
    second.info("from node2 again")
    close_tee_logger(second)
    here, there = Path(tl.logFileName), Path(loaded.logFileName)
    assert there == Path(second.logFileName) == here.parent / here.name.replace(".log", "_node2.log")
    lines = read_log_text(there).splitlines()
    assert len(lines) == 3 and f"Continued from {here}" in lines[0] and "from node2 again" in lines[2], lines
    if os.name != "nt":
        assert (tmp_path / "hosts_log" / ("hosts_latest.log" + (".gz" if backend else ""))).resolve() == here.resolve()


def test_a_windows_host_has_a_name_too():
    # there is no os.uname() there: without a name two hosts would count as one, and write one file
    code = ("import os, sys; vars(os).pop('uname', None); os.environ['COMPUTERNAME'] = 'PC1'\n"
            f"sys.path.insert(0, {str(TESTS.parent / 'src')!r})\n"
            "import Tee_Logger; print(Tee_Logger._HOST)")
    assert subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, timeout=60).stdout.split() == [b"PC1"]


def _clock_at(now):
    import datetime

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now, tz)

    return Clock


def test_a_worker_that_cannot_write_there_says_so_and_logs_in_the_fallback_folder(tmp_path, monkeypatch, capsys):
    # one on another host, or of another user: it logs where a teeLogger that is made there would
    import shutil

    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(shared))
    tl = make_tee_logger(tmp_path / "logs", programName="away")
    old = tl.logFileName
    data = pickle.dumps(tl)
    close_tee_logger(tl)
    shutil.rmtree(str(tmp_path / "logs"))
    (tmp_path / "logs").write_text("")  # a file where the folder was
    loaded = pickle.loads(data)
    loaded.info("not lost")
    close_tee_logger(loaded)
    (log,) = find_log_files(shared)
    assert str(log) == loaded.logFileName and "not lost\n" in read_log_text(log)
    assert f"Continued from {old}\n" in read_log_text(log)
    assert "Failed to create log file!" in capsys.readouterr().err


def test_a_worker_of_a_parent_that_logs_in_the_fallback_folder_logs_there_too(tmp_path, monkeypatch, capsys):
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(shared))
    (tmp_path / "a_file").write_text("")
    tl = make_tee_logger(tmp_path, programName="both", systemLogFileDir=str(tmp_path / "a_file" / "logs"))
    capsys.readouterr()
    loaded = _in_a_new_process(tl)
    loaded.info("from the worker")
    close_tee_logger(loaded)
    (log,) = find_log_files(shared)
    assert str(log) == tl.logFileName == loaded.logFileName and "from the worker\n" in read_log_text(log)
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(tl.systemLogFileDir).st_mode) == 0o700
    assert capsys.readouterr().err == ""  # the parent has said it


def test_a_worker_with_no_log_writes_nothing(tmp_path, capsys):
    loaded = _in_a_new_process(make_tee_logger(tmp_path, programName="silent", noLog=True))
    loaded.error("nowhere")
    logging.getLogger("silent").error("nowhere either")
    assert loaded.logger.handlers and not loaded.logger.propagate  # (pytest's handlers of the root logger would take the line)
    close_tee_logger(loaded)
    assert not list(tmp_path.iterdir()) and capsys.readouterr().err == ""


class _Slotted(teeLogger):
    __slots__ = ("job",)

    def __init__(self, job, *args, **kwargs):
        self.job, self.shift = job, "night"
        super().__init__(*args, **kwargs)


def test_a_subclass_is_loaded_with_what_it_added(tmp_path):
    tl = _Slotted(7, str(tmp_path), "sub", suppressPrintout=True, compressLogAfterMonths=0, deleteLogAfterYears=0)
    loaded = _in_a_new_process(tl)
    loaded.info("job %d" % loaded.job)
    close_tee_logger(loaded)
    assert type(loaded) is _Slotted and (loaded.job, loaded.shift) == (7, "night")
    assert "job 7\n" in read_log_text(Path(tl.logFileName))


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_fallback_folder_is_closed_for_the_pickle_of_an_older_version_too(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "a_file").write_text("")
    tl = make_tee_logger(tmp_path, programName="older_fb", systemLogFileDir=str(tmp_path / "a_file" / "logs"))
    del tl.__dict__["_fallback"], tl.__dict__["_host"]
    data = pickle.dumps(tl)
    close_tee_logger(tl)
    shutil.rmtree(tl.systemLogFileDir)
    close_tee_logger(pickle.loads(data))
    assert stat.S_IMODE(os.stat(tl.systemLogFileDir).st_mode) == 0o700


def test_a_log_folder_with_a_name_like_the_fallback_folders_stays_the_log_folder(tmp_path):
    tl = make_tee_logger(tmp_path / "teeLogger-app", programName="older_own")
    del tl.__dict__["_host"]  # as 6.58 and older made it
    data = pickle.dumps(tl)
    close_tee_logger(tl)
    loaded = pickle.loads(data)
    loaded.info("where it was")
    close_tee_logger(loaded)
    assert loaded.systemLogFileDir == tl.systemLogFileDir and "where it was\n" in read_log_text(Path(loaded.logFileName))


@pytest.mark.parametrize("lacks, logs", [("_log_dir_mode", True), ("_binary_mode", False)], ids=["6.54", "6.40"])
def test_the_pickle_of_an_older_version_is_loaded(tmp_path, monkeypatch, capsys, lacks, logs):
    # a pickle can be a file that holds a logger among other things: those are loaded whatever becomes of its log
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(tmp_path / "nowhere"))
    tl = make_tee_logger(tmp_path, programName="older", log_dir_mode=0o777)
    del tl.__dict__[lacks], tl.__dict__["_host"]
    loaded = _in_a_new_process(tl)
    loaded.warning("read by a newer one")
    close_tee_logger(loaded)
    err, log = capsys.readouterr().err, Path(loaded.logFileName)
    assert log.name.endswith(f"_{Tee_Logger._HOST}.log")  # it does not say on which host it was made
    assert (log.exists() and "read by a newer one\n" in read_log_text(log)) == logs, err
    assert logs or "_binary_mode" in err and "read by a newer one" in err, err
