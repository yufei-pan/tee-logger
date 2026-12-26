"""Regression tests for output from several threads or a signal handler at once."""
import decimal
import errno
import fractions
import gc
import io
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

import Tee_Logger
from Tee_Logger import printWithColor
from log_utils import (close_tee_logger, count_members, find_log_files, make_tee_logger, read_log_text, salvage_log_text,
                       unique_name)


class InterruptingStream:
    """A write-through stream that runs ``interrupt`` once, right after its first write().

    That is where another thread (or a signal handler on this one) could get to
    write to the same stream, so it forces the worst-case interleaving without
    any timing dependence.
    """

    def __init__(self, interrupt=None):
        self.writes = []
        self.interrupt = interrupt

    def write(self, data):
        if not data:  # print(..., end='') writes its empty end separately
            return 0
        self.writes.append(data)
        interrupt, self.interrupt = self.interrupt, None
        if interrupt is not None:
            interrupt()
        return len(data)

    def flush(self):
        pass

    def isatty(self):
        return False

    def getvalue(self):
        return "".join(self.writes)


@pytest.mark.parametrize("disable_colors", [True, False])
def test_print_with_color_writes_each_line_once(disable_colors):
    stream = InterruptingStream()
    stream.interrupt = lambda: printWithColor("second", "error", disable_colors=disable_colors, file=stream)
    printWithColor("first", "warning", disable_colors=disable_colors, file=stream)
    lines = stream.getvalue().splitlines()
    assert len(lines) == 2, stream.writes
    assert lines[0].endswith("first" + ("" if disable_colors else Tee_Logger.bcolors.ENDC))
    assert lines[1].endswith("second" + ("" if disable_colors else Tee_Logger.bcolors.ENDC))
    assert all(w.endswith("\n") and w.count("\n") == 1 for w in stream.writes)


def test_diagnostics_and_console_output_are_single_writes(tmp_path, monkeypatch):
    tl = make_tee_logger(tmp_path, suppressPrintout=False)
    err = InterruptingStream()
    out = InterruptingStream()
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdout", out)
    # the console line (main thread) and a diagnostic (e.g. from the
    # teeLogger-cleanup thread) each interrupted by another writer
    out.interrupt = lambda: out.write("other thread\n")
    err.interrupt = lambda: err.write("other thread\n")
    tl.teeprint("console line")
    tl._diagnose("cleanup failed")
    close_tee_logger(tl)
    assert out.getvalue() == "[INFO] console line\nother thread\n"
    assert err.getvalue() == "[ERROR] cleanup failed\nother thread\n"


def test_print_with_color_goes_through_a_replaced_print(monkeypatch):
    # a program that replaces print() (a TUI, a progress bar) sees the console lines
    import builtins

    seen = []
    monkeypatch.setattr(builtins, "print", lambda *args, **kwargs: seen.append((args, kwargs)))
    printWithColor("routed", "info", disable_colors=True)
    assert seen == [(("[INFO] routed\n",), {"end": "", "file": sys.stdout})]


def test_print_with_color_without_stdout(monkeypatch):
    # print() is a no-op when sys.stdout is None (pythonw); so is printWithColor
    monkeypatch.setattr(sys, "stdout", None)
    printWithColor("nowhere", "info", disable_colors=True)


class FullDisk:
    """Wraps a compressed log's file; its first ``failures`` writes fail as on a full disk.

    With ``short`` such a write puts half the data on disk first and returns that
    count, as write() does when the disk fills up partway through.
    """

    def __init__(self, real, failures=1, short=False):
        self.real = real
        self.failures = failures
        self.short = short
        self.attempts = 0
        self.attempted = threading.Event()

    def write(self, data):
        self.attempts += 1
        try:
            if self.failures > 0:
                self.failures -= 1
                if self.short:
                    return self.real.write(data[: len(data) // 2])
                raise OSError(errno.ENOSPC, "No space left on device")
            return self.real.write(data)
        finally:
            self.attempted.set()

    def __getattr__(self, name):
        return getattr(self.real, name)


def _compressed_handler(tl):
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, Tee_Logger._CompressedFileHandler)]
    return handler


def _fill_disk(handler, **kwargs):
    handler.acquire()
    try:
        handler.stream = FullDisk(handler.stream, **kwargs)
    finally:
        handler.release()
    return handler.stream


def _record_errors(handler):
    errors = []
    handler.handleError = lambda record: errors.append((record, sys.exc_info()[1]))
    return errors


def _wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


@pytest.mark.parametrize("backend", ["gzip", "xz"])
def test_a_short_write_leaves_no_partial_member(tmp_path, backend):
    # half a member would hide everything appended after it from the decompressors; each record is
    # written at once (flush_interval=0), so the second is the write the full disk cuts short
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=0)
    handler = _compressed_handler(tl)
    errors = _record_errors(handler)
    tl.warning("before the disk filled up")
    disk = _fill_disk(handler, short=True)
    tl.warning("lost to the full disk")
    handler.stream = disk.real
    tl.warning("after space was freed")
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    assert len(errors) == 1 and "wrote" in str(errors[0][1]), errors
    assert "the disk may be full" in str(errors[0][1]), errors  # the kernel reports no ENOSPC after the cut
    text = read_log_text(path)  # the whole file decodes
    assert "before the disk filled up" in text and "after space was freed" in text
    assert "lost to the full disk" not in text


def test_a_failed_background_write_is_reported_and_the_flusher_carries_on(tmp_path, flusher_watch):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=0.05)
    handler = _compressed_handler(tl)
    errors = _record_errors(handler)
    disk = _fill_disk(handler)
    tl.info("dropped with the failed write")
    assert disk.attempted.wait(10), "the flusher never tried to write"
    tl.info("written by the timer later")
    path = Path(tl.logFileName)
    assert _wait_for(lambda: "written by the timer later" in salvage_log_text(path))
    close_tee_logger(tl)
    assert len(errors) == 1 and errors[0][1].errno == errno.ENOSPC, errors
    assert "dropped with the failed write" not in read_log_text(path)
    assert flusher_watch.started == 1


def test_the_flusher_outlives_a_failed_write_it_cannot_report(tmp_path, monkeypatch):
    # stderr closed by the program: logging's own report of the failure raises ValueError
    import io

    closed = io.StringIO()
    closed.close()
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=0.05)
    handler = _compressed_handler(tl)
    disk = _fill_disk(handler)
    monkeypatch.setattr(sys, "stderr", closed)
    tl.info("dropped with the failed write")
    assert disk.attempted.wait(10), "the flusher never tried to write"
    tl.info("written by the timer later")
    path = Path(tl.logFileName)
    assert _wait_for(lambda: "written by the timer later" in salvage_log_text(path)), "the flusher died"
    monkeypatch.undo()
    close_tee_logger(tl)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # fork() with the flusher thread running
@pytest.mark.parametrize("made", ["before the fork", "in the child"])
def test_every_warning_a_forked_child_logs_is_written_at_once(tmp_path, made):
    # A bare fork's child leaves with os._exit, which runs no exit hook, so a WARNING that waited for the timer
    # would be lost (the first build of 6.52 kept 4 of 40 errors from four such children): in a child each
    # one is written at once, as 6.51 wrote them, whether its handler was made before the fork or in the child
    # (Python 3.6 too, which tells the fork by the pid)
    tl = make_tee_logger(tmp_path, program_name="forks", in_place_compression="gzip", flush_interval=3600)
    tl.warning("the parent's first warning")  # at once: the parent's next one waits for the timer
    pid = os.fork()
    if pid == 0:  # the child: never return into pytest
        try:
            child = tl
            if made == "in the child":
                child = make_tee_logger(tmp_path, program_name="child", in_place_compression="gzip",
                                        flush_interval=3600)
            for i in range(3):
                child.error(f"the child's error {i}")
        finally:
            os._exit(0)  # no flush at exit: only a write at once keeps them
    _pid, status = os.waitpid(pid, 0)
    text = "".join(read_log_text(path) for path in find_log_files(tmp_path))
    path = Path(tl.logFileName)
    tl.warning("the parent's second warning")
    waited = "the parent's second warning" not in read_log_text(path)
    close_tee_logger(tl)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status
    for i in range(3):
        assert f"the child's error {i}" in text, text
    assert waited  # the child's writes leave the parent's interval as it was


@pytest.mark.skipif(not hasattr(os, "fork") or sys.version_info < (3, 7),
                    reason="needs os.fork, and at-fork hooks (3.6 tells a child by its pid alone)")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # fork() with a flusher thread running
def test_a_forked_child_handed_the_importers_pid_is_still_a_child(tmp_path, monkeypatch):
    # once the pids wrap, a child of a daemonized program can get the pid of the process that imported
    # Tee_Logger (its launcher, gone by then); the at-fork hook marks the child, so it still writes each
    # warning at once (6.52 told a child by its pid alone, took that one for the importer, and kept 1 of 2).
    # The exit code (3 without the hook) is what pins the hook: patching getpid in the parent also leaves the
    # child's handler holding the child's own pid, so its copy of the parent's flusher is not alive in the child,
    # and that alone makes emit write both warnings at once, whatever the hook does.
    importer = Tee_Logger._IMPORT_PID
    assert importer == os.getpid()  # this process imported Tee_Logger, and made the handler below
    tl = make_tee_logger(tmp_path, program_name="wrap", in_place_compression="gzip", flush_interval=3600)
    path = Path(tl.logFileName)
    # true here; in the child it answers the importer's pid from the child's first instruction, as after a wrap
    monkeypatch.setattr(os, "getpid", lambda: importer)
    pid = os.fork()
    if pid == 0:  # the child: never return into pytest
        code = 1
        try:
            tl.warning("the child's first warning")
            tl.warning("the child's second warning")
            code = 0 if Tee_Logger._may_end_without_exit_hooks(importer) else 3
        finally:
            os._exit(code)  # no flush at exit: only the writes made at once keep them
    monkeypatch.undo()
    _pid, status = os.waitpid(pid, 0)
    text = read_log_text(path)
    close_tee_logger(tl)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status
    assert "the child's first warning" in text and "the child's second warning" in text, text
    assert not Tee_Logger._may_end_without_exit_hooks(os.getpid())  # the hook runs in the child only


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # fork() with the flusher thread running
def test_records_buffered_before_a_fork_are_written_once(tmp_path):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    handler = _compressed_handler(tl)
    tl.info("buffered in the parent")
    path = Path(tl.logFileName)
    pid = os.fork()
    if pid == 0:  # the child: never return into pytest
        code = 1
        try:
            # written before the fork, as a daemon's parent leaves with os._exit (3.7+ only:
            # 3.6 runs no at-fork hooks, a known limitation)
            if hasattr(os, "register_at_fork") and "buffered in the parent" not in read_log_text(path):
                os._exit(4)
            tl.info("from the child")
            code = 0 if handler._flusher_stop is not None else 3  # a flusher of its own
            tl.warning("child warning")
        finally:
            os._exit(code)
    _pid, status = os.waitpid(pid, 0)
    tl.warning("parent warning")
    close_tee_logger(tl)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status
    text = read_log_text(path)
    assert text.count("buffered in the parent") == 1, text
    assert all(msg in text for msg in ("from the child", "child warning", "parent warning"))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # fork() with the flusher thread running
def test_a_multiprocessing_worker_writes_its_last_records(tmp_path):
    # the worker leaves with os._exit, which skips logging's own flush at exit
    import multiprocessing

    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    worker = multiprocessing.get_context("fork").Process(target=tl.info, args=("from the worker",))
    worker.start()
    worker.join(30)
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    assert worker.exitcode == 0
    assert "from the worker" in read_log_text(path)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.parametrize("method", ["fork", "forkserver"])
def test_a_worker_that_imports_tee_logger_once_it_runs_writes_its_last_records(tmp_path, method):
    # in a fresh interpreter, as this one imported Tee_Logger long ago
    import multiprocessing
    import subprocess

    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"no {method} here")
    tests = Path(__file__).resolve().parent
    script = tmp_path / "lazy_parent.py"
    script.write_text(
        "import logging, multiprocessing, sys\n"  # logging: as nearly every program has
        f"sys.path[:0] = [{str(tests.parent / 'src')!r}, {str(tests)!r}]\n"
        "import lazy_worker\n"
        "if __name__ == '__main__':\n"
        f"    worker = multiprocessing.get_context({method!r}).Process(\n"
        f"        target=lazy_worker.log_once, args=({str(tmp_path)!r}, 'imported once it ran'))\n"
        "    worker.start()\n"
        "    worker.join(60)\n"
        "    sys.exit(0 if worker.exitcode == 0 else 1)\n",  # None: still running
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()
    files = find_log_files(tmp_path / "lazy_worker_log")
    assert files and "imported once it ran" in read_log_text(files[-1])


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_forkserver_worker_writes_what_it_logs_while_it_starts(tmp_path):
    # a module the worker imports to unpickle its target logs, and the target then logs nothing
    import multiprocessing
    import subprocess

    if "forkserver" not in multiprocessing.get_all_start_methods():
        pytest.skip("no forkserver here")
    tests = Path(__file__).resolve().parent
    script = tmp_path / "startup_parent.py"
    script.write_text(
        # logging: then 3.13+ forkserver workers have no logging.shutdown at exit either
        "import logging, multiprocessing, os, sys\n"
        f"sys.path[:0] = [{str(tests.parent / 'src')!r}, {str(tests)!r}]\n"
        "if __name__ == '__main__':\n"
        "    import startup_worker  # here, not in the forkserver; it logs nothing in this process\n"
        f"    os.environ['TL_STARTUP_ROOT'] = {str(tmp_path)!r}\n"
        "    worker = multiprocessing.get_context('forkserver').Process(target=startup_worker.nothing)\n"
        "    worker.start()\n"
        "    worker.join(60)\n"
        "    print(worker.pid)\n"
        "    sys.exit(0 if worker.exitcode == 0 else 1)\n",  # None: still running
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()
    worker_pid = int(proc.stdout.split()[-1])
    files = find_log_files(tmp_path / "startup_worker_log")
    assert files and f"imported in {worker_pid}\n" in read_log_text(files[-1])


@pytest.mark.parametrize("method", ["fork", "spawn", "forkserver"])
def test_every_warning_a_multiprocessing_worker_logs_is_written_at_once(tmp_path, method):
    # A Pool's terminate(), the end of its with block, kills the workers that have not ended yet, so a WARNING
    # that waited for the timer would be lost (the first build of 6.52 kept as few as 1 of 40 errors): in a
    # worker each one is written at once, as 6.51 wrote them. The worker imports Tee_Logger itself, so only
    # multiprocessing tells it is one, and it leaves with os._exit, which runs no exit hook, as a kill.
    import multiprocessing
    import subprocess

    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"no {method} here")
    script = tmp_path / "worker_parent.py"
    script.write_text(
        "import multiprocessing, os, sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})\n"
        "def work(root):\n"
        "    from Tee_Logger import teeLogger\n"
        "    tl = teeLogger(systemLogFileDir=root, programName='worker', in_place_compression='gzip',\n"
        "                   suppressPrintout=True, compressLogAfterMonths=0, deleteLogAfterYears=0,\n"
        "                   flush_interval=3600)\n"
        "    for i in range(3):\n"
        "        tl.error('the worker error %d' % i)\n"
        "    os._exit(0)\n"
        "if __name__ == '__main__':\n"
        f"    worker = multiprocessing.get_context({method!r}).Process(target=work, args=({str(tmp_path)!r},))\n"
        "    worker.start()\n"
        "    worker.join(60)\n"
        # None: still running. Not the code itself: 3.6's forkserver reports 255 for a worker that left with
        # os._exit (the worker wrote its own status there, and os._exit skips that)
        "    sys.exit(0 if worker.exitcode is not None else 1)\n",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()
    files = find_log_files(tmp_path / "worker_log")
    text = "".join(read_log_text(path) for path in files)
    for i in range(3):
        assert f"the worker error {i}\n" in text, text


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_child_closing_its_logger_does_not_wait_for_the_parents_flusher(tmp_path):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    tl.info("starts the flusher")
    handler = _compressed_handler(tl)
    stop = handler._flusher_stop
    stop._cond.acquire()  # as when the fork lands while the parent's flusher is in stop.wait()
    try:
        pid = os.fork()
        if pid == 0:  # the child: never return into pytest
            threading.Timer(5, os._exit, args=(9,)).start()
            code = 1
            try:
                handler.close()
                code = 0
            finally:
                os._exit(code)
    finally:
        stop._cond.release()
    _pid, status = os.waitpid(pid, 0)
    close_tee_logger(tl)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, "the child hung in close()"


def test_tee_logger_imports_while_another_thread_imports_multiprocessing_util():
    # in a fresh interpreter, with the module as sys.modules holds it before its body runs
    import subprocess

    src = Path(__file__).resolve().parents[1] / "src"
    code = ("import sys, types\n"
            "sys.modules['multiprocessing.util'] = types.ModuleType('multiprocessing.util')\n"
            f"sys.path.insert(0, {str(src)!r})\n"
            "import Tee_Logger\n")
    proc = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode()


def test_a_record_logged_while_another_thread_imports_multiprocessing_util_is_written(tmp_path, monkeypatch, capsys):
    # sys.modules holds a module from the start of its import; its names come as its body runs
    import types

    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    monkeypatch.setitem(sys.modules, "multiprocessing.util", types.ModuleType("multiprocessing.util"))
    monkeypatch.setattr(Tee_Logger, "_WORKER_EXIT_FLUSH", None)
    tl.warning("logged mid-import")
    path = Path(tl.logFileName)
    monkeypatch.undo()
    close_tee_logger(tl)
    assert "Logging error" not in capsys.readouterr().err
    assert "logged mid-import" in read_log_text(path)


def test_a_warning_logged_while_another_thread_imports_multiprocessing_process_is_written(tmp_path, monkeypatch, capsys):
    # current_process() is defined in that module before the variable it returns
    import types

    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    partial = types.ModuleType("multiprocessing.process")
    exec("def current_process():\n    return _current_process\n", partial.__dict__)
    monkeypatch.setitem(sys.modules, "multiprocessing.process", partial)
    tl.warning("written at once")
    tl.warning("waits, logged mid-import")  # within the interval: asks whether this is a worker
    path = Path(tl.logFileName)
    monkeypatch.undo()
    close_tee_logger(tl)
    assert "Logging error" not in capsys.readouterr().err
    assert "waits, logged mid-import" in read_log_text(path)


@pytest.mark.skipif(not hasattr(os, "fork") or sys.version_info < (3, 7),
                    reason="needs os.fork, and at-fork hooks (3.6: a known limitation)")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_child_forked_while_another_thread_rolls_over_can_roll_over(tmp_path, monkeypatch):
    # the thread in the middle of the switch to the new day's file does not exist in the
    # child, and no lock it holds may stay held there
    tl = make_tee_logger(tmp_path)
    held, release = threading.Event(), threading.Event()

    def park_the_switch():
        if threading.current_thread().name == "switching":
            held.set()
            release.wait(10)

    _past_midnight(monkeypatch, tl, park_the_switch)
    holder = threading.Thread(target=tl.info, args=("after midnight",), name="switching", daemon=True)
    holder.start()
    assert held.wait(5)
    pid = os.fork()
    if pid == 0:  # the child: never return into pytest
        threading.Timer(5, os._exit, args=(9,)).start()  # a hang ends the child, reported below
        code = 1
        try:
            later = time.time() + 2 * 86400
            time.time = lambda: later
            tl.info("after the next midnight in the child")  # from the main thread, not a new one
            code = 0
        finally:
            os._exit(code)
    release.set()
    holder.join(10)
    _pid, status = os.waitpid(pid, 0)
    monkeypatch.undo()
    close_tee_logger(tl)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, "the child's rollover hung"


def test_a_fork_no_hook_saw_leaves_the_parents_batch_to_the_parent(tmp_path):
    # Python 3.6 runs no at-fork hooks: the handler tells a fork by its pid
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    handler = _compressed_handler(tl)
    tl.info("the parent's, still buffered")
    handler._pid = -1  # as in the child of such a fork
    tl.warning("the child's")
    assert handler._pid == os.getpid()
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    text = read_log_text(path)
    assert "the parent's" not in text and "the child's" in text


def test_a_record_logged_while_a_batch_is_compressed_gets_its_own_member(tmp_path):
    # a signal handler that logs a WARNING lands in the middle of a flush on its own thread
    tl = make_tee_logger(tmp_path, in_place_compression="xz", flush_interval=3600)
    handler = _compressed_handler(tl)
    real_compress = handler._compress
    interrupted = []

    def compress(data):
        if not interrupted:
            interrupted.append(True)
            tl.warning("from-signal-handler")
        return real_compress(data)

    handler._compress = compress
    tl.info("buffered")
    tl.info("flushes")
    # a flush that no WARNING made (the timer's, the one at exit, an INFO's once the interval is over),
    # so the handler's WARNING is the first of its interval and is written at once, inside it
    handler.flush()
    path = Path(tl.logFileName)
    assert "from-signal-handler" in read_log_text(path)  # on disk before close
    close_tee_logger(tl)
    text = read_log_text(path)
    assert interrupted
    assert all(msg in text for msg in ("buffered", "flushes", "from-signal-handler")), text


def test_a_record_reaching_a_closed_handler_is_written_at_once(tmp_path):
    # e.g. from a thread that looked the handler up just before a later teeLogger of the
    # same name closed it: no flusher is left, so it must not wait in memory
    tl = make_tee_logger(tmp_path, in_place_compression="gzip")
    handler = _compressed_handler(tl)
    tl.logger.removeHandler(handler)
    handler.close()
    handler.handle(logging.makeLogRecord({"msg": "late record", "levelno": logging.INFO,
                                          "levelname": "INFO", "callerFileLocation": "x"}))
    path = Path(tl.logFileName)
    assert "late record" in read_log_text(path)
    handler.close()


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="needs SIGUSR1")
@pytest.mark.parametrize("backend", ["xz", "bz2", "gzip"])
def test_a_real_signal_that_logs_while_a_member_is_finished_leaves_whole_members(tmp_path, backend):
    # 6.43 finished an xz or bz2 stream in steps: a signal handler that logged a WARNING in
    # between wrote a second stream inside the first, and the file was damaged. A member is
    # built whole now, and goes out in one write(): the handler's own member lands on its own.
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=3600)
    handler = _compressed_handler(tl)
    real_compress = handler._compress
    sent = []

    def compress(data):
        member = real_compress(data)
        if not sent:
            sent.append(True)
            os.kill(os.getpid(), signal.SIGUSR1)  # the handler runs before this returns
        return member

    handler._compress = compress
    old = signal.signal(signal.SIGUSR1, lambda signum, frame: tl.warning("from-signal-handler"))
    try:
        tl.info("buffered")
        tl.info("flushes")
        handler.flush()  # no WARNING's flush, so the handler's is the first of its interval: written at once
    finally:
        signal.signal(signal.SIGUSR1, old)
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    text = read_log_text(path)
    assert sent
    for msg in ("buffered", "flushes", "from-signal-handler"):
        assert text.count(msg) == 1, text
    assert text.find("from-signal-handler") < text.find("buffered"), text  # its own member, inside the flush


@pytest.mark.parametrize("backend", ["xz", "gzip"])
def test_a_handler_kept_across_the_midnight_switch_writes_the_new_days_file(tmp_path, monkeypatch, backend):
    # 6.43 closed the old handler at midnight: a record sent to it reopened yesterday's file
    # and started a flusher nothing stops. The switch keeps the handler and changes its file.
    others = {t for t in threading.enumerate() if t.name == "teeLogger-flush"}  # other tests' leftovers
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=3600)
    handler = _compressed_handler(tl)
    first = Path(tl.logFileName)
    tl.info("before-midnight")
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    tl.info("after-midnight")
    monkeypatch.undo()
    second = Path(tl.logFileName)
    mine = lambda: [t for t in threading.enumerate() if t.name == "teeLogger-flush" and t not in others]  # noqa: E731
    (flusher,) = mine()
    handler.handle(logging.makeLogRecord({"msg": "late record", "levelno": logging.INFO,
                                          "levelname": "INFO", "callerFileLocation": "x"}))
    assert handler in tl.logger.handlers and handler.baseFilename == str(second)
    assert mine() == [flusher]
    close_tee_logger(tl)
    flusher.join(10)
    assert not flusher.is_alive(), "the flusher was left running"
    assert first != second
    assert "late record" in read_log_text(second) and "late record" not in read_log_text(first)


@pytest.mark.skipif(not hasattr(signal, "pthread_kill"), reason="needs signal.pthread_kill")
@pytest.mark.parametrize("backend", ["xz", "gzip"])
def test_a_record_in_flight_when_a_signal_handler_flushes_is_written_once(tmp_path, backend):
    # Python 3.6 to 3.9 run a signal handler between nearly any two bytecodes. 6.45's emit() had
    # loaded the batch list and not yet appended to it when the handler's flush wrote that list
    # and put a new one in its place: emit() then appended to the list that was already written,
    # and the record was lost (a handler landing a step earlier wrote the batch twice).
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=3600)
    handler = _compressed_handler(tl)
    armed = []

    class Hooked(type(handler._batch)):
        def append(self, line):  # the signal lands as emit() calls it
            if armed:
                armed.clear()
                signal.pthread_kill(threading.get_ident(), signal.SIGUSR1)
            super().append(line)

    handler._batch = Hooked(handler._batch)
    old = signal.signal(signal.SIGUSR1, lambda signum, frame: tl.warning("from-signal-handler"))
    try:
        tl.info("before")
        armed.append(True)
        tl.info("in-flight")
        assert not armed  # the signal was sent
        tl.info("after")
    finally:
        signal.signal(signal.SIGUSR1, old)
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    text = read_log_text(path)
    for msg in ("before", "in-flight", "after", "from-signal-handler"):
        assert text.count(msg) == 1, (msg, text)


@pytest.mark.skipif(not hasattr(signal, "pthread_kill") or sys.version_info < (3, 7),
                    reason="needs signal.pthread_kill and opcode tracing (Python 3.7+)")
# flush_interval: infinite, each WARNING is written at once, so the handler's is too wherever it lands (a flush
# inside the flush); 3600, the interrupted WARNING is the first of its interval, so the handler's is written at
# once where it lands before that one is, and waits where it lands after
@pytest.mark.parametrize("interval", [float("inf"), 3600])
@pytest.mark.parametrize("backend", ["xz", "gzip"])
def test_a_signal_handler_that_logs_loses_and_repeats_no_record_wherever_it_lands(tmp_path, backend, interval):
    # A real signal at each instruction of emit() and flush() in turn: Python 3.6 to 3.9 can run
    # a handler at nearly any of them. No record may be lost or written twice, and the records
    # of the interrupted thread stay in the order it logged them.
    handler_class = Tee_Logger._CompressedFileHandler
    watched = (handler_class.emit.__code__, handler_class.flush.__code__)
    now = {"tl": None, "wait": None, "sent": 0, "ran": 0}

    def tracer(frame, event, arg):
        if frame.f_code not in watched:
            return None
        frame.f_trace_opcodes = True
        if event == "opcode" and now["wait"] is not None:
            if now["wait"] == 0:
                now["wait"] = None
                now["sent"] += 1
                signal.pthread_kill(threading.get_ident(), signal.SIGUSR1)
            else:
                now["wait"] -= 1
        return tracer

    def handler(signum, frame):
        now["ran"] += 1
        now["tl"].warning("from-signal-handler")

    old = signal.signal(signal.SIGUSR1, handler)
    wrong = []
    try:
        # Python 3.12 reports a function's opcodes only from its second traced call
        now["tl"] = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=interval)
        sys.settrace(tracer)
        try:
            now["tl"].warning("warm up")
        finally:
            sys.settrace(None)
        close_tee_logger(now["tl"])
        for step in range(5000):  # far more than the instructions emit() and flush() run
            tl = now["tl"] = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=interval)
            now["sent"] = now["ran"] = 0
            tl.info("first")
            tl.info("second")
            now["wait"] = step
            sys.settrace(tracer)
            try:
                tl.warning("in-flight")  # flushes: the batch holds two records, and this one
            finally:
                sys.settrace(None)
            now["wait"] = None
            tl.info("last")
            path = Path(tl.logFileName)
            close_tee_logger(tl)
            if not now["sent"]:
                break
            text = read_log_text(path)
            counts = {msg: text.count(msg) for msg in ("first", "second", "in-flight", "from-signal-handler", "last")}
            mine = [text.find(msg) for msg in ("first", "second", "in-flight", "last")]
            if now["ran"] != 1 or set(counts.values()) != {1} or mine != sorted(mine):  # the handler's own may be anywhere
                wrong.append((step, now["ran"], counts, mine))
        else:
            pytest.fail("emit() and flush() ran 5000 instructions?")
    finally:
        signal.signal(signal.SIGUSR1, old)
    assert step > 50, step  # it did run the instructions of both
    assert not wrong, wrong


def _interrupting(how):
    """A signal that raises in the main thread as it is sent: Ctrl-C, or a SIGTERM handler that calls sys.exit()."""
    if how == "ctrl-c":
        return signal.SIGINT, signal.default_int_handler, KeyboardInterrupt
    return signal.SIGTERM, lambda signum, frame: sys.exit(1), SystemExit


@pytest.mark.skipif(not hasattr(signal, "pthread_kill"), reason="needs signal.pthread_kill")
@pytest.mark.parametrize("how", ["ctrl-c", "sys.exit"])
@pytest.mark.parametrize("backend", ["xz", "gzip"])
def test_a_ctrl_c_while_a_batch_is_compressed_puts_the_batch_back(tmp_path, backend, how):
    # 6.46 dropped the records it had taken for the write: the exception left flush() and
    # the flush at exit found none
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=3600)
    handler = _compressed_handler(tl)
    real_compress = handler._compress
    signum, on_signal, raised = _interrupting(how)
    sent = []

    def compress(data):
        member = real_compress(data)
        if not sent:
            sent.append(True)
            tl.info("meanwhile")  # as a signal handler that logs during the compress would
            signal.pthread_kill(threading.get_ident(), signum)  # lands as the compress call returns
        return member

    handler._compress = compress
    old = signal.signal(signum, on_signal)
    try:
        tl.info("buffered")
        with pytest.raises(raised):
            tl.warning("flushes")
        assert handler._batch_size > 0  # waiting again, and counted
        tl.info("after")
    finally:
        signal.signal(signum, old)
    path = Path(tl.logFileName)
    close_tee_logger(tl)  # as the flush at exit
    text = read_log_text(path)
    assert sent
    for msg in ("buffered", "flushes", "meanwhile", "after"):
        assert text.count(msg) == 1, (msg, text)
    # the batch goes back in front of what was logged while it was compressed
    assert text.find("buffered") < text.find("flushes") < text.find("meanwhile") < text.find("after")


class SignalAfterWrite:
    """A log stream that sends a signal once its first write is done."""

    def __init__(self, real, signum):
        self.real, self.signum, self.sent = real, signum, False

    def write(self, data):
        written = self.real.write(data)
        if not self.sent:
            self.sent = True
            signal.pthread_kill(threading.get_ident(), self.signum)  # lands as write() returns
        return written

    def __getattr__(self, name):
        return getattr(self.real, name)


@pytest.mark.skipif(not hasattr(signal, "pthread_kill"), reason="needs signal.pthread_kill")
@pytest.mark.parametrize("how", ["ctrl-c", "sys.exit"])
def test_a_ctrl_c_as_a_batch_is_written_does_not_write_it_again(tmp_path, how):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=3600)
    handler = _compressed_handler(tl)
    signum, on_signal, raised = _interrupting(how)
    handler.acquire()
    try:
        stream = handler.stream = SignalAfterWrite(handler.stream, signum)
    finally:
        handler.release()
    old = signal.signal(signum, on_signal)
    try:
        tl.info("buffered")
        with pytest.raises(raised):
            tl.warning("flushes")
    finally:
        signal.signal(signum, old)
    path = Path(tl.logFileName)
    close_tee_logger(tl)
    text = read_log_text(path)
    assert stream.sent
    for msg in ("buffered", "flushes"):
        assert text.count(msg) == 1, (msg, text)


def test_a_batch_compressed_across_the_midnight_switch_is_written_to_the_new_days_file(tmp_path, monkeypatch):
    # a signal handler on this thread logs the first record after midnight while the batch is
    # compressed: the switch closes the file the batch was taken from, so the write goes to the
    # file in use once the member is made
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=3600)
    handler = _compressed_handler(tl)
    errors = _record_errors(handler)
    first = Path(tl.logFileName)
    real_compress = handler._compress
    later = time.time() + 2 * 86400

    def compress(data):
        if b"flushes" in data and time.time() < later:
            monkeypatch.setattr(time, "time", lambda: later)
            tl.info("first-after-midnight")
        return real_compress(data)

    handler._compress = compress
    tl.info("buffered")
    tl.warning("flushes")
    monkeypatch.undo()
    second = Path(tl.logFileName)
    close_tee_logger(tl)
    assert not errors, errors
    assert first != second
    text = read_log_text(second)
    for msg in ("buffered", "flushes", "first-after-midnight"):
        assert text.count(msg) == 1, (msg, text)


def test_the_size_that_makes_a_batch_full_starts_again_at_each_write(tmp_path):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=float("inf"))
    handler = _compressed_handler(tl)
    for i in range(1100):  # the 1 MiB limit is reached at about the 950th record
        tl.info(f"rec-{i} " + "x" * 1000)
    assert 0 < len(handler._batch) < 1000  # written once, then buffered again
    assert handler._batch_size == sum(len(line) for line in handler._batch)
    close_tee_logger(tl)


@pytest.fixture
def flusher_watch(monkeypatch):
    """Count the flusher threads started, and capture stderr (where a dying thread's traceback goes)."""
    import io

    class Watch:
        started = 0
        err = io.StringIO()

        @property
        def tracebacks(self):
            return self.err.getvalue().count("Exception in thread teeLogger-flush")

    watch = Watch()
    real_start = threading.Thread.start

    def counting_start(thread):
        if thread.name == "teeLogger-flush":
            watch.started += 1
        return real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", counting_start)
    monkeypatch.setattr(sys, "stderr", watch.err)
    return watch


@pytest.mark.parametrize("interval", [float("inf"), float("nan")])
def test_infinite_flush_interval_starts_no_flusher(tmp_path, flusher_watch, interval):
    # "write only on WARNING+": a timer that never fires needs no thread
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=interval)
    for i in range(100):
        tl.info(f"rec-{i}")
    handler = _compressed_handler(tl)
    time.sleep(0.1)
    assert handler._batch  # INFO records are only buffered
    tl.warning("flush-now")
    assert not handler._batch  # WARNING+ still writes
    path = Path(tl.logFileName)
    assert "flush-now" in read_log_text(path)  # on disk before close
    tl.warning("flush-again")  # each one: with no timer, one that waited would wait until close
    assert "flush-again" in read_log_text(path)
    tl.info("last")
    close_tee_logger(tl)
    assert "last" in read_log_text(path)  # close writes
    assert flusher_watch.started == 0
    assert flusher_watch.tracebacks == 0, flusher_watch.err.getvalue()


def test_a_zero_flush_interval_writes_every_record_at_once(tmp_path):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=0)
    path = Path(tl.logFileName)
    start = count_members(path)  # the "Starting" line's
    for n, log in enumerate((tl.info, tl.warning, tl.warning, tl.info), 1):
        log(f"record {n}")
        assert count_members(path) == start + n and f"record {n}" in read_log_text(path)
    close_tee_logger(tl)


def test_a_warning_that_waits_is_written_by_the_timer(tmp_path):
    # within flush_interval of the last one written at once, a WARNING waits as an INFO line does, and the
    # flusher writes it, due flush_interval after the write before it. 5 s: only a stall that long between
    # the second call and the look after it could let the timer write it first.
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=5)
    path = Path(tl.logFileName)
    tl.error("the first error")
    tl.error("the second error")
    assert "the first error" in read_log_text(path)
    assert "the second error" not in read_log_text(path)  # it waits
    # before close; due about 5 s after the first, and 10 s more for a loaded runner
    assert _wait_for(lambda: "the second error" in read_log_text(path), timeout=15)
    close_tee_logger(tl)


def test_a_warning_is_written_at_once_again_once_the_interval_has_passed_since_the_last_one_that_was(tmp_path):
    # the interval counts from the last WARNING written at once, not from the last WARNING: a program that
    # warns every few seconds still gets one written at once each interval. 5 s, as in the test above: a
    # stall of 4 s between error 2 and the look after it would let the timer write it first.
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=5)
    path = Path(tl.logFileName)
    tl.error("error 1")  # written at once
    time.sleep(1)
    tl.error("error 2")  # waits: the timer writes it 5 s after the first
    assert "error 2" not in read_log_text(path)
    assert _wait_for(lambda: "error 2" in read_log_text(path), timeout=15)  # due in 4 s, 11 s more for a loaded runner
    tl.error("error 3")  # 5 s since error 1 was written at once (the timer wrote error 2 just now): at once
    assert "error 3" in read_log_text(path)
    close_tee_logger(tl)


def test_a_full_batch_is_written_without_waiting_for_the_interval(tmp_path):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=float("inf"))
    for i in range(1100):  # about 1.1 MiB of records
        tl.info(f"rec-{i} " + "x" * 1000)
    path = Path(tl.logFileName)
    assert "rec-0 " in read_log_text(path)  # on disk before close
    close_tee_logger(tl)


@pytest.mark.parametrize("interval", [1e12, 2 * threading.TIMEOUT_MAX])
def test_huge_flush_interval_runs_one_working_flusher(tmp_path, flusher_watch, interval):
    # the interval itself is finite, but longer than Event.wait() accepts
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=interval)
    for i in range(100):
        tl.info(f"rec-{i}")
        time.sleep(0.001)
    time.sleep(0.2)
    handler = _compressed_handler(tl)
    assert handler._flusher_stop is not None
    tl.warning("flush-now")
    path = Path(tl.logFileName)
    assert "flush-now" in read_log_text(path)
    close_tee_logger(tl)
    assert flusher_watch.started == 1
    assert flusher_watch.tracebacks == 0, flusher_watch.err.getvalue()


def test_a_flusher_thread_that_cannot_be_started_is_not_tried_again(tmp_path, monkeypatch):
    # a known limitation (docs/limitations.md): records then wait for a WARNING, a record
    # once the interval is over, or close; with no timer to write one that waits, each
    # WARNING is written at once, as in 6.51
    real_start = threading.Thread.start
    attempts = []

    def start(thread):
        if thread.name != "teeLogger-flush":
            return real_start(thread)
        attempts.append(thread)
        raise RuntimeError("can't start new thread")

    errors = []
    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(Tee_Logger._CompressedFileHandler, "handleError",
                        lambda handler, record: errors.append(sys.exc_info()[1]))
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=60)
    for i in range(100):
        tl.info(f"rec-{i}")
    tl.warning("written")
    tl.warning("written too")  # within the interval of the first
    path = Path(tl.logFileName)
    text = read_log_text(path)
    close_tee_logger(tl)
    # neither a thread attempt nor a report per record, and no record lost
    assert len(attempts) == 1 and len(errors) == 1, (attempts, errors)
    assert "rec-0" in text and "rec-99" in text and "written\n" in text and "written too\n" in text, text


def test_a_flusher_whose_start_an_exception_cut_still_times_the_warnings(tmp_path, monkeypatch):
    # a signal handler's exception (Ctrl-C) can cut start() while it waits for the thread it started; the
    # flusher runs all the same, so a WARNING within the interval of the last one written at once waits for it
    real_start = threading.Thread.start

    def start(thread):
        real_start(thread)
        if thread.name == "teeLogger-flush":
            raise KeyboardInterrupt  # as a handler's, once the thread is running

    path = tmp_path / "cut.log.gz"
    handler = Tee_Logger._CompressedFileHandler(str(path), "gzip", flush_interval=60)
    logger = logging.Logger("cut-start")
    logger.addHandler(handler)
    monkeypatch.setattr(threading.Thread, "start", start)
    with pytest.raises(KeyboardInterrupt):
        logger.info("starts the flusher")
    monkeypatch.undo()
    try:
        assert handler._flusher.is_alive(), "the flusher whose start was cut is not running"
        logger.error("error 1")  # written at once
        logger.error("error 2")  # waits for the flusher
        text = read_log_text(path)
    finally:
        handler.close()
    assert "starts the flusher" in text and "error 1" in text and "error 2" not in text, text
    assert "error 2" in read_log_text(path)  # close writes it


def test_a_flusher_start_cut_before_its_thread_was_made_is_tried_again(tmp_path, monkeypatch):
    # a Ctrl-C inside threading.Thread(...) leaves no thread, so the next record that waits starts the flusher,
    # and the flusher writes a WARNING that waits (6.52 kept no flusher then: the warning waited for a later
    # record or the close). 5 s, as in the timer tests above: only a stall that long between error 1 and the
    # look after error 2 could let the timer write error 2 first.
    real_init = threading.Thread.__init__

    def init(thread, *args, **kwargs):
        real_init(thread, *args, **kwargs)
        if thread.name == "teeLogger-flush":
            raise KeyboardInterrupt  # as a signal handler's, before the constructor returns

    path = tmp_path / "cut.log.gz"
    handler = Tee_Logger._CompressedFileHandler(str(path), "gzip", flush_interval=5)
    logger = logging.Logger("cut-init")
    logger.addHandler(handler)
    monkeypatch.setattr(threading.Thread, "__init__", init)
    with pytest.raises(KeyboardInterrupt):
        logger.info("tries the start")
    monkeypatch.undo()
    try:
        logger.info("starts the flusher")
        logger.error("error 1")  # written at once
        logger.error("error 2")  # waits for the flusher
        waited = "error 2" not in read_log_text(path)
        # due about 5 s after error 1, and 10 s more for a loaded runner
        timed = _wait_for(lambda: "error 2" in read_log_text(path), timeout=15)
    finally:
        handler.close()
    assert waited and timed, read_log_text(path)
    assert "tries the start" in read_log_text(path)


@pytest.mark.parametrize("inside", ["Event", "Thread"])
def test_a_record_logged_inside_the_flusher_start_leaves_one_flusher(tmp_path, monkeypatch, inside):
    # a signal handler's record that waits, logged while the first record that waits makes the flusher's stop
    # event or thread, finds no flusher yet and starts one: the record it interrupted starts none after it.
    # 6.52 started a second one from inside threading.Event(), which close() did not stop.
    cls = getattr(threading, inside)
    real_init = cls.__init__
    fired = []

    def init(obj, *args, **kwargs):
        real_init(obj, *args, **kwargs)
        if not fired and (inside == "Event" or obj.name == "teeLogger-flush"):
            fired.append(obj)
            logger.info("logged inside the start")  # waits, as a handler's INFO line would

    handler = Tee_Logger._CompressedFileHandler(str(tmp_path / "nested.log.gz"), "gzip", flush_interval=60)
    logger = logging.Logger("nested-start")
    logger.addHandler(handler)
    before = set(threading.enumerate())
    monkeypatch.setattr(cls, "__init__", init)
    logger.info("the first record that waits")
    monkeypatch.undo()
    flushers = [t for t in threading.enumerate() if t not in before and t.name == "teeLogger-flush"]
    handler.close()
    assert fired and len(flushers) == 1, flushers
    flushers[0].join(5)
    assert not flushers[0].is_alive()  # close() stopped it


def _exit_as_start_takes_its_lock_back(monkeypatch, name, exiting):
    """Raise ``exiting`` in the main thread inside the start() of the thread called ``name``, where a signal handler's
    exit can land: the wait for the new thread has given up its lock and not taken it back, so Python raises
    "RuntimeError: release unlocked lock" in the exit's place. The new thread is held until the main thread waits
    for it, so that wait happens however the two are scheduled."""
    main = threading.current_thread()
    real_start, real_bootstrap = threading.Thread.start, threading.Thread._bootstrap_inner
    release, restore = threading.Condition._release_save, threading.Condition._acquire_restore
    waiting = threading.Lock()
    waiting.acquire()
    starting = []  # the thread of that name, from its start() until the exit is raised

    def start(thread):
        if thread.name == name:
            starting.append(thread)
        real_start(thread)

    def bootstrap(thread):
        if thread.name == name:
            waiting.acquire(timeout=10)
        real_bootstrap(thread)

    def release_save(cond):
        release(cond)
        if starting and threading.current_thread() is main:
            waiting.release()

    def acquire_restore(cond, state):
        restore(cond, state)
        if starting and threading.current_thread() is main:
            starting.clear()
            release(cond)  # not taken back; and the new thread, which woke this one with the lock held, is done with it
            raise exiting

    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(threading.Thread, "_bootstrap_inner", bootstrap)
    monkeypatch.setattr(threading.Condition, "_release_save", release_save)
    monkeypatch.setattr(threading.Condition, "_acquire_restore", acquire_restore)


@pytest.mark.parametrize("kind", [KeyboardInterrupt, SystemExit])
def test_a_ctrl_c_while_the_flusher_starts_comes_out_of_the_log_call(tmp_path, monkeypatch, kind):
    # 6.53 reported "release unlocked lock" as a logging error and went on: the program told to end did not
    path = tmp_path / "exit.log.gz"
    handler = Tee_Logger._CompressedFileHandler(str(path), "gzip", flush_interval=60)
    logger = logging.Logger("exit-in-start")
    logger.addHandler(handler)
    errors = _record_errors(handler)
    exiting = kind()
    _exit_as_start_takes_its_lock_back(monkeypatch, "teeLogger-flush", exiting)
    with pytest.raises(kind) as raised:
        logger.info("starts the flusher")
    monkeypatch.undo()
    assert raised.value is exiting and not errors, errors
    # the handler is as after any start: its lock free, the flusher running until close()
    assert _log_in_thread(None, "", log=lambda: logger.info("from another thread"))
    flusher = handler._flusher
    assert handler._flusher_stop is not None and flusher.is_alive()
    handler.close()
    flusher.join(5)
    assert not flusher.is_alive()
    text = read_log_text(path)
    assert "starts the flusher\n" in text and "from another thread\n" in text, text


@pytest.mark.parametrize("kind", [KeyboardInterrupt, SystemExit])
def test_a_ctrl_c_while_the_cleanup_starts_comes_out_of_the_log_call(tmp_path, monkeypatch, capsys, kind):
    tl = make_tee_logger(tmp_path)
    exiting = kind()
    _past_midnight(monkeypatch, tl, lambda: None)  # the record that crosses midnight starts a cleanup
    _exit_as_start_takes_its_lock_back(monkeypatch, "teeLogger-cleanup", exiting)
    with pytest.raises(kind) as raised:
        tl.info("crosses midnight")
    monkeypatch.undo()
    assert raised.value is exiting
    assert "Failed to start the cleanup" not in capsys.readouterr().err
    close_tee_logger(tl)


def test_a_record_logged_while_handling_a_ctrl_c_reports_a_flusher_that_cannot_start(tmp_path, monkeypatch):
    # the Ctrl-C being handled is that error's context too: it was not replaced, and is not raised again
    real_start = threading.Thread.start

    def start(thread):
        if thread.name == "teeLogger-flush":
            raise RuntimeError("can't start new thread")
        real_start(thread)

    handler = Tee_Logger._CompressedFileHandler(str(tmp_path / "handling.log.gz"), "gzip", flush_interval=60)
    logger = logging.Logger("start-while-handling")
    logger.addHandler(handler)
    errors = _record_errors(handler)
    monkeypatch.setattr(threading.Thread, "start", start)
    try:
        raise KeyboardInterrupt
    except KeyboardInterrupt:
        try:
            logger.info("tidying up")
        except KeyboardInterrupt:  # caught, or pytest would end the whole run
            pytest.fail("the Ctrl-C being handled was raised again")
    handler.close()
    assert [str(error) for _, error in errors] == ["can't start new thread"], errors


_NPROC_SCRIPT = """
import os, resource, sys, threading
sys.path[:0] = [SRC, TESTS]
from log_utils import make_tee_logger

resource.setrlimit(resource.RLIMIT_NPROC, (1, resource.getrlimit(resource.RLIMIT_NPROC)[1]))
try:
    threading.Thread(target=lambda: None).start()
except RuntimeError:  # can't start new thread: the case under test
    pass
else:
    os._exit(5)  # the limit does not stop threads here: root, or a system that counts processes only
tl = make_tee_logger(ROOT, programName="nproc", in_place_compression="gzip", flush_interval=3600)
for i in range(3):
    tl.error("error %d" % i)
sys.stderr.flush()
os._exit(0)  # no exit hook: only the writes made at once keep the errors
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="RLIMIT_NPROC is a Unix limit")
def test_a_logger_whose_flusher_cannot_start_keeps_every_error_of_an_os_exit(tmp_path):
    # a process out of threads: no timer writes what waits, so each WARNING is written at once, as in 6.51.
    # teeLogger's "Starting" line is the record that tries the start, so the first error already finds it
    # failed. Run apart, as the limit applies to the whole process.
    import subprocess

    tests = Path(__file__).resolve().parent
    script = tmp_path / "nproc.py"
    script.write_text(f"SRC, TESTS, ROOT = {str(tests.parent / 'src')!r}, {str(tests)!r}, {str(tmp_path)!r}\n"
                      + _NPROC_SCRIPT, encoding="utf-8")
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if proc.returncode == 5:
        pytest.skip("RLIMIT_NPROC does not stop threads here (root, or not Linux)")
    assert proc.returncode == 0, proc.stderr.decode()
    assert proc.stderr.decode().count("can't start new thread") == 1, proc.stderr.decode()  # the one report of the start
    text = "".join(read_log_text(path) for path in find_log_files(tmp_path / "nproc_log"))
    assert all(f"error {i}\n" in text for i in range(3)), text


@pytest.mark.parametrize("interval, expected", [("30", 30.0), (decimal.Decimal("2"), 2.0), (fractions.Fraction(3, 2), 1.5)])
def test_flush_interval_is_taken_as_a_float(tmp_path, interval, expected):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=interval)
    handler = _compressed_handler(tl)
    assert tl.flush_interval == handler.flush_interval == expected
    assert type(handler.flush_interval) is float
    close_tee_logger(tl)


@pytest.mark.parametrize("interval, error", [(None, TypeError), ("soon", ValueError)])
def test_a_flush_interval_that_is_not_a_number_raises(tmp_path, interval, error):
    with pytest.raises(error):
        make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=interval)


@pytest.mark.parametrize("interval", [None, "30", float("nan")])
@pytest.mark.parametrize("unused", ["uncompressed", "noLog", "devnull"])
def test_flush_interval_is_not_checked_where_it_is_not_used(tmp_path, interval, unused):
    # only a compressed log file has a flush interval
    kwargs = {
        "uncompressed": {},
        "noLog": {"in_place_compression": "gzip", "noLog": True},
        "devnull": {"in_place_compression": "gzip", "systemLogFileDir": "/dev/null"},
    }[unused]
    tl = make_tee_logger(tmp_path, flush_interval=interval, **kwargs)
    tl.info("fine")
    if unused == "uncompressed":
        path = Path(tl.logFileName)
        close_tee_logger(tl)
        assert "fine" in read_log_text(path)
    else:
        close_tee_logger(tl)


def test_negative_flush_interval_flushes_every_record(tmp_path):
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=-1)
    tl.info("each")
    handler = _compressed_handler(tl)
    assert not handler._batch
    path = Path(tl.logFileName)
    assert "each" in read_log_text(path)
    close_tee_logger(tl)


def _log_in_thread(tl, msg, log=None, timeout=10):
    """Log ``msg`` (with ``log()``, default ``tl.info``) from a worker thread; return False if it is still stuck after ``timeout``."""
    errors = []

    def run():
        try:
            (log or (lambda: tl.info(msg)))()
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    worker = threading.Thread(target=run, name="rollover-test")
    worker.daemon = True  # a deadlocked worker must not keep the test run alive
    worker.start()
    worker.join(timeout)
    assert not errors, errors
    return not worker.is_alive()


def _past_midnight(monkeypatch, tl, during_open):
    """Move the clock two days on and run ``during_open()`` as the rollover opens the new
    day's file, under the handler lock and before the switch."""
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    real_open = handler._open
    opens = []

    def open_log_file():
        opens.append(handler.baseFilename)
        during_open()
        return real_open()

    monkeypatch.setattr(handler, "_open", open_log_file)
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    return opens


def test_logging_from_inside_rollover_does_not_deadlock(tmp_path, monkeypatch):
    tl = make_tee_logger(tmp_path)
    tl.info("before-midnight")
    first = Path(tl.logFileName)
    # a signal handler that logs while this thread is in the middle of the rollover
    opens = _past_midnight(monkeypatch, tl, lambda: tl.info("from-signal-handler"))
    finished = _log_in_thread(tl, "after-midnight")
    monkeypatch.undo()
    second = Path(tl.logFileName)
    close_tee_logger(tl)
    assert finished, "logging from inside _rollover deadlocked"
    # one rollover, not a second one nested inside the first
    assert len(opens) == 1
    assert first != second
    old_text, new_text = read_log_text(first), read_log_text(second)
    # the re-entrant record went to the handler that was current at the time
    assert "from-signal-handler" in old_text and "from-signal-handler" not in new_text
    assert "after-midnight" in new_text and "Continued from" in new_text


def test_other_threads_wait_for_a_rollover_in_progress(tmp_path, monkeypatch):
    tl = make_tee_logger(tmp_path)
    first = Path(tl.logFileName)
    others = []

    def start_other_thread():
        other = threading.Thread(target=tl.info, args=("other-thread",))
        other.daemon = True
        other.start()
        other.join(0.2)
        others.append((other, other.is_alive()))

    opens = _past_midnight(monkeypatch, tl, start_other_thread)
    finished = _log_in_thread(tl, "after-midnight")
    (other, waited), = others
    other.join(10)
    other_finished = not other.is_alive()
    monkeypatch.undo()
    second = Path(tl.logFileName)
    close_tee_logger(tl)
    assert finished and other_finished
    assert waited, "another thread logged past a rollover in progress"
    assert len(opens) == 1, "another thread rolled over a second time"
    # in the new day's file, and in it only
    assert read_log_text(second).count("other-thread") == 1
    assert read_log_text(first).count("other-thread") == 0


_MIDNIGHT_SCRIPT = """
import json, os, sys, threading, time
sys.path[:0] = [SRC, TESTS]
import Tee_Logger
from log_utils import close_tee_logger, make_tee_logger, read_log_text

tl = make_tee_logger(ROOT, programName="midnight", in_place_compression=BACKEND, flush_interval=3600)
(handler,) = [h for h in tl.logger.handlers if isinstance(h, Tee_Logger._LogFileHandler)]
first = tl.logFileName
tl.info("before-midnight")
step = {name: threading.Event() for name in ("b_holds", "go_b", "b_checked", "a_in", "go_a")}
real_time, later = time, []


class Clock:  # midnight comes when the test says so; A parks in its switch (6.46: holding its lock)
    def __getattr__(self, name):
        return getattr(real_time, name)

    def time(self):
        who, where = threading.current_thread().name, sys._getframe(1).f_code.co_name
        if who == "A" and where == "_rollover":
            step["a_in"].set()
            step["go_a"].wait(10)
        if who == "B" and where == "_switch_day" and step["go_b"].is_set():
            step["b_checked"].set()
        return real_time.time() + sum(later)


class WatchedLock:  # tells when A asks for the handler lock, which B holds
    def __init__(self, lock):
        self.lock = lock

    def acquire(self, *args):
        if threading.current_thread().name == "A":
            step["a_in"].set()
        return self.lock.acquire(*args)

    def release(self):
        self.lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


class LogsWhileFormatted:  # B logs from inside its own record, with the handler lock held
    def __str__(self):
        if threading.current_thread().name == "B" and not step["b_holds"].is_set():
            step["b_holds"].set()
            step["go_b"].wait(10)
            tl.info("from-inside-a-record")
        return "outer-record"


handler.lock = WatchedLock(handler.lock)
Tee_Logger.time = Clock()
b = threading.Thread(target=tl.info, args=(LogsWhileFormatted(),), name="B", daemon=True)
a = threading.Thread(target=tl.info, args=("first-after-midnight",), name="A", daemon=True)
b.start()
ok = step["b_holds"].wait(10)
later.append(2 * 86400)
a.start()
ok = ok and step["a_in"].wait(10)
step["go_b"].set()
ok = ok and step["b_checked"].wait(10)
step["go_a"].set()
a.join(10)
b.join(10)
result = {"ok": ok, "hung": a.is_alive() or b.is_alive()}
if not result["hung"]:
    second = tl.logFileName
    close_tee_logger(tl)
    result["first"], result["second"] = read_log_text(first), read_log_text(second)
print(json.dumps(result))
sys.stdout.flush()
os._exit(0)  # a hung thread holds the handler lock that the exit flush would wait for
"""


@pytest.mark.parametrize("backend", [None, "gzip"])
def test_logging_from_inside_a_record_at_midnight_while_another_thread_switches_does_not_hang(tmp_path, backend):
    # B holds the handler lock (its record's __str__ logs; a signal handler landing in emit()
    # is the same) and logs the first record after midnight, while A, the first to log after
    # midnight, is already in its switch. 6.46 took a rollover lock first: B waited for it,
    # and A, holding it, for B's handler lock. Run apart, as a hung thread holds a lock.
    import json
    import subprocess

    tests = Path(__file__).resolve().parent
    script = tmp_path / "midnight.py"
    script.write_text(
        f"SRC, TESTS, ROOT, BACKEND = {str(tests.parent / 'src')!r}, {str(tests)!r}, {str(tmp_path)!r}, {backend!r}\n"
        + _MIDNIGHT_SCRIPT, encoding="utf-8")
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()
    result = json.loads(proc.stdout.decode().strip().splitlines()[-1])
    assert result["ok"], proc.stderr.decode()
    assert not result["hung"], "A and B wait for each other"
    assert "Logging error" not in proc.stderr.decode(), proc.stderr.decode()
    old_text, new_text = result["first"], result["second"]
    assert "before-midnight" in old_text and "Continued from" in new_text
    # each record after midnight once, in the new day's file; B's own record went on after the
    # switch B made from inside it
    for msg in ("from-inside-a-record", "outer-record", "first-after-midnight"):
        assert new_text.count(msg) == 1 and msg not in old_text, (msg, old_text, new_text)


def test_print_table_reaches_the_console_in_one_write(tmp_path, monkeypatch):
    tl = make_tee_logger(tmp_path, suppressPrintout=False)
    out = InterruptingStream(lambda: out.write("other thread\n"))
    monkeypatch.setattr(sys, "stdout", out)
    tl.printTable([["name", "value"], ["x", "1"]])
    close_tee_logger(tl)
    assert out.writes[0].startswith("[INFO] name | value\n") and out.writes[0].endswith("\n\n")
    assert out.writes[1:] == ["other thread\n"]


def test_rollover_survives_the_old_log_failing_to_close(tmp_path, monkeypatch, capsys):
    tl = make_tee_logger(tmp_path, in_place_compression="xz", flush_interval=3600)
    tl.info("before-midnight")
    _fill_disk(_compressed_handler(tl))
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    # the old log's final flush fails (say, a full disk) while closing it at midnight
    tl.info("after-midnight")
    monkeypatch.undo()
    second = Path(tl.logFileName)
    handlers = list(tl.logger.handlers)
    close_tee_logger(tl)
    # the switch still happened, rather than leaving the logger with no handler at all
    assert handlers and all(h.baseFilename == str(second) for h in handlers)
    assert "after-midnight" in read_log_text(second)
    assert "No space left on device" in capsys.readouterr().err


class DeadTerminal:
    """A stderr that cannot be written, like a daemon's whose terminal went away."""

    def write(self, data):
        raise OSError(errno.EIO, "Input/output error")

    def flush(self):
        pass

    def isatty(self):
        return False


def test_report_prints_nothing_without_a_stderr(monkeypatch, capsys):
    # fd 2 closed at start (or pythonw): not to stdout, which may be the program's data
    monkeypatch.setattr(sys, "stderr", None)
    Tee_Logger._report("nowhere to say it")
    assert capsys.readouterr().out == ""


def test_diagnose_never_raises(tmp_path, monkeypatch):
    tl = make_tee_logger(tmp_path)
    monkeypatch.setattr(sys, "stderr", DeadTerminal())
    tl._diagnose("nowhere to say it")
    tl._diagnose(OSError("not even a string"), "warning")
    close_tee_logger(tl)


def test_rollover_attaches_the_new_log_when_stderr_is_dead_too(tmp_path, monkeypatch):
    tl = make_tee_logger(tmp_path, in_place_compression="xz", flush_interval=3600)
    tl.info("before-midnight")
    _fill_disk(_compressed_handler(tl))
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    # the old log fails to close, and the report of that has nowhere to go either
    monkeypatch.setattr(sys, "stderr", DeadTerminal())
    tl.info("after-midnight")  # must not raise
    monkeypatch.undo()
    second = Path(tl.logFileName)
    handlers = list(tl.logger.handlers)
    close_tee_logger(tl)
    assert handlers and all(h.baseFilename == str(second) for h in handlers)
    assert "after-midnight" in read_log_text(second)


@pytest.mark.parametrize("backend", [None, "gzip"])
def test_a_failed_rollover_keeps_writing_the_old_log_and_retries_an_hour_later(tmp_path, monkeypatch, capsys, backend):
    tl = make_tee_logger(tmp_path, in_place_compression=backend, flush_interval=3600)
    tl.info("before-midnight")
    first = Path(tl.logFileName)
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]

    def cannot_open():
        raise OSError("simulated: cannot open the new day's file")

    real_open = handler._open
    monkeypatch.setattr(handler, "_open", cannot_open)
    now = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: now)
    tl.info("after-midnight")
    assert "Failed to roll over" in capsys.readouterr().err
    assert Path(tl.logFileName) == first and handler.baseFilename == str(first)
    monkeypatch.setattr(handler, "_open", real_open)
    tl.info("still-before-the-retry")
    assert Path(tl.logFileName) == first
    now += 3601
    tl.info("an-hour-later")
    second = Path(tl.logFileName)
    monkeypatch.undo()
    close_tee_logger(tl)
    assert second != first
    old_text = read_log_text(first)
    assert all(msg in old_text for msg in ("before-midnight", "after-midnight", "still-before-the-retry"))
    assert "an-hour-later" in read_log_text(second) and "an-hour-later" not in old_text


@pytest.mark.parametrize("how", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("where", ["_open", "flush"])
def test_a_ctrl_c_during_the_midnight_switch_leaves_it_to_the_next_record(tmp_path, monkeypatch, how, where):
    # up to 6.58 the logger named the new day's file, which was not there, and wrote the old one until the next midnight
    tl = make_tee_logger(tmp_path, in_place_compression="gzip", flush_interval=3600)
    first, started = tl.logFileName, tl.currentDateTime
    (handler,) = tl.logger.handlers

    def interrupted():
        raise how

    now = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: now)
    with monkeypatch.context() as patch:
        patch.setattr(handler, where, interrupted)
        with pytest.raises(how):
            tl.info("interrupted")
    assert tl.logFileName == handler.baseFilename == first and tl.currentDateTime == started
    tl.info("the next one")
    monkeypatch.undo()
    close_tee_logger(tl)
    assert tl.logFileName == handler.baseFilename != first
    assert "the next one\n" in read_log_text(Path(tl.logFileName))


def test_a_rollover_does_not_wait_for_the_logging_module_lock(tmp_path, monkeypatch):
    # A signal handler that logs while its thread holds logging's own lock (in getLogger,
    # say) waits for a rollover another thread is doing; that rollover must not then
    # wait for logging's lock, or neither ever goes on.
    tl = make_tee_logger(tmp_path, in_place_compression="gzip")
    tl.info("before-midnight")
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    # A dead handler that the garbage collector frees takes logging's lock too (its weakref
    # callback), in whatever thread collects it; keep other tests' leftovers out of this one.
    gc.collect()
    gc.disable()
    try:
        with logging._lock:
            finished = _log_in_thread(tl, "after-midnight", timeout=5)
    finally:
        gc.enable()
    monkeypatch.undo()
    second = Path(tl.logFileName)
    close_tee_logger(tl)
    assert finished, "the rollover waited for logging's module lock"
    assert "after-midnight" in read_log_text(second)


def test_a_rollover_does_not_wait_for_strptimes_lock(tmp_path, monkeypatch):
    # A signal handler that logs the first record after midnight does the switch inside whatever
    # its thread was doing, a strptime call included. strptime holds a lock that is not
    # reentrant while it checks the locale and looks up the format, so a folder scan that also
    # takes it waits for itself: 6.47 hung at the 3 ms days of the stress. Held here by this
    # thread, the logging one is another: it waits, if the scan takes the lock, until this one
    # lets go.
    import _strptime

    lock = getattr(_strptime, "_cache_lock", None)
    if lock is None:  # pragma: no cover - a Python whose strptime has no such lock
        pytest.skip("_strptime has no _cache_lock")
    tl = make_tee_logger(tmp_path)
    tl.info("before-midnight")
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    with lock:
        # a few seconds: the switch takes milliseconds when it works, and only a failing run waits this out
        finished = _log_in_thread(tl, "after-midnight", timeout=5)
    monkeypatch.undo()
    second = Path(tl.logFileName)
    close_tee_logger(tl)
    assert finished, "the rollover waited for strptime's lock"
    assert "after-midnight" in read_log_text(second)


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="needs SIGUSR1")
@pytest.mark.parametrize("binary_mode", [True, False])
def test_a_signal_handler_logging_during_a_plain_logs_write_keeps_its_record(tmp_path, monkeypatch, binary_mode):
    # 6.47 wrote a plain log through a BufferedWriter, and 6.48 a text-mode one through a text
    # layer: a signal handler that logged while the main thread was inside its write met
    # "reentrant call", and its record was lost. Both are one raw write since 6.49; the signal
    # is sent from inside it, the window the real one lands in.
    import types

    armed, sent, opens = [], [], []

    class SignalingFileIO(io.FileIO):
        def write(self, data):
            if armed and not sent:
                sent.append(True)
                os.kill(os.getpid(), signal.SIGUSR1)  # the handler runs before this write returns
            return super().write(data)

    def open_(fd, *args, **kwargs):
        opens.append((args, kwargs))
        return SignalingFileIO(fd, "w")  # the fd is already O_APPEND; "w" on an fd truncates nothing

    errors = io.StringIO()
    monkeypatch.setattr(logging, "raiseExceptions", True)
    monkeypatch.setattr(sys, "stderr", errors)
    monkeypatch.setattr(Tee_Logger, "io", types.SimpleNamespace(open=open_))  # (the module's io.open opens the log)
    tl = make_tee_logger(tmp_path, binary_mode=binary_mode)
    monkeypatch.setattr(Tee_Logger, "io", io)
    path = tl.logFileName
    old = signal.signal(signal.SIGUSR1, lambda signum, frame: tl.info("from-signal-handler"))
    armed.append(True)
    try:
        tl.info("main-thread")
    finally:
        del armed[:]  # a write held back in a buffer sends no signal once the handler is gone
        signal.signal(signal.SIGUSR1, old)
    close_tee_logger(tl)
    text = read_log_text(path)
    # a raw file, in text mode too: 6.47's buffer and 6.48's text layer met the "reentrant call"
    assert opens and all(o == (("ab", 0), {}) for o in opens), opens
    assert sent, "the record was not written inside the log call"
    assert not errors.getvalue(), errors.getvalue()
    for msg in ("main-thread", "from-signal-handler"):
        assert text.count(msg) == 1, text
    assert sorted(line.rsplit("] ", 1)[1] for line in text.splitlines()[1:]) == ["from-signal-handler", "main-thread"], text


class ShortWrites:
    """Wraps a plain log's file; each write puts only its first ``size`` bytes on disk, as write() does when the disk fills up partway through."""

    def __init__(self, real, size=5, interrupt=None):
        self.real = real
        self.size = size
        self.interrupt = interrupt  # run once, right after the first write: where a signal handler could run

    def write(self, data):
        written = self.real.write(data[: self.size])
        interrupt, self.interrupt = self.interrupt, None
        if interrupt is not None:
            interrupt()
        return written

    def __getattr__(self, name):
        return getattr(self.real, name)


def _record_messages(text):
    """The message of each line after the Starting line; a line that is not one whole record fails."""
    import re

    lines = text.splitlines()[1:]
    found = [re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} \[\w+\s*\] \[[^\]]*\] (.*)", line) for line in lines]
    assert all(found), lines
    return [match.group(1) for match in found]


@pytest.mark.parametrize("binary_mode", [True, False])
def test_a_plain_log_cuts_back_a_short_write(tmp_path, binary_mode):
    # unbuffered, a write can take fewer bytes than it is given (a full disk): the partial line
    # is cut back, so the next record does not start in the middle of it (written on, the rest is
    # refused by a full disk, and the next record is glued to the half line)
    tl = make_tee_logger(tmp_path, binary_mode=binary_mode)
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    errors = _record_errors(handler)
    tl.info("before the disk filled up")
    real = handler.stream
    handler.stream = ShortWrites(real)
    tl.info("lost to the full disk")
    handler.stream = real
    tl.info("after space was freed")
    close_tee_logger(tl)
    assert len(errors) == 1 and "wrote 5 of" in str(errors[0][1]), errors
    assert "the disk may be full" in str(errors[0][1]), errors  # the kernel reports no ENOSPC after the cut
    assert _record_messages(read_log_text(tl.logFileName)) == ["before the disk filled up", "after space was freed"]


def test_a_short_write_is_cut_in_the_file_it_went_to_not_the_new_days(tmp_path, monkeypatch):
    # a signal handler that logs the first record after midnight switches the handler to the new
    # day's file inside the write; the cut must then not trim the new file by the bytes of the old one
    tl = make_tee_logger(tmp_path)
    (handler,) = [h for h in tl.logger.handlers if isinstance(h, logging.FileHandler)]
    errors = _record_errors(handler)
    tl.info("before-midnight")
    first = Path(tl.logFileName)
    later = time.time() + 2 * 86400

    def after_midnight():
        monkeypatch.setattr(time, "time", lambda: later)
        tl.info("after-midnight")

    real = handler.stream
    handler.stream = ShortWrites(real, interrupt=after_midnight)
    tl.info("during-write")
    tl.info("next-record")
    monkeypatch.undo()
    second = Path(tl.logFileName)
    close_tee_logger(tl)
    assert second != first
    assert errors  # the interrupted record is reported lost
    text = read_log_text(second)
    assert "Continued from" in text.splitlines()[0]  # _record_messages skips a file's first line
    assert _record_messages(text) == ["after-midnight", "next-record"]  # every line whole
    assert "before-midnight" in read_log_text(first)


_FSIZE_SCRIPT = """
import os, resource, signal, sys
sys.path[:0] = [SRC, TESTS]
from log_utils import close_tee_logger, make_tee_logger

signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # a write past the limit then fails instead of killing us
tl = make_tee_logger(ROOT, binary_mode=BINARY)
tl.info("before")
size = os.path.getsize(tl.logFileName)
soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
resource.setrlimit(resource.RLIMIT_FSIZE, (size + 40, hard))  # the next record gets 40 bytes of its 100+
tl.info("x" * 100)
tl.info("y" * 100)
resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
tl.info("after")
close_tee_logger(tl)
sys.stdout.write(open(tl.logFileName, encoding="utf-8").read())
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a write past RLIMIT_FSIZE is short on Linux")
@pytest.mark.parametrize("binary_mode", [True, False])
def test_a_real_short_write_leaves_whole_lines(tmp_path, binary_mode):
    # the kernel's own short write, on a regular file: a size limit stops a write partway. Run
    # apart, as the limit applies to the whole process. 6.48 still wrote a text-mode log through a
    # buffered writer, which kept both records and wrote them once the limit lifted (`[Errno 27] File too
    # large` at each flush).
    import re
    import subprocess

    tests = Path(__file__).resolve().parent
    script = tmp_path / "fsize.py"
    script.write_text(
        f"SRC, TESTS, ROOT, BINARY = {str(tests.parent / 'src')!r}, {str(tests)!r}, {str(tmp_path)!r}, {binary_mode!r}\n"
        + _FSIZE_SCRIPT, encoding="utf-8")
    proc = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()
    # one logging error per record, each saying what the cause may be (the kernel reports no ENOSPC
    # after the cut); a traceback quotes the source line of the raise too, so match the error's own line
    errors = re.findall(r"^OSError: wrote 40 of \d+ bytes \(the disk may be full\)$", proc.stderr.decode(), re.M)
    assert len(errors) == 2, proc.stderr.decode()
    assert _record_messages(proc.stdout.decode()) == ["before", "after"], proc.stdout.decode()


@pytest.mark.parametrize("child", ["", ".worker"])
def test_a_record_through_the_stdlib_logger_switches_to_the_new_days_file(tmp_path, monkeypatch, child):
    # 6.47 checked the day only in teeLogger's own calls: a program that logged through the
    # stdlib logger (programName or a child of it) kept writing yesterday's file
    tl = make_tee_logger(tmp_path)
    first = tl.logFileName
    tl.info("before-midnight")
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    logging.getLogger(tl.name + child).warning("after-midnight", extra={"callerFileLocation": "x"})
    monkeypatch.undo()
    second = tl.logFileName
    close_tee_logger(tl)
    assert second != first
    assert "after-midnight" not in read_log_text(first)
    text = read_log_text(second)
    assert text.count("after-midnight") == 1 and text.count("Continued from") == 1, text


@pytest.mark.parametrize("how", ["teeLogger", "stdlib"])
def test_the_continued_from_line_names_this_module_as_its_caller(tmp_path, monkeypatch, how):
    # the line is the module's own, whichever record made the switch: 6.47 gave it the caller of
    # the teeLogger call that switched
    import re

    tl = make_tee_logger(tmp_path)
    later = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    if how == "teeLogger":
        tl.info("after-midnight")
    else:
        logging.getLogger(tl.name + ".worker").info("after-midnight")
    monkeypatch.undo()
    second = tl.logFileName
    close_tee_logger(tl)
    (line,) = [l for l in read_log_text(second).splitlines() if "Continued from" in l]
    assert re.search(r"\[Tee_Logger:\d+ *\] Continued from", line), line


def test_the_continued_from_line_carries_its_caller_for_a_handler_attached_before_ours(tmp_path, monkeypatch):
    # the log file handler's filter fills the caller field of a stdlib record, and a handler added to
    # the logger before ours runs ahead of it: the line brings the field itself, as every record of ours does
    import re

    name = unique_name()
    early = logging.StreamHandler(io.StringIO())
    early.setFormatter(logging.Formatter("[%(callerFileLocation)s] %(message)s"))
    errors = _record_errors(early)
    logging.getLogger(name).addHandler(early)
    try:
        tl = make_tee_logger(tmp_path, program_name=name)
        later = time.time() + 2 * 86400
        monkeypatch.setattr(time, "time", lambda: later)
        tl.info("after-midnight")
        monkeypatch.undo()
        close_tee_logger(tl)
    finally:
        logging.getLogger(name).removeHandler(early)
    assert not errors, errors
    (line,) = [l for l in early.stream.getvalue().splitlines() if "Continued from" in l]
    assert re.fullmatch(r"\[Tee_Logger:\d+ *\] Continued from .*", line), line


def test_a_record_through_the_stdlib_logger_is_written_with_its_caller(tmp_path):
    # 6.47's format needed teeLogger's own caller field: a stdlib record without it was dropped
    # with a logging error
    tl = make_tee_logger(tmp_path)
    logging.getLogger(tl.name + ".worker").warning("from-the-stdlib-logger")
    close_tee_logger(tl)
    (line,) = [l for l in read_log_text(tl.logFileName).splitlines() if "from-the-stdlib-logger" in l]
    assert "[test_thread_safety" in line or "[TestTS" in line, line


def test_a_stdlib_record_is_written_with_its_caller_on_the_stderr_fallback(tmp_path, monkeypatch, capsys):
    # no log file at all, so the records go to stderr: a stdlib record without teeLogger's caller
    # field was still dropped there (the format needs the field)
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("")
    monkeypatch.setattr(Tee_Logger.tempfile, "gettempdir", lambda: str(blocker / "tmp"))
    tl = make_tee_logger(tmp_path, systemLogFileDir=str(blocker / "logs"))
    monkeypatch.undo()
    (handler,) = tl.logger.handlers
    assert not isinstance(handler, logging.FileHandler)
    capsys.readouterr()
    logging.getLogger(tl.name + ".worker").warning("from-the-stdlib-logger")
    err = capsys.readouterr().err
    close_tee_logger(tl)
    assert "Logging error" not in err, err
    (line,) = [l for l in err.splitlines() if "from-the-stdlib-logger" in l]
    assert "[test_thread_safety" in line or "[TestTS" in line, line
