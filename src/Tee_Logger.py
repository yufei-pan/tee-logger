#!/usr/bin/env python3
"""Tee output to stdout and a dated log file with optional compression.

``teeLogger`` wraps Python's ``logging`` module to write timestamped log files
under ``{programName}_log/YYYY-MM-DD/``, optionally mirror messages to the
console with ANSI colors, and maintain old logs via compression and deletion.

Quick start::

    from Tee_Logger import teeLogger

    tl = teeLogger(systemLogFileDir='.', programName='MyApp')
    tl.info('file only')
    tl.teeprint('stdout and file')

Run doctests::

    python -m doctest src/Tee_Logger.py -v
    python src/Tee_Logger.py --test
    python src/Tee_Logger.py -V

See Also:
    README.md for installation, log layout, and maintenance policy.
"""
import collections
import contextlib
import datetime
import errno
import os
import logging
import inspect
import re
import base64
import math
import functools
import importlib
import io
import shutil
import stat
import tarfile
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import weakref

version = '6.59'
__version__ = version

__author__ = 'Yufei Pan (pan@zopyr.us)'

_TEE_LOGGER_FILE = os.path.abspath(__file__)


class bcolors:
    """ANSI escape codes for colored terminal output."""

    HEADER = '\033[95m'
    OKBLUE = '\033[94m'
    OKCYAN = '\033[96m'
    OKGREEN = '\033[92m'
    warning = '\033[93m'
    critical = '\033[91m'
    error = '\033[91m'
    info = '\033[0m'
    debug = '\033[0m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'

_LEVEL_COLORS = {
    'info': bcolors.info,
    'debug': bcolors.debug,
    'warning': bcolors.warning,
    'error': bcolors.error,
    'critical': bcolors.critical,
    'ok': bcolors.OKGREEN,
    'okgreen': bcolors.OKGREEN,
    'okblue': bcolors.OKBLUE,
    'okcyan': bcolors.OKCYAN,
}

# teeLogger's own methods log at these, so a record's level is looked up here first
_LOG_LEVELS = {
    'debug': logging.DEBUG,
    'info': logging.INFO,
    'warning': logging.WARNING,
    'error': logging.ERROR,
    'critical': logging.CRITICAL,
}

def _level_number(level):
    """Return the number of ``level``: a number, or a name that ``logging`` knows, in any case. Anything else is INFO.

    A number from 1 to 9 is taken as DEBUG, as teeLogger's logger writes nothing below that.

    Examples:
        >>> [logging.getLevelName(_level_number(level)) for level in ('ERROR', 'warn', logging.ERROR, 5, 'loud')]
        ['ERROR', 'WARNING', 'ERROR', 'DEBUG', 'INFO']
    """
    number = level if isinstance(level, int) else logging.getLevelName(str(level).strip())
    if not isinstance(number, int):  # logging's own names are in capitals; one that a program made is as it made it
        number = logging.getLevelName(str(level).strip().upper())
    return max(number, logging.DEBUG) if isinstance(number, int) and number > 0 else logging.INFO

@functools.lru_cache(maxsize=128)
def abbreviate_filename(filename,lineNumber, target_length=15):
    """Return a fixed-width ``filename:line`` label for log records.

    Long module names and line numbers are shortened to fit ``target_length``
    characters using camel-case abbreviation, hex, base64, or scientific
    notation as needed.

    Args:
        filename: Source file name (extension is stripped).
        lineNumber: Line number in that file.
        target_length: Total width of the returned label.

    Returns:
        A left-padded string of length ``target_length``.

    Examples:
        >>> abbreviate_filename('my_long_module_name.py', 42)
        'MyLongMN:42    '
        >>> abbreviate_filename('Tee_Logger.py', 357, 15)
        'Tee_Logger:357 '
    """
    # Remove all extensions from the filename
    filename = re.sub(r'\.[^.]*$', '', filename)
    def abbreviate_last_word(name):
        # Split the filename into parts by delimiters and camel case
        parts = re.split(r'([A-Z][a-z]*|[_\- ])', name)
        # Filter out empty parts and captialize the first letter of each part
        parts = [part.capitalize()  for part in parts if part and part not in '_- ']
        # Find the last word that can still be shortened; numbers are kept since they
        # usually tell sibling scripts apart (worker_1 / worker_2)
        for i in range(len(parts) - 1, -1, -1):
            if len(parts[i]) > 1 and parts[i].isalnum() and not parts[i].isupper() and not parts[i].isdigit():
                parts[i] = parts[i][0].upper()
                return ''.join(parts)
        # If no word can be shortened, we remove the last part (unless it is the only one)
        if len(parts) > 1:
            return ''.join(parts[:-1])
        return name
    def shorten_line_number(lineNumber,target_length=5):
        if len(str(lineNumber)) <= target_length:
            return str(lineNumber)
        # we will try to use hex number to represent the line number first
        newLineNumber = hex(lineNumber)
        if len(newLineNumber) <= target_length:
            return newLineNumber
        newLineNumber = newLineNumber[1:] # remove the 0
        if len(newLineNumber) <= target_length:
            return newLineNumber
        newLineNumber = int_to_base64(lineNumber)
        if len(newLineNumber) <= target_length:
            return newLineNumber
        # if all else fails, we will use scientific notation
        # find the exponent
        exp = math.floor(math.log10(lineNumber))
        # produce the scientific notation with highest precision available for the target length
        availble_mantissa_length = target_length - 4 - len(str(exp))
        if availble_mantissa_length >= 0:
            return f'{lineNumber:.{availble_mantissa_length}e}'
        else:
            # return the exponent with the maximum availble length
            return f'e{exp}'[:target_length]
    def int_to_base64(n):
        # Determine the number of bytes needed to represent the integer
        num_bytes = (n.bit_length() + 7) // 8
        # Convert the integer to bytes
        byte_array = n.to_bytes(num_bytes, byteorder='big')
        # Encode the bytes using base64
        b64_encoded = base64.b64encode(byte_array)
        # Convert the base64 bytes to a string and return it
        return b64_encoded.decode('ascii')
    # if the lineNumber length is greater than half of the max_length, we shorten the line number as well
    lineNumberStr = shorten_line_number(int(lineNumber), target_length=target_length//2)
    fileNameMaxLen = target_length - len(lineNumberStr) - 1
    # Continue abbreviating until the filename is under the max length
    while len(filename) > fileNameMaxLen:
        abbreviated = abbreviate_last_word(filename)
        if len(abbreviated) >= len(filename):
            # no further progress possible, fall back to truncation
            break
        filename = abbreviated
    # Truncate the filename if it is still too long
    filename = filename[:fileNameMaxLen]
    lineNumberStr = shorten_line_number(int(lineNumber), target_length=target_length - len(filename) -1)
    strOut = f"{filename}:{lineNumberStr}".ljust(target_length)
    return strOut

def _stream_is_tty(stream):
    try:
        return stream.isatty()
    except Exception:
        return False

def printWithColor(msg, level = 'info',disable_colors=..., file=None):
    """Print ``msg`` to ``file`` (default stdout) using ANSI colors for ``level``.

    When colors are disabled, output is plain text prefixed with ``[LEVEL]``.

    Args:
        msg: Text to print.
        level: What the color is for, in any case (``info``, ``debug``, ``warning``, ``error``,
            ``critical``, ``ok``/``okgreen``, ``okblue``, ``okcyan``), or any level of ``logging``,
            as a name or a number.
        disable_colors: If True, omit ANSI escape sequences. The default
            (``...``) disables colors when ``file`` is not a terminal.
        file: Stream to write to. Defaults to the current ``sys.stdout``.

    Examples:
        >>> import io, contextlib
        >>> buf = io.StringIO()
        >>> with contextlib.redirect_stdout(buf):
        ...     printWithColor('hello', 'warning', disable_colors=True)
        >>> buf.getvalue()
        '[WARNING] hello\\n'
    """
    if file is None:
        file = sys.stdout
        if file is None:  # no console (pythonw); print() would do nothing either
            return
    if disable_colors is ...:
        disable_colors = not _stream_is_tty(file)
    if disable_colors:
        name = logging.getLevelName(level) if isinstance(level, int) else str(level)
        line = f'[{name.upper()}] {msg}\n'
    else:
        color = _LEVEL_COLORS.get(str(level).lower())
        if color is None:
            number = _level_number(level)
            color = bcolors.error if number >= logging.ERROR else bcolors.warning if number >= logging.WARNING else bcolors.info
        line = f'{color}{msg}{bcolors.ENDC}\n'
    # The newline goes in with the text, so print() writes the whole line in one write()
    # (then its empty end) and another thread's output cannot land inside it. No lock: a
    # signal handler that logs runs on the main thread, possibly while it is in here.
    print(line, end='', file=file)

def _report(msg, level='error', disable_colors=...):
    """Report a problem with the logger itself on stderr, even when printout is suppressed.

    Best effort: it never raises. A report is made when something else has already
    gone wrong, often to a stderr that is itself broken (EIO from a vanished
    terminal, EPIPE); raising from here would abort what the caller is recovering.
    """
    if sys.stderr is None:  # fd 2 closed at start, or pythonw; printWithColor would pick stdout
        return
    try:
        printWithColor(msg, level, disable_colors=disable_colors, file=sys.stderr)
    except Exception:
        pass

_ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')

def _union_keys(dicts):
    """Return the keys of all ``dicts`` in first-seen order."""
    keys = []
    seen = set()
    for item in dicts:
        for key in item:
            if key not in seen:
                seen.add(key)
                keys.append(key)
    return keys

def pretty_format_table(data, delimiter = '\t',header = None):
    """Format rows as an aligned text table.

    ``data`` may be a list of rows, a list of dicts, a dict of lists, a nested
    dict, or a delimiter-separated string. When ``header`` is omitted, the first
    row of ``data`` is treated as the header.

    Args:
        data: Table contents in a supported shape.
        delimiter: Field delimiter when ``data`` is a string.
        header: Optional header row (string or list of column names).

    Returns:
        Formatted table string with trailing newline, or ``''`` if ``data`` is empty.

    Examples:
        >>> table = pretty_format_table([['name', 'value'], ['x', '1']])
        >>> table.splitlines()[0]
        'name | value'
        >>> table.splitlines()[-1].startswith('x')
        True
        >>> pretty_format_table([])
        ''
    """
    if not data:
        return ''
    if isinstance(data, str):
        data = data.strip('\n').split('\n')
        data = [line.split(delimiter) for line in data]
    elif isinstance(data, dict):
        first = next(iter(data.values()))
        if isinstance(first, dict):
            # flatten the 2D dict to a list of lists, aligning values by key
            keys = _union_keys(data.values())
            data = [['key'] + keys] + [[key] + [value.get(k, '') for k in keys] for key, value in data.items()]
        else:
            # it is a dict of lists
            data = [[key] + list(value) for key, value in data.items()]
    elif not isinstance(data, list):
        data = list(data)
    # format the list into 2d list of list of strings
    if isinstance(data[0], dict):
        keys = _union_keys(data)
        data = [keys] + [[item.get(k, '') for k in keys] for item in data]
    data = [[str(item) for item in row] for row in data]
    if header:
        if isinstance(header, str):
            header = header.split(delimiter)
        header = [str(col) for col in header]
        rows = data
    else:
        header = data[0]
        rows = data[1:]
    # pad the header and every row to the widest of them
    num_cols = max([len(header)] + [len(row) for row in rows])
    header = header + [''] * (num_cols - len(header))
    rows = [row + [''] * (num_cols - len(row)) for row in rows]
    def width_of(cell):  # on the screen, where an ansi escape sequence takes no room
        return len(_ANSI_ESCAPE_RE.sub('', cell)) if '\x1b' in cell else len(cell)
    col_widths = [max(width_of(row[c]) for row in [header] + rows) for c in range(num_cols)]
    row_format = ' | '.join('{{:<{}}}'.format(width) for width in col_widths)
    divider = '-+-'.join('-' * width for width in col_widths)
    def padded(row):
        line = row_format.format(*row)
        if '\x1b' in line:  # format() has counted the characters of a color too
            line = ' | '.join(cell + ' ' * (width - width_of(cell)) for cell, width in zip(row, col_widths))
        return line
    # an empty row is printed as a divider
    outTable = [padded(header), divider] + [padded(row) if any(row) else divider for row in rows]
    return '\n'.join(outTable) + '\n'


def _is_tee_logger_frame(frame):
    try:
        return os.path.abspath(frame.f_code.co_filename) == _TEE_LOGGER_FILE
    except Exception:
        return False

def getCallerInfo(i=-1):
    """Return ``(filename, lineno)`` for a stack frame.

    When ``i`` is negative (default ``-1``), skip frames inside this module
    and return the first external caller — typically user code or a user
    wrapper that invoked a ``teeLogger`` method. Non-negative ``i`` selects an
    explicit frame offset from ``getCallerInfo`` itself (advanced use).

    Args:
        i: Stack index, or ``-1`` for automatic caller resolution.

    Returns:
        Tuple of base file name and line number. On failure, ``('TLError ...', 0)``.
    """
    frame = None
    try:
        if i < 0:
            frame = inspect.currentframe()
            if frame is not None:
                frame = frame.f_back
            while frame and _is_tee_logger_frame(frame):
                frame = frame.f_back
        else:
            frame = inspect.currentframe()
            for _ in range(i):
                if frame is None or frame.f_back is None:
                    break
                frame = frame.f_back
        if frame is None:
            return 'unknown', 0
        filename = os.path.basename(frame.f_code.co_filename)
        lineno = frame.f_lineno
    except Exception as e:
        filename = f'TLError {e}'
        lineno = 0
    finally:
        if frame is not None:
            del frame
    return filename, lineno

# A log folder or archive is "in progress" for this long before another process may take it over
_STALE_SECONDS = 24 * 3600
# Entries cleanup manages under {programName}_log/: day-folders, their archives, and the
# claims compress_folder leaves while it works (see compress_folder). ASCII digits only: \d would
# match any Unicode digit, int() reads those too, and a folder named so would be dated and deleted
_LOG_DIR_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})(\.tar\.xz|\.compressing-\d+|\.deleting-\d+)?$', re.ASCII)

def _log_dir_date_key(dirName):
    """Extract ``YYYY-MM-DD`` key from a log directory name.

    Examples:
        >>> _log_dir_date_key('2020-01-01')
        '2020-01-01'
        >>> _log_dir_date_key('2020-01-01.tar.xz')
        '2020-01-01'
        >>> _log_dir_date_key('2020-01-01.compressing-4242')
        '2020-01-01'
        >>> _log_dir_date_key('2020-01-01.txt')
        '2020-01-01.txt'
    """
    match = _LOG_DIR_RE.match(dirName)
    return match.group(1) if match else dirName

def _next_midnight(now):
    """Return the timestamp of the first local midnight after ``now``, or of the day's first moment where a clock change skips midnight."""
    tomorrow = datetime.date.fromtimestamp(now) + datetime.timedelta(days=1)
    midnight = time.mktime(tomorrow.timetuple())
    # for a midnight that is skipped or comes twice, some C libraries (musl, as in Alpine) answer with a moment of the day before
    while midnight <= now or datetime.date.fromtimestamp(midnight) < tomorrow:
        midnight += 3600
    return midnight

def _recently_written(path, now):
    """Return True if any file under ``path`` was modified within the last day."""
    if os.path.islink(path) or not os.path.isdir(path):  # (a link can lead to a whole disk)
        try:
            return now - os.path.getmtime(path) < _STALE_SECONDS
        except FileNotFoundError:  # another program's cleanup has just taken the day away
            return False
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                if now - os.path.getmtime(os.path.join(root, name)) < _STALE_SECONDS:
                    return True
            except OSError:
                pass
    return False

def _make_log_dirs(path, mode):
    """``os.makedirs(path, exist_ok=True)`` with ``mode``, less the umask, for every folder it makes.

    ``makedirs`` gives its ``mode`` to the last folder alone (from Python 3.7; ``parent_mode`` is new in 3.15).
    """
    parent = os.path.dirname(path)
    # a root (a Windows drive that is not there) is its own parent; a link to nowhere is left to makedirs to report
    if parent != path and not os.path.lexists(parent):
        _make_log_dirs(parent, mode)
    os.makedirs(path, mode, exist_ok=True)

def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass

def _remove_path(path):
    """Delete a file or directory tree; a path that is already gone is fine."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
    except FileNotFoundError:
        pass

def _is_regular(fd):
    """Whether ``fd`` is a regular file; if so its reads and writes wait from now on, as O_NONBLOCK is for its open alone.

    Lustre heeds that flag on a regular file too: a write fails while another program has a group lock on it (``lfs migrate``).
    """
    regular = stat.S_ISREG(os.fstat(fd).st_mode)
    if regular and hasattr(os, 'O_NONBLOCK'):  # (not on Windows)
        os.set_blocking(fd, True)
    return regular

# Windows looks no name up in a folder that is held open: there a name is looked up by the folder's path
_HOLDS_FOLDERS = ({os.open, os.mkdir, os.rename, os.rmdir, os.stat, os.readlink} <= os.supports_dir_fd
                  and os.listdir in os.supports_fd)

class _Folder:
    """A folder held open: each name is looked up in this very folder, wherever its path leads by now, and no link is followed.

    Whoever can write in a log folder, or in a folder in it, can put a link in the place of anything there at any
    moment, so a check of a path holds for that moment only. What works in open folders needs none.
    """
    def __init__(self, name, within=None):
        """``name`` is one in the ``_Folder`` ``within``, or else a path, which is followed: the log folder may be a link."""
        self.name, self.fd = os.path.join(within.name, name) if within else name, None  # (tarfile asks for both, as of a file)
        if _HOLDS_FOLDERS:
            self.fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | (os.O_NOFOLLOW if within else 0), dir_fd=within.fd if within else None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)

    def fileno(self):
        return self.fd

    def at(self, name):
        """``name`` as an ``os`` call takes it beside ``dir_fd=self.fd``."""
        return os.path.join(self.name, name) if self.fd is None else name

    def names(self):
        return sorted(os.listdir(self.name if self.fd is None else self.fd))

    def open(self, name, how, mode=0o666):
        """Open a file: ``how`` is ``'rb'``, or ``'xb+'`` for one made here, never one that is there."""
        flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)  # (a pipe put in a log's place does not block)
        file = io.open(self.at(name), how, opener=lambda path, more: os.open(path, more | flags, mode, dir_fd=self.fd))
        _is_regular(file.fileno())
        return file

    def move(self, name, to, newName):
        os.replace(self.at(name), to.at(newName), src_dir_fd=self.fd, dst_dir_fd=to.fd)

    def place(self, name, to, newName):
        """Give the file ``name`` the name ``newName`` in ``to``. One there with other content is never replaced: it raises then.

        ``name`` may stay as a second name: the caller removes this folder.
        """
        try:  # fails where the name is taken, at that very moment too; ``move()`` would take it from the other file
            os.link(self.at(name), to.at(newName), src_dir_fd=self.fd, dst_dir_fd=to.fd, follow_symlinks=False)
            return
        except FileExistsError:
            pass
        except Exception:  # no hard links here (FAT, some network file systems): only another program at this very moment is not seen
            if newName not in to.names():
                self.move(name, to, newName)
                return
        with self.open(name, 'rb') as ours, to.open(newName, 'rb') as there:
            one = other = b'-'
            while one and one == other:
                one, other = ours.read(1 << 20), there.read(1 << 20)
        if one != other:
            raise OSError(f'{newName} is there, with other logs in it')

def _acl(fd, need):
    """Whom the ACL of an open file or folder names, its own group too, and whether each has the rights ``need``."""
    try:
        acl = os.getxattr(fd, 'system.posix_acl_access') if hasattr(os, 'getxattr') else b''  # (Python has the call on Linux alone)
    except OSError as e:
        if e.errno not in (errno.ENODATA, errno.EOPNOTSUPP):  # neither "it has none" nor "the file system has none"
            return frozenset([(0, object(), False)])  # nobody knows whom it keeps out, and it is like no other: that keeps the archive closed
        acl = b''
    # 4 bytes, then 8 for each entry: its kind (2 a user, 4 the own group, 8 another one; the mode tells the rest), its rights, and who
    return frozenset((acl[i], acl[i + 4:i + 8], acl[i + 2] & need == need) for i in range(4, len(acl), 8) if acl[i] in (2, 4, 8))

def _note_closed(closed, info, fd):
    """Add what is open as ``fd`` to ``closed`` unless everybody can read it: its owner, and its group, ACL and mode's bits, which say who else can."""
    need = 5 if info.isdir() else 4  # who can read a folder can list it, and look a name up in it
    acl, bits = _acl(fd, need), sum(4 << shift for shift in (3, 0) if info.mode >> shift & need == need)
    if bits != 0o044 or not all(can for _, _, can in acl):
        closed.add((info.uid, (info.gid, acl, bits)))

def _give(out, uid=-1, gid=-1):
    """Give the open file ``out`` to a user or a group, where that is allowed: only root may give to any."""
    has = os.fstat(out)
    # not where it is theirs already: a systemd unit with SystemCallFilter=~@privileged ends the program at this call, needed or not.
    # Never to nobody: in a container this can stand for any user or group of the host that the container does not know
    if (uid, gid) not in ((has.st_uid, -1), (-1, has.st_gid)) and 65534 not in (uid, gid):
        with contextlib.suppress(OSError):
            os.fchown(out, uid, gid)

def _open_to_readers(out, made, closed, members):
    """Open the archive ``out``, until now its owner's alone, to those who can read all that is ``closed`` in it, as far as the mode ``made`` goes.

    Where others are kept out, root gives it to the one owner of what is closed, or of all logs: root archives the logs of others too.
    Not to one who could not change all that is in it before: that takes the day's folder, the first of ``members``, or every log.
    """
    logs = {member.uid for member in members if member.isfile()}
    owners, readers = {owner for owner, _ in closed} or logs, {readers for _, readers in closed}
    let = 0 if closed else 0o066
    if len(readers) == 1:  # (no mode says who can read two that differ)
        (gid, acl, bits), = readers
        own = os.fstat(out).st_gid
        _give(out, gid=gid)
        if (os.fstat(out).st_gid, _acl(out, 4)) == (gid, acl):  # else the same bits speak of other people
            let = bits | bits >> 1 if gid == own else bits  # (a group that is new to it gets no right to write)
    with contextlib.suppress(OSError):  # a file system that keeps no modes
        os.fchmod(out, made & (0o600 | let))
    if (closed or made & 0o044 != 0o044) and len(owners) == 1 and owners in (logs, {members[0].uid}):
        _give(out, *owners)  # last: a root without CAP_FOWNER may not change the mode of a file that is another's

def _add_to_tar(tar, folder, name, arcname, closed):
    """Add ``name``, in the ``_Folder`` ``folder``, as ``arcname``: a folder with all that is in it, a link as a link."""
    found = os.stat(folder.at(name), dir_fd=folder.fd, follow_symlinks=False)
    if stat.S_ISDIR(found.st_mode):
        with _Folder(name, folder) as held:
            info = tar.gettarinfo(held.name, arcname, held if _HOLDS_FOLDERS else None)
            _note_closed(closed, info, held.fd)
            tar.addfile(info)
            for inner in held.names():
                _add_to_tar(tar, held, inner, f'{arcname}/{inner}', closed)
    elif stat.S_ISREG(found.st_mode):
        with folder.open(name, 'rb') as log:
            info = tar.gettarinfo(arcname=arcname, fileobj=log)
            _note_closed(closed, info, log.fileno())
            tar.addfile(info, log)
            if info.isreg() and log.read(1):  # (one cut short raises in addfile)
                raise OSError(f'{arcname} was written to meanwhile')
    elif stat.S_ISLNK(found.st_mode):  # gettarinfo() would look it up by its path
        info = tarfile.TarInfo(arcname)
        info.type, info.linkname = tarfile.SYMTYPE, os.readlink(folder.at(name), dir_fd=folder.fd)
        info.mode, info.uid, info.gid, info.mtime = stat.S_IMODE(found.st_mode), found.st_uid, found.st_gid, found.st_mtime
        tar.addfile(info)
    # else a pipe, a socket or a device, which holds no log

def _write_tar(claim, day, out, how, closed):
    # GNU_FORMAT, as GNU tar made them up to 6.56: Python's default from 3.8 is pax, whose long and non-ASCII names not every reader knows
    # (a whole path for its name: tarfile makes one of the file's, by the current folder, which may have been removed)
    with tarfile.open(claim.name, how, out, format=tarfile.GNU_FORMAT) as tar:
        # each read waits for the GIL: beside a busy main thread, 30 MB took 30 s with the 16 KiB that tarfile reads, and 11 s with 1 MiB
        tar.copybufsize = 1 << 20
        _add_to_tar(tar, claim, day, day, closed)
        return tar.getmembers()

def _write_archive(claim, day, tmpArchive, mode):
    """Archive the folder ``day`` in ``claim`` to ``tmpArchive`` there, a new file for those who can read all of it, and flush it to disk."""
    # what the umask, or a default ACL, leaves of ``mode``: asked of an empty file, as the archive itself stays closed until its readers are known
    with claim.open(tmpArchive + '.mode', 'xb+', 0o666 & mode) as new:
        made = os.fstat(new.fileno()).st_mode
    closed = set()  # see _note_closed
    with claim.open(tmpArchive, 'xb+', 0o600) as out:
        if _compression_available('xz'):
            members = _write_tar(claim, day, out, 'w:xz', closed)
        else:  # a Python built without lzma
            if not shutil.which('xz'):
                raise OSError('neither the lzma module of Python nor xz is there')
            # xz reads a file: a child that the program forks meanwhile would keep a pipe to it open, and xz would never end
            with claim.open(tmpArchive + '.tar', 'xb+', 0o600) as tarred:
                members = _write_tar(claim, day, tarred, 'w', closed)
                tarred.seek(0)
                proc = subprocess.run(['xz', '-c'], stdin=tarred, stdout=out, stderr=subprocess.PIPE)
            # a program that ignores SIGCHLD, or reaps every child itself, reads 0 for an xz that failed or was killed;
            # a whole archive ends in these two bytes, written last
            out.seek(max(out.seek(0, os.SEEK_END) - 2, 0))
            if proc.returncode or out.read() != b'YZ':
                raise OSError(proc.stderr.decode(errors='replace').strip() or f'xz ended early (exit code {proc.returncode})')
        out.flush()
        if hasattr(os, 'fchown'):  # (not on Windows, whose modes tell nothing)
            _open_to_readers(out.fileno(), made, closed, members)
        _fsync(out.fileno())

# fsync errors that mean the file system cannot sync (some FUSE and network file systems), not that a sync failed
_FSYNC_UNSUPPORTED = frozenset([errno.EINVAL, errno.ENOSYS]
                               + [getattr(errno, name) for name in ('ENOTSUP', 'EOPNOTSUPP') if hasattr(errno, name)])

def _fsync(fd):
    """Flush a file's data, or a folder's entries, to disk, where the file system can; raises OSError when the disk refuses."""
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in _FSYNC_UNSUPPORTED:
            raise

def compress_folder(folderPath, disable_colors=..., mode=0o777):
    """Archive a log day-folder to ``YYYY-MM-DD.tar.xz`` next to it and remove the folder.

    The folder is first claimed by moving it into ``YYYY-MM-DD.compressing-<pid>/``.
    That rename is atomic, so two processes cleaning up at once never archive the
    same folder. The archive is written to a temporary file inside the claim and
    gets its name only once complete; only then is the claim removed (via a
    ``YYYY-MM-DD.deleting-<pid>`` rename). If anything fails, the folder is moved back.
    An archive that is there is never replaced: if it holds other logs, the folder is
    moved back too. ``folderPath`` may also be a claim a crashed process left behind.

    The logs are removed only after the archive's data and its name are on disk: the
    temporary archive is fsynced before it gets its name, and the directory is fsynced
    after. A new name does not flush the file's data, so without that a crash soon after
    could leave an empty archive and no logs. If the directory sync fails, the claim is
    left as it is; a stale claim is taken over by a later cleanup, which archives the
    folder again.

    A symbolic link in the folder is stored as a link, and nothing behind one is read or
    moved, whoever puts it there and whenever (except on Windows). The compression is
    Python's ``lzma``, or the ``xz`` on the PATH in a Python built without it.

    Args:
        folderPath: Path to the directory to archive.
        disable_colors: Passed through to status messages on failure.
        mode: The claim it makes and the archive are no wider open than this (teeLogger
            passes its ``log_dir_mode``). Default: as the umask makes them. Nobody can read
            the archive who could not read all that is in the folder (except on Windows; of
            ACLs only Linux's POSIX ones count).

    Returns:
        True if the archive was written, False otherwise.
    """
    parent, name = os.path.split(os.path.abspath(folderPath))
    day = _log_dir_date_key(name)
    archive = day + '.tar.xz'
    claimName = f'{day}.compressing-{os.getpid()}'
    if name == claimName:  # left by an earlier process with this pid (in a container it is often 1)
        # renamed all the same, as of two that take a claim over at once only one can; no pid is written with a 0 in front
        claimName = f'{day}.compressing-0{os.getpid()}'
    tmpArchive = claimName + '.tmp'  # no other run's: one that was only held up can still be writing in a claim taken over from it
    deleting = claimName.replace('.compressing-', '.deleting-')
    try:
        with _Folder(parent) as logs:
            try:
                if name == day:
                    os.mkdir(logs.at(claimName), mode, dir_fd=logs.fd)  # on Windows a file made in it is closed by the folder's mode, not by its own
                else:
                    logs.move(name, logs, claimName)  # take over a claim left by a crashed process
            except OSError:
                return False
            with _Folder(claimName, logs) as claim:
                if name == day:
                    try:
                        logs.move(day, claim, day)
                    except OSError:
                        os.rmdir(logs.at(claimName), dir_fd=logs.fd)
                        return False  # already gone, or another process claimed it first
                if day in claim.names():
                    try:
                        _write_archive(claim, day, tmpArchive, mode)
                        # the archive of a run that was killed before it could remove its claim is as good; any other one is of other logs
                        claim.place(tmpArchive, logs, archive)
                    except Exception as e:
                        _report(f'Failed to compress folder {folderPath} due to {str(e) or repr(e)}', 'error', disable_colors)
                        claim.move(day, logs, day)  # so a later run can retry
                        shutil.rmtree(claim.name, ignore_errors=True)
                        return False
                    if _HOLDS_FOLDERS:  # (Windows cannot open a folder to sync it)
                        _fsync(logs.fd)  # an OSError here leaves the claim, with the logs in it
                archived = archive in logs.names()  # not for a run that ended before it moved the day into its claim
            logs.move(claimName, logs, deleting)
        shutil.rmtree(os.path.join(parent, deleting), ignore_errors=True)
        return archived
    except OSError as e:
        _report(f'Failed to compress folder {folderPath} due to {e}', 'error', disable_colors)
        return False

def _open_append_nofollow(path):
    """Open ``path`` for appending, unbuffered and binary, refusing to follow a symlink or open a non-regular file.

    Log paths are predictable, so in a directory other users can write to, a
    planted symlink would otherwise redirect our writes into another file or folder.
    """
    # O_NONBLOCK so a planted FIFO fails instead of blocking forever; _is_regular() takes it off a regular file
    flags = (os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0)
             | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
    folder, name = os.path.split(path)
    if _HOLDS_FOLDERS and _LOG_DIR_RE.match(os.path.basename(folder)):
        # (O_PATH, on Linux, and O_SEARCH, from macOS 13, also open a folder that we may write in but not list)
        within = os.open(folder, getattr(os, 'O_PATH', getattr(os, 'O_SEARCH', os.O_RDONLY)) | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fd = os.open(name, flags, 0o666, dir_fd=within)
            except FileNotFoundError:
                # macOS (golang/go#81246, open in 2026-12): of programs that create one file at once in a folder held
                # open, some are told that it is not there, before its name is looked up anywhere. It is there by then,
                # so one more try opens it; a folder that is gone says so again.
                fd = os.open(name, flags, 0o666, dir_fd=within)
        except OSError as e:
            if e.filename:  # one that names no file keeps its own words, which even `filename = None` would replace
                e.filename = path  # the message names the folder too
            raise
        finally:
            os.close(within)
    else:
        fd = os.open(path, flags, 0o666)
    try:
        if not _is_regular(fd):
            raise OSError(f'{path} is not a regular file')
        # io.open through this module's own name, as os.fdopen does after an `import io`: a record logged from
        # a __del__ while the interpreter exits (after logging.shutdown closed the file) reopens it, and by
        # then an import fails ("import of io halted"), and later the builtin open() is gone too
        return io.open(fd, 'ab', 0)
    except BaseException:
        os.close(fd)
        raise

def _private_fallback_dir():
    """Return a directory under the system temp dir that only this user can write, made if need be; raises where there is none.

    The shared temp dir is writable by everyone, so logging there directly would let
    other users plant symlinks or files at our predictable log paths.
    """
    try:
        user = str(os.getuid())
    except AttributeError:  # Windows
        import getpass
        user = getpass.getuser()
    path = os.path.join(tempfile.gettempdir(), 'teeLogger-' + user)
    _make_log_dirs(path, 0o700)  # (with its parent, as a temp dir can be removed while the program runs)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f'Refusing to log to {path}: it is not a directory')
    if hasattr(os, 'getuid') and st.st_uid != os.getuid():
        raise OSError(f'Refusing to log to {path}: it is owned by another user')
    if os.name != 'nt' and stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(path, 0o700)
    return path

def _log_encoding(encoding):
    """Return the encoding a log file is written in, and its byte order mark (``b''`` for most).

    ``None`` and ``'locale'`` mean what they mean to a text file: its default, and the locale's
    encoding. The mark is what the encoding writes for no text (``utf-16``, ``utf-32``,
    ``utf-8-sig``). An unknown name raises here: teeLogger's constructor asks first and takes utf-8
    for it, and a handler made on its own fails when it is made, before it opens its file.
    """
    if encoding in (None, 'locale'):
        import locale
        # from Python 3.11 the two differ in UTF-8 mode (the default from 3.15): a text file's default
        # is utf-8 there, and "locale" is still the locale's own
        named = getattr(locale, 'getencoding', None) if encoding else None
        encoding = named() if named else locale.getpreferredencoding(False)
    return encoding, ''.encode(encoding)

def _format_for_stream(handler, record):
    """Format ``record`` as one line of bytes for ``handler.stream``.

    A binary log ends it with ``\\n`` and escapes a character its encoding lacks. A text-mode plain log
    (``binary_mode=False``) is encoded as a text file writes it: every ``\\n`` as ``os.linesep``, and
    strict errors. Neither has the byte order mark: that goes at a new file's start (a plain log's
    ``emit``, a compressed log's first member).
    """
    line = handler.format(record) + '\n'
    if 'b' in handler.mode:
        line = line.encode(handler.encoding, errors='namereplace')
    else:
        line = line.replace('\n', os.linesep).encode(handler.encoding)
    return line[len(handler._mark):] if handler._mark else line  # the slice alone costs ~35 ns a record

class _LogFileHandler(logging.FileHandler):
    """A teeLogger log file: opened without following symlinks, and switched at midnight."""

    def _open(self):
        # unbuffered, in text mode too (each line is encoded in emit()): a signal handler that logs
        # while this thread is inside a write met BufferedWriter's "reentrant call" and lost its
        # record; a raw write has no such check, a short one is seen (and cut back by emit()), and a
        # compressed member goes out in one write()
        return _open_append_nofollow(self.baseFilename)

    def switch_to(self, filename, report):
        """Write to ``filename`` from now on; what was logged before goes to the old file.

        It holds the handler lock, which every record takes, so each record lands
        in one file or the other. A failed flush (a compressed log's batch) or a failed
        close goes to ``report``.
        """
        self.acquire()
        try:
            try:
                self.flush()
            except Exception as e:
                report(f'Failed to write the end of {self.baseFilename} ({e})')
            old_name, self.baseFilename = self.baseFilename, os.path.abspath(filename)
            try:
                stream = self._open()
            except BaseException:
                self.baseFilename = old_name
                raise
            stream, self.stream = self.stream, stream
        finally:
            self.release()
        if stream is not None:
            try:
                stream.close()
            except Exception as e:
                report(f'Failed to close {old_name} ({e})')

# In-place compression backends, in the order ``in_place_compression=True`` tries them:
# the module whose compress() makes a whole gzip member (xz or bz2 stream, zstd frame),
# the file suffix, the default level, and the name of compress()'s level argument
_COMPRESSION_CHAIN = ('zstd', 'xz', 'gzip', 'bz2')
_COMPRESSION_BACKENDS = {
    'zstd': ('compression.zstd', '.zst', 3, 'level'),
    'xz': ('lzma', '.xz', 1, 'preset'),
    'gzip': ('gzip', '.gz', 1, 'compresslevel'),
    'bz2': ('bz2', '.bz2', 1, 'compresslevel'),
}
_COMPRESSION_ALIASES = {'zst': 'zstd', 'lzma': 'xz', 'gz': 'gzip', 'bzip2': 'bz2'}

def _compression_available(name):
    """Return True if the module backing compression ``name`` can be imported."""
    try:
        importlib.import_module(_COMPRESSION_BACKENDS[name][0])
        return True
    except ImportError:
        return False

def _resolve_compression(requested, disable_colors=...):
    """Map an ``in_place_compression`` value to an available backend name, or None.

    ``True`` (or ``...``) picks the first available of zstd, xz, gzip, bz2. A named
    backend whose module is missing falls through to the next one in that chain.

    Examples:
        >>> _resolve_compression(None) is None
        True
        >>> _resolve_compression('gzip')
        'gzip'
        >>> _resolve_compression('XZ'), _resolve_compression('lzma')
        ('xz', 'xz')
    """
    if not requested:
        return None
    start = 0
    if requested is not True and requested is not ...:
        name = str(requested).lower()
        name = _COMPRESSION_ALIASES.get(name, name)
        if name in _COMPRESSION_CHAIN:
            start = _COMPRESSION_CHAIN.index(name)
        else:
            _report(f'Invalid in_place_compression {requested!r}, using the default chain instead',
                    'warning', disable_colors)
            requested = True
    for name in _COMPRESSION_CHAIN[start:]:
        if _compression_available(name):
            if requested is not True and requested is not ... and name != _COMPRESSION_CHAIN[start]:
                _report(f'{_COMPRESSION_CHAIN[start]} compression is not available in this Python build, using {name} instead',
                        'warning', disable_colors)
            return name
    _report('No compression module is available in this Python build, writing uncompressed logs',
            'warning', disable_colors)
    return None

def _compressor(backend, level):
    """Return ``compress()`` of ``backend`` at ``level`` (None: teeLogger's default for it).

    A level the backend refuses raises ValueError here, not at every flush: teeLogger's constructor
    asks first and takes the default level for it, and a handler made on its own fails when it is made.
    """
    module, _suffix, default_level, level_arg = _COMPRESSION_BACKENDS[backend]
    compress = functools.partial(importlib.import_module(module).compress,
                                 **{level_arg: default_level if level is None else level})
    try:
        compress(b'')
    except Exception as e:
        raise ValueError(f'{backend} refuses compression_level {level!r} ({str(e) or type(e).__name__})') from None
    return compress

def _start_thread(thread):
    """``thread.start()``, out of which a signal handler's exit comes as itself.

    A Ctrl-C (or a handler's ``sys.exit()``) can land where the wait inside ``start()`` has given up its lock and
    not taken it back. Python then raises "RuntimeError: release unlocked lock" in place of the exit, which an
    ``except Exception`` reports and goes on from: the program told to end does not.
    """
    handled = sys.exc_info()[1]  # one the caller is handling is the context of any error here: not replaced
    try:
        thread.start()
    except RuntimeError as error:
        replaced = error.__context__
        if replaced is not handled and isinstance(replaced, (KeyboardInterrupt, SystemExit)):
            raise replaced from None
        raise

# Longest single wait of the background flusher. Event.wait() raises OverflowError for a
# timeout of threading.TIMEOUT_MAX or more, so a long interval is waited in slices of this
# length; it is far below TIMEOUT_MAX on every platform.
_FLUSH_WAIT_MAX = 3600
# Bytes of records held in memory at most, whatever the interval
_FLUSH_BATCH_MAX = 1 << 20
# The process that imported this module: one with another pid is a child forked from it (or from its children).
# None in such a child on Python 3.7+, set by the at-fork hook below, so a child handed the importer's pid back
# once the pids wrap is still told from the importer (no pid equals None). 3.6 has no at-fork hooks.
_IMPORT_PID = os.getpid()

def _in_forked_child():
    global _IMPORT_PID
    _IMPORT_PID = None

def _may_end_without_exit_hooks(pid):
    """True in a child forked after this module was imported (``pid`` is not the importer's) or
    a multiprocessing worker.

    Either can end without running exit hooks: a bare fork's child leaves with os._exit, and a
    Pool's terminate() (the end of its ``with`` block) kills its workers. multiprocessing is read
    only where it is already imported, as a worker runs its code. Not detected: the importing
    process itself, unless it is a multiprocessing worker, ending in os._exit or an os.exec*
    call; the child of a bare os.fork() made before the import (it is the importer); and, on
    Python 3.6 only (no at-fork hooks), a child handed the importer's pid once the pids wrap.
    """
    # the module's variable, not current_process(): while another thread imports the module,
    # the function is there before the variable is
    current = getattr(sys.modules.get('multiprocessing.process'), '_current_process', None)
    return pid != _IMPORT_PID or getattr(current, '_parent_pid', None) is not None

class _CompressedFileHandler(_LogFileHandler):
    """Write log records to a compressed file, in batches.

    Records are held in memory and written as one whole gzip member (xz or bz2
    stream, zstd frame) with a single write(); the decompressors read the members
    back as one file. So the file always ends on a whole member: a crash loses only
    what was not yet written, and a later run or another process appending to the
    same file leaves it readable.

    The batch is written when a WARNING or higher record is logged and none was
    written at once in the last ``flush_interval`` seconds (every one in a child
    forked after this module was imported or a multiprocessing worker, and where the
    flusher thread could not be started, from the record after the one that tried),
    once ``flush_interval`` seconds have passed since the last write (checked on
    every record, and by a background thread so a quiet tail still reaches the
    disk), once it holds ``_FLUSH_BATCH_MAX`` bytes, and at close.
    ``flush_interval=0`` (or below) writes every record; an infinite one (or NaN)
    never writes on a timer, runs no thread, and writes every WARNING or higher at
    once. A batch that cannot be written is dropped, and the failure reported.
    """

    def __init__(self, filename, backend, level=None, flush_interval=30, encoding='utf-8'):
        encoding, self._mark = _log_encoding(encoding)  # an unknown encoding fails here, before the open
        self._compress = _compressor(backend, level)  # a level the backend refuses fails here
        # the mark as a member of its own, made once: flush() writes it ahead of a new file's first batch
        self._mark_member = self._compress(self._mark) if self._mark else b''
        self.flush_interval = flush_interval
        # never replaced, only appended to and drained: see flush()
        self._batch = collections.deque()
        # about the bytes in _batch: a signal handler that logs can leave it off until the
        # next write, which costs one early or late write of a batch
        self._batch_size = 0
        self._last_flush = time.monotonic()
        # when a WARNING or higher was last written at once; minus infinity: the next one is
        self._last_at_once = -math.inf
        # the flusher thread and its stop event, set by the first record that waits; a thread that is not
        # alive once its event is set (it could not be started) means no timer writes what waits
        self._flusher = self._flusher_stop = None
        super().__init__(filename, 'ab')
        self.encoding = encoding
        self._pid = os.getpid()
        _COMPRESSED_HANDLERS.add(self)

    def _forked(self):
        """Start over in a forked child: what the parent buffered is the parent's to write,
        and its flusher thread is not running here. Told by the pid, as Python 3.6 runs no
        at-fork hooks. _flusher keeps the parent's thread until a start here replaces it: it
        is read only where _flusher_stop is set."""
        self._batch.clear()
        self._batch_size, self._flusher_stop = 0, None
        self._pid = os.getpid()

    def emit(self, record):
        try:
            if self._pid != os.getpid():
                self._forked()
            _flush_at_worker_exit()
            if self.stream is None:
                self.stream = self._open()
            line = _format_for_stream(self, record)
            self._batch.append(line)
            self._batch_size += len(line)
            now = time.monotonic()
            # A WARNING or higher is written at once, with the records before it, when none was written at once
            # in the last flush_interval seconds: a killed run keeps its first error. Later ones wait for the
            # timer as other records do, so many errors cost a member or two an interval, not one each (6.51's
            # xz log was 11 to 12 times 6.40's at 50 errors a run, measured). Each one is written at once, as in
            # 6.51, where no timer writes what waits (an infinite or NaN interval; a flusher whose start was
            # tried and whose thread is not alive, from the record after the one that tried) and in a process
            # that can end without exit hooks (a child forked after this module was imported, a multiprocessing
            # worker): there, waiting kept 4 of 40 errors of bare fork children that left with os._exit
            # (measured). See _may_end_without_exit_hooks for the processes it cannot tell.
            at_once = record.levelno >= logging.WARNING and (
                now - self._last_at_once >= self.flush_interval or not math.isfinite(self.flush_interval)
                or (self._flusher_stop is not None and not self._flusher.is_alive())
                or _may_end_without_exit_hooks(self._pid))
            if at_once:
                self._last_at_once = now
            if at_once or self._batch_size >= _FLUSH_BATCH_MAX or now - self._last_flush >= self.flush_interval:
                self.flush()
            elif self._flusher_stop is None and math.isfinite(self.flush_interval):
                stop = threading.Event()
                thread = threading.Thread(target=self._flush_loop, args=(stop,), name='teeLogger-flush', daemon=True)
                # Looked at again: a record logged inside those two calls (a signal handler's) may have started
                # one, and a second would outlive close(). The thread before its stop event, so a record that
                # finds the event finds the thread too. Once the event is set no start is tried again: a thread
                # that could not be started (start() raises when the process is out of threads) is not alive, nor
                # is one whose start() a Ctrl-C cut before the thread ran. A start cut before the event is set (a
                # Ctrl-C in threading.Event() or threading.Thread()) is tried by the next record that waits.
                if self._flusher_stop is None:
                    self._flusher = thread
                    self._flusher_stop = stop
                    _start_thread(thread)
        except RecursionError:  # See issue 36272
            raise
        except Exception:
            self.handleError(record)

    def flush(self):
        """Write the batch as one compressed member; one that fails is dropped and reported."""
        self.acquire()
        try:
            if self._pid != os.getpid():
                self._forked()
            # A signal handler that logs can run in the middle of this, and (Python 3.6 to 3.9)
            # between nearly any two bytecodes of emit(). So _batch is never swapped for a new
            # list, which lost the record of an emit() interrupted just before its append (it
            # went to the list already written) and wrote the batch twice for a handler landing
            # in the swap. It is drained by one C-level loop that no handler can run inside: each
            # record is taken once, and the batch is not split. The IndexError of the empty deque
            # ends the loop, and extend() keeps what it took (a None never matches a line).
            batch = []
            writing = False
            try:
                try:
                    batch.extend(iter(self._batch.popleft, None))
                except IndexError:
                    pass
                self._batch_size = 0
                self._last_flush = time.monotonic()
                if not batch:
                    return
                # compressed first, then the file looked at: a midnight switch during the compress (a signal
                # handler's record) leaves the batch for the new file, and the mark is decided on that one
                data = self._compress(b''.join(batch))
                if self._mark and self.stream.seek(0, 2) == 0:  # (to the end: the size, in one call; see emit)
                    # readers join the members into one text: the mark goes in a new file's first member only
                    data = self._mark_member + data
                write = self.stream.write
                # From here to the write, no instruction can run a signal handler (no Python
                # checks for one at a load or store of a local): once this is set, the write
                # has started.
                writing = True
                written = write(data)
                if written < len(data):
                    # a full disk: cut the partial member, which would hide everything
                    # appended after it from the decompressors
                    os.ftruncate(self.stream.fileno(), self.stream.tell() - written)
                    # after the cut the kernel reports no ENOSPC, so the message says the cause
                    raise OSError(f'wrote {written} of {len(data)} bytes (the disk may be full)')
            except Exception:
                # Reported here rather than raised: logging.shutdown ignores what flush()
                # raises, and the report must not stop the flusher (a closed stderr).
                try:
                    self.handleError(logging.makeLogRecord({
                        'name': 'teeLogger', 'levelno': logging.ERROR, 'levelname': 'ERROR',
                        'msg': '%d records could not be written to %s',
                        'args': (len(batch), self.baseFilename),
                    }))
                except Exception:
                    pass
            except BaseException:
                # A Ctrl-C, or a signal handler's sys.exit(), on the main thread: put the records
                # back in front, in order, so the flush at exit writes them; a record a handler
                # logged meanwhile and left waiting stays behind them (one it wrote itself, a
                # WARNING written at once, is already in the file). Not once the write has
                # started, so a batch it put on disk is not written again.
                if not writing:
                    self._batch.extendleft(reversed(batch))
                    self._batch_size += sum(map(len, batch))
                raise
        finally:
            self.release()

    def _flush_loop(self, stop):
        while True:
            if self._batch:
                timeout = self.flush_interval - (time.monotonic() - self._last_flush)
            else:
                timeout = self.flush_interval
            if stop.wait(min(max(timeout, 0.01), _FLUSH_WAIT_MAX)):
                return
            self.acquire()
            try:
                if self._batch and time.monotonic() - self._last_flush >= self.flush_interval:
                    self.flush()
            finally:
                self.release()

    def close(self):
        # Only signal the flusher: close() may run with the handler lock held
        # (logging.shutdown), so waiting for the thread here could deadlock.
        if self._pid != os.getpid():
            # a forked child's copy of the parent's flusher event: its lock may be held by
            # the parent's flusher, which is not here to release it
            self._forked()
        if self._flusher_stop is not None:
            self._flusher_stop.set()
        # a record that still reaches this handler (from a thread that looked it up
        # before it was closed) is written at once, as no flusher is left to do it
        self.flush_interval = 0
        super().close()

# The compressed handlers in this process, for the fork hooks below
_COMPRESSED_HANDLERS = weakref.WeakSet()

def _flush_compressed_logs():
    """Write what every compressed handler has buffered.

    Run before a fork: after it, either process may leave without writing (a daemon's
    parent calls os._exit), and both would hold a copy.
    """
    for handler in list(_COMPRESSED_HANDLERS):
        handler.flush()

# The multiprocessing exit finalizer that writes the batches, see _flush_at_worker_exit()
_WORKER_EXIT_FLUSH = None

def _flush_at_worker_exit():
    """Make sure this process writes its batches when it ends as a multiprocessing worker.

    A worker leaves with os._exit, which skips logging's own flush at exit, but runs
    multiprocessing's exit finalizers. A worker clears the finalizers it inherited when it
    starts, so every record checks that this one is still registered.
    """
    global _WORKER_EXIT_FLUSH
    # getattr: another thread may be running multiprocessing/util.py right now
    finalize = getattr(sys.modules.get('multiprocessing.util'), 'Finalize', None)
    if finalize is not None and not (_WORKER_EXIT_FLUSH and _WORKER_EXIT_FLUSH.still_active()):
        _WORKER_EXIT_FLUSH = finalize(None, _flush_compressed_logs, exitpriority=-1)

if hasattr(os, 'register_at_fork'):  # Python 3.7+
    os.register_at_fork(before=_flush_compressed_logs, after_in_child=_in_forked_child)
if hasattr(sys.modules.get('multiprocessing.util'), 'register_after_fork'):
    # a worker importing this module while it starts (to unpickle its target) may log
    # nothing after its finalizers are cleared: register again once they are
    sys.modules['multiprocessing.util'].register_after_fork(
        _flush_compressed_logs, lambda flush: _flush_at_worker_exit())

# This host, to tell a pickle that comes from another one (Windows has no uname)
_HOST = os.uname().nodename if hasattr(os, 'uname') else os.environ.get('COMPUTERNAME', '')

# systemLogFileDir values that mean "write no log file"
_NULL_DIRS = ('/dev/null', '/dev/stdout', '/dev/stderr')

def _with_exception_summary(msg):
    """Append ``ExcType: message`` of the exception being handled, if any, to ``msg``."""
    exc_type, exc_value = sys.exc_info()[:2]
    if exc_type is None:
        return str(msg)
    return f'{msg}: {traceback.format_exception_only(exc_type, exc_value)[-1].strip()}'

class teeLogger:
    """Logger that tees messages to a file and optionally to stdout.

    Log files live under ``{systemLogFileDir}/{programName}_log/YYYY-MM-DD/``.
    A long-running process rolls over to a new day folder/file at local
    midnight. On Unix, ``{programName}_latest.log`` (or ``.gz``/``.bz2``/
    ``.xz``/``.zst`` when compressed) symlinks to the active log file.

    ``programName`` is also the stdlib ``logging`` logger name. Constructing
    another ``teeLogger`` with the same name reuses that logger and replaces
    the previous file handler so only one active log file remains attached.
    Use distinct names for independent log files.

    File-only methods (``debug``, ``info``, ``ok``, ``warning``, ``error``,
    ``critical``, ``exception``, ``log``) never print to stdout. Console
    mirroring is limited to ``tee*`` methods and ``printTable``, and only when
    ``suppressPrintout`` is false. The logger's own messages (the "Log file:"
    banner, what a cleanup does, fallbacks and failures) go to stderr.

    A teeLogger can be handed to a worker process, whatever starts it, and be
    pickled or copied (from Python 3.7): what is logged goes to the log file of
    the one it was made from, or to that of a teeLogger of the same name that the
    process made itself, or that it was handed and is newer. A pickle that is
    loaded on a later day begins that day's file.

    In-place compressed logs are written to disk at most ``flush_interval``
    seconds after a record is logged, and at once for a WARNING or higher when
    none was written at once in the last ``flush_interval`` seconds (for every
    one in a child forked after this module was imported or a multiprocessing
    worker), so a crash loses at most that window of records and keeps the first
    error. Each write is a whole gzip member (xz or bz2 stream, zstd frame), so the
    file stays readable however its writers end, and readers see everything written
    so far.

    Args:
        systemLogFileDir: Root directory for log folders. If it is not
            writable, falls back to a private ``teeLogger-<uid>`` directory
            (mode 0700) under the system temp dir, and to stderr where there can
            be none. Neither a log file nor its day's folder is opened through a
            symlink (except on Windows).
        programName: Stdlib logger name and log file prefix. Defaults to the
            caller's file name without its extension.
        compressLogAfterMonths: Compress day-folders older than this many months
            (``0`` or less disables). Default ``2``.
        deleteLogAfterYears: Delete day-folders older than this many years
            (``0`` or less disables). Default ``2``. Nothing is deleted while no
            day but today is that young, or of the last 400 days: the clock may be wrong.
        suppressPrintout: Suppress console output, the banner and the cleanup's
            lines too. Defaults to ``True`` when stdout is not a TTY.
        fileDescriptorLength: Width of the ``filename:line`` field in log lines.
        noLog: If True, disable file logging entirely.
        callerStackDepth: ``-1`` (default) auto-resolves the direct caller
            outside ``Tee_Logger``; non-negative values select an explicit
            stack offset. Per-call overrides are supported on log methods.
        disable_colors: Disable ANSI colors for console helpers. The default
            (``...``) disables them when the stream is not a terminal.
        encoding: Text encoding for log files (default ``utf-8``); ``'locale'`` is the
            locale's. A byte order mark (``utf-16``, ``utf-32``, ``utf-8-sig``) goes at the
            start of a new file, not before each record. An unknown name is reported at the
            start, and the log is written in utf-8. ``tl.encoding`` is the encoding the log
            is written in.
        in_place_compression: Write compressed logs directly (``zstd``/``zst``,
            ``xz``/``lzma``, ``gzip``/``gz``, ``bz2``/``bzip2``), or ``True`` for the first of
            those available in this Python build. A backend whose module is
            missing falls through to the next one in that order (``zstd`` needs
            Python 3.14+).
        collapse_single_day_logs: One log file per day. Defaults to ``True`` when
            ``in_place_compression`` is set.
        compression_level: Backend-specific level/preset (optional). Note that
            ``xz`` presets 7-9 use several hundred MB of RAM per logger. A numeric string
            such as ``'5'`` is taken as the number. A level the backend refuses is
            reported at the start, and the default level is used.
        binary_mode: Write uncompressed log files with ``\\n`` line ends, escaping a
            character the encoding lacks (default ``True``); ``False`` writes them as a
            text file does: the platform's line ends, and a record the encoding cannot
            hold is dropped with a logging error. Compressed logs are always binary.
        flush_interval: Seconds between writes of compressed logs (default
            ``30``); a WARNING or higher is written at once when none was written
            at once in the last ``flush_interval`` seconds. ``0`` writes every
            record, which compresses far worse, and ``float('inf')`` (or NaN)
            writes only on each WARNING and above, once 1 MiB of records is
            waiting, and at close and shutdown. It is taken as a float, so a
            value ``float()`` refuses raises when a compressed log file will use it.
        log_dir_mode: Mode, less the umask, of every folder teeLogger makes, missing parents
            too: ``0o700`` keeps the logs in them, and the archives it makes of them,
            readable by their owner alone. Default ``None``: the umask's. A string is
            octal (``'0700'``). A value that keeps the owner out is reported at the start,
            and ``0o700`` is used. A folder that is there keeps its mode, and log files
            have the umask's.

    Examples:
        >>> tl = teeLogger(noLog=True, suppressPrintout=True, programName='doctest')
        >>> tl.noLog
        True
        >>> tl.info('silent example')  # doctest: +ELLIPSIS
    """

    class BinFileHandler(_LogFileHandler):
        """Write log records to a plain file with optional binary mode.

        Each record is one unbuffered write of its encoded line. Text mode (``mode`` without
        ``b``) encodes it as a text file would (see ``_format_for_stream``). No encoding means a text
        file's default, and ``'locale'`` the locale's, in either mode.
        """
        def __init__(self, filename, mode='a', encoding=None, delay=False):
            # an unknown encoding fails here, before the file is opened (a text file's open made the file first)
            encoding, self._mark = _log_encoding(encoding)
            super().__init__(filename, mode, encoding=None if 'b' in mode else encoding, delay=delay)
            self.encoding = encoding

        def emit(self, record):
            try:
                if self.stream is None:
                    self.stream = self._open()
                # formatted before the stream is looked up: a record whose __str__ logs the
                # first record after midnight switches this handler to the new day's file
                line = _format_for_stream(self, record)
                # A signal handler's midnight switch can run after any call and closes the old stream, so
                # the stream is looked up where it is used, with no call between a look and its use: one
                # seek to the end (the file's size, as the file is appended to) in place of fileno() and
                # fstat(), which left a descriptor that the switch could close in between, and the record lost
                if self._mark and self.stream.seek(0, 2) == 0:
                    line = self._mark + line  # an empty file starts with the mark, as a text file did
                stream = self.stream  # the record goes to the file the handler writes to now
                written = stream.write(line)  # one write per record (issue 35046)
                if written < len(line):
                    # an unbuffered write can be short (a full disk): cut the partial line, so
                    # the next record does not start in the middle of it; in the file written to
                    os.ftruncate(stream.fileno(), stream.tell() - written)
                    # after the cut the kernel reports no ENOSPC, so the message says the cause
                    raise OSError(f'wrote {written} of {len(line)} bytes (the disk may be full)')
            except RecursionError:  # See issue 36272
                raise
            except Exception:
                self.handleError(record)

    # (here, not in __init__: a pickle that an older version made has none of them)
    _fallback = False  # whether the log is in the private fallback folder
    _log_dir_mode = 0o777  # all that the umask leaves
    _host = None  # where this logger was made, or last loaded
    _host_mark = ''  # in the name of the log file, where that is not the host it was made on

    def __init__(self, systemLogFileDir='.', programName=None, compressLogAfterMonths=2,
                 deleteLogAfterYears=2, suppressPrintout=..., fileDescriptorLength=15,
                 noLog=False,callerStackDepth=-1,disable_colors=..., encoding = None,
                 in_place_compression = None, collapse_single_day_logs = ...,compression_level=...,
                 binary_mode = True, flush_interval = 30, log_dir_mode = None):
        """Initialize handlers, log paths, and run log maintenance if needed."""
        if suppressPrintout is ...:
            # determine if we want to suppress printout by if the output is a terminal
            suppressPrintout = not _stream_is_tty(sys.stdout)
        self.disable_colors = disable_colors
        self.callerStackDepth = callerStackDepth
        if not programName:
            callerFile, _ = getCallerInfo(i=self.callerStackDepth)
            programName = os.path.splitext(callerFile)[0] or callerFile
        self.name = programName
        self.currentDateTime = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.noLog = noLog or str(systemLogFileDir) in _NULL_DIRS  # (a Path too)
        self.compressLogAfterMonths = compressLogAfterMonths
        self.deleteLogAfterYears = deleteLogAfterYears
        self.suppressPrintout = suppressPrintout
        self.fileDescriptorLength = fileDescriptorLength
        # checked here, before any directory is tried: 6.50 checked it as the log file's handler was made,
        # took a name it refused for a directory that cannot be written, and logged to stderr only
        try:
            encoding = _log_encoding(encoding or 'utf-8')[0]
        except Exception:  # unknown (LookupError), no text encoding ('rot13'), not a str (TypeError)
            self._diagnose(f'Unknown encoding {encoding!r}, using utf-8 instead', 'warning')
            encoding = 'utf-8'
        self.encoding = encoding  # the encoding the log is written in: 'locale' is the locale's name
        self.in_place_compression = _resolve_compression(in_place_compression, disable_colors=self.disable_colors)
        # only a compressed log file uses it, so it is not checked elsewhere
        if self.in_place_compression and not self.noLog:
            flush_interval = float(flush_interval)
        self.flush_interval = flush_interval
        if collapse_single_day_logs is ...:
            collapse_single_day_logs = bool(self.in_place_compression)
        self.collapse_single_day_logs = collapse_single_day_logs
        self.version = version
        self._binary_mode = binary_mode
        self._compression_level = None if compression_level is ... else compression_level
        self._suffix = _COMPRESSION_BACKENDS[self.in_place_compression][1] if self.in_place_compression else ''
        # no path and no rollover until a log file is open
        self.systemLogFileDir = self.logsDir = self.logFileDir = self.logFileName = '/dev/null'
        self._next_rollover = float('inf')
        self._host = _HOST
        self.logger = logging.getLogger(self.name)
        if self.noLog:
            self._open_log()
            return
        if self.in_place_compression and self._compression_level is not None:
            if isinstance(self._compression_level, str):
                try:  # '5' from a config file or the environment, as flush_interval takes '30'
                    self._compression_level = int(self._compression_level)
                except ValueError:
                    pass  # no number: the backend refuses it below
            try:  # only a compressed log file uses it; checked once, before any directory is tried
                _compressor(self.in_place_compression, self._compression_level)
            except ValueError as e:
                self._compression_level = None
                self._diagnose(f'{e}, using {_COMPRESSION_BACKENDS[self.in_place_compression][2]} (the default) instead', 'warning')
        if log_dir_mode is not None:
            try:  # a string ('0700' from a config file or the environment) is octal, as chmod reads it
                mode = int(log_dir_mode, 8) if isinstance(log_dir_mode, str) else int(log_dir_mode)
            except Exception:
                mode = 0  # no number
            # we could not log there, or a slip: 700 is 0o1274. The bits above 0o777 are mkdir's to take or leave
            if not 0 < mode <= 0o7777 or mode & 0o700 != 0o700:
                self._diagnose(f'log_dir_mode {log_dir_mode!r} is not between 0o700 and 0o777, using 0o700 instead', 'warning')
                mode = 0o700  # not the default: it could leave open the logs this was to close
            self._log_dir_mode = mode
        self.systemLogFileDir = systemLogFileDir
        if self._open_log():
            self._show_log()
        self.info(f'>>>>>>>>>>>>>>>>>>>Starting {programName} at {self.currentDateTime}<<<<<<<<<<<<<<<<<')
        tasks = self._scan_for_cleanup()
        if tasks:
            self._start_background_cleanup(tasks)

    def __setstate__(self, state):
        """Load a pickled or copied teeLogger: its records go to the log of the one it was made from.

        multiprocessing hands such a pickle to a worker that it starts with ``spawn`` or ``forkserver``. Nothing logs under this
        name in that new process yet, so the log file is opened here; a forked worker has it open already. One that lives on, as
        a Pool's, can be handed one logger after another: of those of one name the newest has the log, as in one process. A log
        that this process opened by making a teeLogger stays.
        """
        for part in state if isinstance(state, tuple) else (state,):  # (a pair, where a subclass has __slots__)
            for name, value in part.items():
                setattr(self, name, value)
        begun = self.currentDateTime, self.logFileName
        for handler in self._own_handlers():
            # (which of two of one second is older is not known: one without a log does not take the other's)
            if handler._teeLoggerOwned in (True, begun) or (handler._teeLoggerOwned[0], self.noLog) > (begun[0], False):
                return  # a copy in one process, a forked worker, the same logger once more, or an older one (from a checkpoint, say)
        previous, folder, now = self.logFileName, self.logFileDir, datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        if now[:10] != self.currentDateTime[:10]:  # its day is over
            self.currentDateTime = now
        if self._host is None and re.fullmatch(r'teeLogger-\d+', os.path.basename(self.systemLogFileDir)):
            self._fallback = True  # (6.58 and older kept no note of it; on Windows, with a name behind the dash, it is a folder like any other)
        if self._host != _HOST:  # a file of its own: NFS cannot append, so two hosts that write one file write over each other's lines
            self._host, self._host_mark = _HOST, '_' + _HOST
        opened = self._open_log(rest=True)
        for handler in self._own_handlers():
            handler._teeLoggerOwned = begun
        if opened and self.logFileName != previous:
            if self.logFileDir != folder:
                self._show_log()
            self.log_with_caller_info('info', f'Continued from {previous}', callerStackDepth=2)

    def _diagnose(self, msg, level='error'):
        _report(msg, level, self.disable_colors)

    def _add_handler(self, handler):
        """Attach ``handler``, in the place of the one that a teeLogger attached to this logger name before, and close that one."""
        handler._teeLoggerOwned = True
        # Under the lock that logging's own addHandler() takes: of two threads that open a log at once, the second finds the
        # first one's. And in its place in the list: another thread's record goes to one of the two, never to none or to both.
        with getattr(logging, '_lock', contextlib.suppress()):
            own, handlers = self._own_handlers(), self.logger.handlers
            if own:
                handlers[handlers.index(own[0])] = handler
            else:
                self.logger.addHandler(handler)
        for old in own:
            try:
                old.close()
            except Exception as e:
                self._diagnose(f'Failed to close {getattr(old, "baseFilename", old)} ({e})')

    def _own_handlers(self):
        """The handlers a teeLogger attached to this logger name: ours, or a later one's."""
        return [h for h in self.logger.handlers if getattr(h, '_teeLoggerOwned', False)]

    def _open_log(self, rest=False):
        """Give the logger of this name its handler, in place of one that a teeLogger gave it before.

        The log file's, under ``systemLogFileDir`` or else in the private fallback folder, or else stderr's; with ``noLog``
        one that writes nothing. Returns True if a log file is open.
        """
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        if self.noLog:
            self._add_handler(logging.NullHandler())
            return False
        if not self._fallback:
            if self._try_file_logging(rest):
                return True
            self._diagnose('Failed to create log file! Trying a private directory under the system temp dir')
            self._fallback = True
        if self._try_file_logging(rest):
            return True
        self._diagnose('Failed to create a fallback log file, logging to stderr')
        handler = logging.StreamHandler()
        # the line end comes with the text: up to Python 3.7.1 emit() writes its terminator by itself,
        # and another thread's line could land in between
        handler.terminator = ''
        handler.format = lambda record: logging.Handler.format(handler, record) + '\n'
        handler.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)s] [%(callerFileLocation)s] %(message)s',
        ))
        handler.addFilter(self._switch_day)  # no day to switch here; it fills the caller field
        self._add_handler(handler)
        return False

    def _make_day_folder(self):
        """Point the paths at the log file of ``currentDateTime``, and make its folder."""
        # the fallback folder goes through its checks each time: it is closed to others for as long as the program runs
        self.systemLogFileDir = _private_fallback_dir() if self._fallback else os.path.abspath(self.systemLogFileDir)
        day = self.currentDateTime.partition("_")[0]
        self.logsDir = os.path.join(self.systemLogFileDir, self.name + '_log')
        self.logFileDir = os.path.join(self.logsDir, day)
        stamp = day if self.collapse_single_day_logs else self.currentDateTime
        self.logFileName = os.path.join(self.logFileDir, self.name + '_' + stamp + self._host_mark + '.log' + self._suffix)
        _make_log_dirs(self.logFileDir, self._log_dir_mode)

    def _try_file_logging(self, rest=False):
        """Attach a handler for the log file, under ``systemLogFileDir`` or in the fallback folder; return False on failure."""
        try:
            self._make_day_folder()
            if self.in_place_compression:
                handler = _CompressedFileHandler(self.logFileName, self.in_place_compression,
                                                 self._compression_level, self.flush_interval, self.encoding)
            else:
                handler = self.BinFileHandler(self.logFileName, 'ab' if self._binary_mode else 'a', self.encoding)
            if rest:  # a program can load many that it never logs to, in what its workers hand back: the first record opens the file again
                stream, handler.stream = handler.stream, None
                stream.close()
        except Exception as e:
            self._diagnose(e)
            return False
        handler.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)-8s] [%(callerFileLocation)s] %(message)s',
        ))
        # every record checks the day: teeLogger's own calls and the stdlib logger's alike
        # (``programName`` or a child of it); filters run before handle() takes the lock
        handler.addFilter(self._switch_day)
        self._add_handler(handler)
        self._next_rollover = _next_midnight(time.time())
        return True

    def _show_log(self):
        """Say where the log file is: with the ``latest`` link, and on stderr."""
        self._link_latest_log()
        if not self.suppressPrintout:
            self._diagnose('Log file: ' + self.logFileName, 'info')

    def _link_latest_log(self):
        """Point ``{programName}_latest.log[.suffix]`` at the active log; failures only warn."""
        if os.name == 'nt':
            return
        base = os.path.join(self.logsDir, self.name + '_latest.log')
        latest = base + self._suffix
        # build the link under a private name and rename it over the old one, so
        # concurrent starts never see a missing link or trip over each other
        tmp = f'{latest}.tmp-{os.getpid()}-{threading.get_ident()}'
        try:
            os.symlink(os.path.relpath(self.logFileName, self.logsDir), tmp)
            os.replace(tmp, latest)
        except OSError as e:
            _remove_quietly(tmp)
            self._diagnose(f'Could not update {latest} ({e}); logging to {self.logFileName}', 'warning')
            return
        for suffix in [''] + [backend[1] for backend in _COMPRESSION_BACKENDS.values()]:
            stale = base + suffix
            if stale != latest and os.path.islink(stale):
                _remove_quietly(stale)

    def _switch_day(self, record):
        """The log file handler's filter: switch to the new day's file once midnight passed,
        and give a record from the stdlib logger the caller field the log line shows."""
        if sys.is_finalizing():  # a record of a __del__, as Python ends
            # No other thread runs any more: Python has cut the daemon threads wherever they were. Where one had the handler's
            # lock in its hand (it was logging, or writing a compressed log's batch), this record would wait for it for ever.
            # One that is free is taken and not given back: that can hand it to a thread that waits for it, a cut one too (3.14).
            # And no switch: its date.timetuple() imports time, which fails by then ("import of time halted"), and the cleanup
            # thread it starts is refused (3.12+) or waited for forever (3.8 to 3.11). Every record then goes to the file in
            # use, past midnight too; the next start begins the new day's. An atexit callback runs before that point, so its
            # record switches.
            for handler in self._own_handlers():
                if not handler.lock.acquire(False):
                    handler.lock = threading.RLock()
        elif time.time() >= self._next_rollover:
            self._rollover()
        if not hasattr(record, 'callerFileLocation'):  # 6.47 dropped such a record with a logging error
            record.callerFileLocation = abbreviate_filename(record.filename, record.lineno,
                                                            target_length=self.fileDescriptorLength)
        return True

    def _rollover(self):
        """Switch to a new day's log folder and file once local midnight has passed.

        Under the log handler's own lock, which every record takes, and no other: a thread
        that logs from inside that lock (a signal handler, a ``__str__`` that logs) does the
        switch itself, and any other thread's record waits for the switch. 6.46 took a lock
        of its own first, and two threads could each wait for the other's lock.
        """
        handler = next((h for h in self._own_handlers() if isinstance(h, _LogFileHandler)), None)
        if handler is None:
            self._next_rollover = _next_midnight(time.time())
            return
        with handler.lock:
            now = time.time()
            if now < self._next_rollover:
                return  # another thread, or a signal handler that interrupted this one, came first
            previous = {name: getattr(self, name) for name in
                        ('currentDateTime', 'systemLogFileDir', 'logsDir', 'logFileDir', 'logFileName')}
            try:
                self._next_rollover = _next_midnight(now)
                self.currentDateTime = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d_%H-%M-%S")
                self._make_day_folder()
                handler.switch_to(self.logFileName, self._diagnose)
            except BaseException as e:
                self.__dict__.update(previous)
                if not isinstance(e, Exception):  # a Ctrl-C, or a signal handler's exit: the next record switches
                    self._next_rollover = now
                    raise
                self._next_rollover = now + 3600
                self._diagnose(f'Failed to roll over to a new day log ({e}), still writing {self.logFileName}')
                return
        self._link_latest_log()
        # this module is its caller, as for any record of ours: the field comes with the record, not from
        # the log file handler's filter, which a handler attached to the logger before ours runs ahead of
        self.log_with_caller_info('info', f"Continued from {previous['logFileName']}", callerStackDepth=2)
        self._start_background_cleanup()

    def _plan_cleanup(self):
        """Decide which entries under ``logsDir`` to compress or delete.

        Returns ``(path, action)`` pairs; calling ``action()`` does the work. Its lines name this
        module as their caller (``callerStackDepth=3``: this frame): at midnight the cleanup thread runs it.
        """
        if self.noLog or not os.path.isdir(self.logsDir):
            return []
        now, year = time.time(), 365 * 24 * 3600
        names, entries = sorted(os.listdir(self.logsDir)), []
        for dirName in names:
            match = _LOG_DIR_RE.match(dirName)
            if not match:
                continue
            day, kind = match.group(1), match.group(2) or ''
            currentPath = os.path.join(self.logsDir, dirName)
            try:
                if kind.startswith(('.compressing-', '.deleting-')) and now - os.path.getmtime(currentPath) < _STALE_SECONDS:
                    continue  # another process is working on it right now
                # int(), not strptime: until 6.48 the record that crossed midnight ran this scan, and a signal
                # handler's did so inside a strptime call of the thread it interrupted, waiting forever for
                # strptime's module lock; the scan still takes no lock it does not need
                age = now - datetime.datetime(*map(int, day.split('-'))).timestamp()
            # not a real date, e.g. 2020-13-45: no day-folder, left alone as any other name; or a claim that its run has just finished
            except (ValueError, FileNotFoundError):
                continue
            except OSError as e:
                self._diagnose(f'Failed to get the age of {dirName} ({e}), skipping')
                continue
            entries.append((dirName, currentPath, kind, age))
        deleteAfter = self.deleteLogAfterYears * year if self.deleteLogAfterYears > 0 else math.inf
        compressAfter = self.compressLogAfterMonths * 30 * 24 * 3600 if self.compressLogAfterMonths > 0 else math.inf
        # To a clock that is years ahead every day but today's is old: those would be a program's whole log history.
        # (400 days at least: a shorter limit is to delete the logs of a program that runs once a month, or once a year, too.)
        today = datetime.date.fromtimestamp(now).isoformat()
        if (any(age > deleteAfter for *_, age in entries)
                and not any(age <= max(deleteAfter, 400 * 24 * 3600) for dirName, *_, age in entries if _log_dir_date_key(dirName) != today)):
            self._tell(f"Not deleting old log dirs, as none but today's is of the last {max(self.deleteLogAfterYears, 1)} years: is the clock right?",
                       'warning')
            deleteAfter = math.inf
        tasks = []
        for dirName, currentPath, kind, age in entries:
            message = None
            if kind.startswith('.deleting-') or kind.startswith('.compressing-') and os.path.islink(currentPath):  # a link is no run's claim
                action = functools.partial(_remove_path, currentPath)
            elif age > deleteAfter:
                message = f'Deleting log dir {dirName} as it is older than {self.deleteLogAfterYears} years'
                action = functools.partial(_remove_path, currentPath)
            elif kind != '.tar.xz' and age > compressAfter:
                if dirName + '.tar.xz' in names:  # unpacked, perhaps one log only: it must not replace the archive
                    self.info(f'Skipping {currentPath} as its archive is there', callerStackDepth=3)
                    continue
                message = f'Compressing log dir {dirName} as it is older than {self.compressLogAfterMonths} months'
                action = functools.partial(compress_folder, currentPath, disable_colors=self.disable_colors, mode=self._log_dir_mode)
            else:
                continue
            if not os.access(currentPath, os.W_OK):
                if os.path.lexists(currentPath):  # else another program's cleanup has just taken it away
                    self.info(f'Skipping {currentPath} as it is not writable', callerStackDepth=3)
                continue
            if message:
                if kind != '.tar.xz' and _recently_written(currentPath, now):
                    self.info(f'Skipping {currentPath} as a file in it was modified within the last day', callerStackDepth=3)
                    continue
                self._tell(message)
            tasks.append((currentPath, action))
        return tasks

    def _tell(self, message, level='info'):
        """Say what the cleanup does: in the log, and on stderr unless the printout is suppressed."""
        self.log_with_caller_info(level, message, callerStackDepth=2)
        if not self.suppressPrintout:
            self._diagnose(message, level)

    def _run_cleanup_tasks(self, tasks):
        for path, action in tasks:
            try:
                action()
            except Exception as e:
                message = f'Log cleanup failed for {path}: {e}'
                self._diagnose(message)
                self.log_with_caller_info('error', message, callerStackDepth=2)

    def _scan_for_cleanup(self):
        """``_plan_cleanup()``, with a failure reported instead of raised."""
        try:
            return self._plan_cleanup()
        except Exception as e:
            self._diagnose(f'Failed to scan {self.logsDir} for old logs: {e}')
            return []

    def _start_background_cleanup(self, tasks=None):
        """Run log maintenance in a background thread.

        The constructor scans the folder itself and passes the ``tasks``, so a start with nothing to
        do leaves no thread running (a daemon that forks right after it forks no thread). The record
        that crosses midnight passes none, and the thread scans: that record can be a signal
        handler's, run inside whatever its thread was doing (a stdout write, a lock).
        """
        try:
            # Not a daemon, whatever thread starts it: interpreter exit waits for an archive in progress to finish.
            # Not for one an atexit callback's record starts at midnight (exit waited for threads before the
            # callbacks): exit cuts it, leaving the day-folder, logs intact, in its .compressing-<pid> claim. Once
            # the claim is _STALE_SECONDS old, a later cleanup judges it by its day's age, as any day-folder:
            # archived once past compressLogAfterMonths (deleted past deleteLogAfterYears).
            _start_thread(threading.Thread(target=self._background_cleanup, args=(tasks,), name='teeLogger-cleanup', daemon=False))
        except Exception as e:  # out of threads: the next start or midnight tries again
            self._diagnose(f'Failed to start the cleanup of {self.logsDir} ({e})')

    def _background_cleanup(self, tasks):
        self._run_cleanup_tasks(self._scan_for_cleanup() if tasks is None else tasks)

    def cleanup_old_logs(self):
        """Compress or delete day-folders under ``logsDir`` based on age settings (blocking)."""
        self._run_cleanup_tasks(self._scan_for_cleanup())

    def log_with_caller_info(self, level, msg, callerStackDepth=..., exc_info=False):
        """Write ``msg`` at ``level`` with abbreviated caller file/line metadata.

        ``level`` is a name that ``logging`` knows, in any case (``'error'``, ``'WARN'``), or a number (``logging.ERROR``);
        anything else is INFO. ``exc_info=True`` appends the traceback of the exception being handled.
        """
        if self.noLog:
            return
        if callerStackDepth is ...:
            callerStackDepth = self.callerStackDepth
        filename, lineno = getCallerInfo(i=callerStackDepth)
        extra = {'callerFileLocation': abbreviate_filename(filename, lineno, target_length=self.fileDescriptorLength)}
        self.logger.log(_LOG_LEVELS.get(level) or _level_number(level), msg, extra=extra, exc_info=exc_info)

    def teeok(self, msg, callerStackDepth=...):
        """Print ``msg`` in green and log it at info level."""
        self.log_with_caller_info('info', msg=msg, callerStackDepth=callerStackDepth)
        if not self.suppressPrintout:
            printWithColor(msg, 'okgreen',disable_colors=self.disable_colors)

    def printTable(self, data, callerStackDepth=..., header=None):
        """Format ``data`` as a table, print it, and log it at info level."""
        tableStr = pretty_format_table(data, header=header)
        self.log_with_caller_info('info', msg='\n' + tableStr, callerStackDepth=callerStackDepth)
        if not self.suppressPrintout:
            printWithColor(tableStr, 'info',disable_colors=self.disable_colors)

    def ok(self, msg, callerStackDepth=...):
        """Log ``msg`` at info level without printing to stdout."""
        self.log_with_caller_info('info', msg=msg, callerStackDepth=callerStackDepth)

    def teeprint(self, msg, callerStackDepth=...):
        """Print ``msg`` and log it at info level."""
        self.log_with_caller_info('info', msg=msg, callerStackDepth=callerStackDepth)
        if not self.suppressPrintout:
            printWithColor(msg, 'info',disable_colors=self.disable_colors)

    def info(self, msg, callerStackDepth=...):
        """Log ``msg`` at info level without printing to stdout."""
        self.log_with_caller_info('info', msg=msg, callerStackDepth=callerStackDepth)

    def teedebug(self, msg, callerStackDepth=...):
        """Print ``msg`` and log it at debug level."""
        self.teelog(msg, 'debug', callerStackDepth=callerStackDepth)

    def debug(self, msg, callerStackDepth=...):
        """Log ``msg`` at debug level without printing to stdout."""
        self.log_with_caller_info('debug', msg, callerStackDepth=callerStackDepth)

    def teewarning(self, msg, callerStackDepth=...):
        """Print ``msg`` as a warning and log it at warning level."""
        self.teelog(msg, 'warning', callerStackDepth=callerStackDepth)

    def warning(self, msg, callerStackDepth=...):
        """Log ``msg`` at warning level without printing to stdout."""
        self.log_with_caller_info('warning', msg, callerStackDepth=callerStackDepth)

    def teeerror(self, msg, callerStackDepth=...):
        """Print ``msg`` as an error and log it at error level."""
        self.log_with_caller_info('error', msg, callerStackDepth=callerStackDepth)
        if not self.suppressPrintout:
            printWithColor(msg, 'error',disable_colors=self.disable_colors)

    def error(self, msg, callerStackDepth=...):
        """Log ``msg`` at error level without printing to stdout."""
        self.log_with_caller_info('error', msg, callerStackDepth=callerStackDepth)

    def teecritical(self, msg, callerStackDepth=...):
        """Print ``msg`` as critical and log it at critical level."""
        self.teelog(msg, 'critical', callerStackDepth=callerStackDepth)

    def critical(self, msg, callerStackDepth=...):
        """Log ``msg`` at critical level without printing to stdout."""
        self.log_with_caller_info('critical', msg, callerStackDepth=callerStackDepth)

    def teeexception(self, msg, callerStackDepth=...):
        """Print ``msg`` with a one-line summary of the exception being handled, and
        log it at error level with the full traceback."""
        self.log_with_caller_info('error', msg, callerStackDepth=callerStackDepth, exc_info=True)
        if not self.suppressPrintout:
            printWithColor(_with_exception_summary(msg), 'error', disable_colors=self.disable_colors)

    def exception(self, msg, callerStackDepth=...):
        """Log ``msg`` at error level with the traceback of the exception being handled."""
        self.log_with_caller_info('error', msg, callerStackDepth=callerStackDepth, exc_info=True)

    def teelog(self, msg, level, callerStackDepth=...):
        """Print ``msg`` with ``level`` styling and log at ``level`` (see ``log_with_caller_info``)."""
        self.log_with_caller_info(level, msg, callerStackDepth=callerStackDepth)
        if not self.suppressPrintout:
            printWithColor(msg, level,disable_colors=self.disable_colors)


    def log(self, msg, level, callerStackDepth=...):
        """Log ``msg`` at the given ``level`` (see ``log_with_caller_info``) without printing to stdout."""
        self.log_with_caller_info(level, msg, callerStackDepth=callerStackDepth)

if __name__ == '__main__':
    import argparse
    import doctest

    parser = argparse.ArgumentParser(description='Tee_Logger module utilities')
    parser.add_argument('-V', '--version', action='version',
                        version=f'Tee_Logger {version} by {__author__}')
    parser.add_argument('--test', action='store_true', help='run doctests')
    args = parser.parse_args()
    if args.test:
        results = doctest.testmod(verbose='-v')
        raise SystemExit(1 if results.failed else 0)
    print(f'Tee_Logger {version} by {__author__}')