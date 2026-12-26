import logging
import re
from pathlib import Path

import pytest

from Tee_Logger import bcolors, printWithColor
from log_utils import find_log_files, read_log_text


@pytest.mark.parametrize(
    "method,msg,level_token",
    [
        ("info", "m-info", "INFO"),
        ("error", "m-error", "ERROR"),
        ("ok", "m-ok", "INFO"),
        ("debug", "m-debug", "DEBUG"),
        ("warning", "m-warning", "WARNING"),
        ("critical", "m-critical", "CRITICAL"),
    ],
)
def test_file_only_methods(tee_factory, tmp_path, capsys, method, msg, level_token):
    tl = tee_factory(programName="api_file", suppressPrintout=False)
    getattr(tl, method)(msg)
    captured = capsys.readouterr()
    assert msg not in captured.out
    content = read_log_text(find_log_files(tmp_path / "api_file_log")[-1])
    line = [ln for ln in content.splitlines() if msg in ln][-1]
    assert "[" + level_token in line


@pytest.mark.parametrize(
    "method,msg",
    [
        ("teeprint", "t-print"),
        ("teeerror", "t-error"),
        ("teeok", "t-ok"),
        ("teedebug", "t-debug"),
        ("teewarning", "t-warning"),
        ("teecritical", "t-critical"),
    ],
)
def test_tee_methods_hit_stdout_and_file(tee_factory, tmp_path, capsys, method, msg):
    tl = tee_factory(programName="api_tee", suppressPrintout=False, disable_colors=True)
    getattr(tl, method)(msg)
    captured = capsys.readouterr()
    assert msg in captured.out
    content = read_log_text(find_log_files(tmp_path / "api_tee_log")[-1])
    assert msg in content


def test_log_and_teelog_levels(tee_factory, tmp_path, capsys):
    tl = tee_factory(programName="api_levels", suppressPrintout=False, disable_colors=True)
    tl.log("plain-warn", "warning")
    tl.teelog("tee-warn", "warning")
    captured = capsys.readouterr()
    assert "plain-warn" not in captured.out
    assert "tee-warn" in captured.out
    content = read_log_text(find_log_files(tmp_path / "api_levels_log")[-1])
    assert "plain-warn" in content and "tee-warn" in content


@pytest.mark.parametrize("level, token, label, color", [
    ("ERROR", "ERROR   ", "ERROR", "error"), ("Error", "ERROR   ", "ERROR", "error"), (logging.ERROR, "ERROR   ", "ERROR", "error"),
    ("warn", "WARNING ", "WARN", "warning"), ("WARN", "WARNING ", "WARN", "warning"), (30, "WARNING ", "WARNING", "warning"),
    ("fatal", "CRITICAL", "FATAL", "critical"), (50, "CRITICAL", "CRITICAL", "critical"), ("DEBUG", "DEBUG   ", "DEBUG", "debug"),
    (35, "Level 35", "LEVEL 35", "warning"), ("OK", "INFO    ", "OK", "OKGREEN"),
    ("tl_notice", "TL_NOTICE", "TL_NOTICE", "info"), ("Tl_Mixed", "Tl_Mixed", "TL_MIXED", "warning"),  # registered below
    # nothing that is known: INFO, as ever; and no number is below what the logger writes
    ("loud", "INFO    ", "LOUD", "info"), (None, "INFO    ", "NONE", "info"), (0, "INFO    ", "NOTSET", "info"),
    ("notset", "INFO    ", "NOTSET", "info"), (5, "DEBUG   ", "LEVEL 5", "info"),
], ids=repr)
def test_a_level_is_a_name_in_any_case_or_a_number(tee_factory, tmp_path, capsys, level, token, label, color):
    # up to 6.58 only the names in lower case were levels: any other was INFO in the file, and a number ended in an AttributeError
    logging.addLevelName(25, "TL_NOTICE")
    logging.addLevelName(36, "Tl_Mixed")
    tl = tee_factory(programName="api_any", suppressPrintout=False)
    tl.log("to the file", level)
    tl.teelog("to both", level)
    assert capsys.readouterr().out == f"[{label}] to both\n"
    printWithColor("x", level, disable_colors=False)
    assert capsys.readouterr().out == f"{getattr(bcolors, color)}x{bcolors.ENDC}\n"
    lines = read_log_text(Path(tl.logFileName)).splitlines()[-2:]
    assert [line.split(" ", 2)[2].split("]")[0] for line in lines] == ["[" + token] * 2, lines


@pytest.mark.parametrize("level", ["ERROR", "warn", 40, 35])
def test_an_error_by_any_of_its_names_is_written_at_once_in_a_compressed_log(tee_factory, tmp_path, level):
    tl = tee_factory(programName="api_at_once", in_place_compression="gzip", flush_interval=3600)
    tl.log("waits for nothing", level)
    assert "waits for nothing\n" in read_log_text(Path(tl.logFileName))


def test_a_broken_console_does_not_lose_the_file_record(tee_factory, tmp_path, monkeypatch):
    # e.g. `prog | head -1` once head has exited
    import sys

    class BrokenPipe:
        def write(self, data):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            pass

        def isatty(self):
            return False

    tl = tee_factory(programName="api_broken", suppressPrintout=False, disable_colors=True)
    monkeypatch.setattr(sys, "stdout", BrokenPipe())
    with pytest.raises(BrokenPipeError):
        tl.teeprint("still in the file")
    monkeypatch.undo()
    assert "still in the file" in read_log_text(find_log_files(tmp_path / "api_broken_log")[-1])


def test_print_table(tee_factory, tmp_path):
    tl = tee_factory(programName="api_table")
    tl.printTable([["h1", "h2"], ["a", "b"]])
    content = read_log_text(find_log_files(tmp_path / "api_table_log")[-1])
    assert "a" in content and "b" in content


def test_log_line_shape(tee_factory, tmp_path):
    tl = tee_factory(programName="api_shape")
    tl.info("shape-msg")
    content = read_log_text(find_log_files(tmp_path / "api_shape_log")[-1])
    line = [ln for ln in content.splitlines() if "shape-msg" in ln][-1]
    assert re.search(r"\[\w+\s*\]", line)
    assert "shape-msg" in line


@pytest.mark.parametrize("method", ["exception", "teeexception"])
def test_exception_logs_traceback_to_file(tee_factory, tmp_path, capsys, method):
    tl = tee_factory(programName="api_exc", suppressPrintout=False, disable_colors=True)
    try:
        raise ValueError("bad value 42")
    except ValueError:
        getattr(tl, method)("while parsing")
    out = capsys.readouterr().out
    content = read_log_text(find_log_files(tmp_path / "api_exc_log")[-1])
    assert "[ERROR" in content
    assert "while parsing" in content
    assert "Traceback (most recent call last)" in content
    assert "ValueError: bad value 42" in content
    if method == "teeexception":
        assert "while parsing" in out and "ValueError: bad value 42" in out
        assert "Traceback" not in out
    else:
        assert out == ""
