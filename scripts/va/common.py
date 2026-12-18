"""Shared helpers for the video-analysis scripts (spec section 10, WP0).

Conventions
- Time: integer milliseconds internally. Public time helpers take and return SECONDS unless
  the name ends in ``_ms``. JSON stores seconds with 3 decimals (``ms_to_s``).
- Files: UTF-8, "\\n" newlines, written atomically (temp file in the same folder + os.replace;
  ``atomic_create_bytes`` only where no file is, never over one).
- Paths written to JSON/MD use forward slashes (``as_posix``); callers make them absolute.
- Nothing here touches the console or the filesystem at import time.
"""
from __future__ import annotations

import errno
import io
import json
import math
import os
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any

from . import NAMES, WORKSPACE_DEFAULT_NAME, WORKSPACE_ENV

__all__ = [
    "AmbiguousPathError",
    "CRASH_SIGNALS",
    "WINDOWS_CRASHES",
    "as_posix",
    "atomic_create_bytes",
    "atomic_write_bytes",
    "batch_filename",
    "batch_id",
    "before_crash_dump",
    "crash_name",
    "crash_of",
    "cue_id",
    "dumps_json",
    "ended_by",
    "fmt_hhmmss_compact",
    "fmt_hms",
    "frame_filename",
    "frame_id",
    "is_appledouble",
    "ms_to_s",
    "nfc_casefold",
    "one_line",
    "parse_time",
    "parse_time_ms",
    "path_id",
    "read_json",
    "resolve_unicode_path",
    "resolve_unicode_paths",
    "s_to_ms",
    "setup_console",
    "signal_name",
    "slugify",
    "video_title",
    "workspace_home",
    "write_json",
    "write_text",
]


# --- console ---------------------------------------------------------------------------

def setup_console(*, ascii_only: bool = False) -> None:
    """Make stdout/stderr UTF-8 with "\\n" newlines (the Windows console is cp1252).

    ``ascii_only=True`` (for consoles that re-decode output, the ``--ascii`` flag) writes
    ASCII with backslash escapes instead. Idempotent; streams without ``reconfigure``
    (or already closed) are left alone.
    """
    encoding, errors = ("ascii", "backslashreplace") if ascii_only else ("utf-8", "replace")
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding=encoding, errors=errors, newline="\n")
        except (ValueError, OSError, io.UnsupportedOperation):
            pass


# --- files -----------------------------------------------------------------------------

_REPLACE_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)
# Windows' os.rename refuses an existing target (FileExistsError); POSIX's replaces it, so there a hard
# link, which refuses one too, publishes a new file (atomic_create_bytes)
_RENAME_REPLACES = os.name != "nt"


def _replace_with_retry(src: str, dst: Path, move: Any = None) -> None:
    """os.replace (or ``move``, such as os.rename) with a short backoff: antivirus, the indexer
    or an open viewer can hold a file for a moment on Windows (spec section 8, item 8)."""
    move = move or os.replace
    for delay in _REPLACE_DELAYS:
        try:
            move(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    move(src, dst)


def atomic_write_bytes(path: str | os.PathLike, data: bytes) -> Path:
    """Write ``data`` to ``path`` atomically: readers see the old file or the new one, never
    a partial one. Creates missing parent folders. Returns the path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + target.name[:40] + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        _replace_with_retry(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def _unlink_quietly(path: str | os.PathLike) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _open_new(path: str | os.PathLike) -> int:
    """A file that must not exist yet, opened for binary writing with the mode of a plain create
    (0o644 less the umask)."""
    return os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o644)


def atomic_create_bytes(path: str | os.PathLike, data: bytes) -> Path:
    """Create ``path`` with ``data``, whole or not at all, and never over a file: FileExistsError
    when one is there or appears meanwhile, and it is kept. The bytes go to a temp file in the
    same folder (``.<name>.<random>.tmp``), published by a rename that refuses an existing name
    (Windows) or by a hard link (POSIX), so a full disk, Ctrl+C or a killed process leave no
    partial file under ``path``. A volume without hard links (exFAT, FAT, some network shares)
    gets an exclusive create instead, which removes what it wrote when the write fails. The
    folder must exist. Not mkstemp: its file is private (0o600), and on Windows, in a folder that
    refuses new files, the mkstemp of an older Python keeps trying names and ends with
    FileExistsError, which would read as a file that appeared. Returns the path."""
    target = Path(path)
    tmp = os.path.join(target.parent, f".{target.name[:40]}.{os.urandom(6).hex()}.tmp")
    try:
        fd = _open_new(tmp)
    except FileExistsError as exc:      # 48 random bits: only a broken random source gets here
        raise OSError(f"temporary name already taken: {tmp}") from exc
    linked = False
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if not _RENAME_REPLACES:
            _replace_with_retry(tmp, target, os.rename)
            return target
        try:
            os.link(tmp, target)
            linked = True
        except FileExistsError:
            raise
        except OSError:
            pass                        # no hard links on this volume: the exclusive create below
    except BaseException:
        _unlink_quietly(tmp)
        raise
    _unlink_quietly(tmp)                # after the link, the bytes stay under ``target``
    if not linked:
        fd = _open_new(target)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        except BaseException:
            _unlink_quietly(target)     # created just above (O_EXCL): never someone else's file
            raise
    return target


def write_text(path: str | os.PathLike, text: str) -> Path:
    """Write ``text`` as UTF-8, exactly as given (no newline translation), atomically."""
    return atomic_write_bytes(path, text.encode("utf-8"))


def dumps_json(obj: Any, *, line: bool = False) -> str:
    """Serialize like every JSON file of the skill: UTF-8 text (ensure_ascii=False),
    insertion order, allow_nan=False (NaN/inf raise ValueError).

    Default: indent=1 plus a final "\\n" (files). ``line=True``: one compact line with no
    final newline (the prepare.py stdout JSON).
    """
    if line:
        return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return json.dumps(obj, ensure_ascii=False, indent=1, allow_nan=False) + "\n"


def write_json(path: str | os.PathLike, obj: Any) -> Path:
    """Write ``obj`` as deterministic JSON (see ``dumps_json``), atomically. Equal inputs
    give byte-identical files. On a serialization error nothing is written."""
    return write_text(path, dumps_json(obj))


def read_json(path: str | os.PathLike) -> Any:
    """Read a JSON file (UTF-8; a BOM written by other tools is tolerated)."""
    return json.loads(Path(path).read_bytes().decode("utf-8-sig"))


# --- child processes ---------------------------------------------------------------------

CRASH_SIGNALS = frozenset({"SIGABRT", "SIGSEGV", "SIGBUS", "SIGILL", "SIGFPE", "SIGTRAP"})   # a process's own crash
# what a Windows process that crashed exits with: the NTSTATUS of an exception nothing handled, or of a fail-fast
WINDOWS_CRASHES = {0xC0000005: "access violation", 0xC000001D: "illegal instruction",
                   0xC0000094: "integer division by zero", 0xC00000FD: "stack overflow", 0xC0000374: "heap corruption",
                   0xC0000409: "fail-fast, as abort() can end", 0x80000003: "breakpoint"}
WINDOWS = os.name == "nt"        # where abort() ends a process with exit 3, not SIGABRT (tests set it)


def signal_name(returncode: Any) -> str | None:
    """The signal that ended a child process: POSIX gives it as a negative return code (-6: SIGABRT). None for an
    exit code (Windows' are never negative)."""
    if isinstance(returncode, bool) or not isinstance(returncode, int) or returncode >= 0:
        return None
    import signal
    try:
        return signal.Signals(-returncode).name
    except ValueError:
        return f"signal {-returncode}"


def crash_name(returncode: Any) -> str | None:
    """The crash that ended a child process: on POSIX a signal of CRASH_SIGNALS (a negative return code: -6 is
    SIGABRT); on Windows the NTSTATUS of a crash ("0xC0000005, access violation"), past any POSIX exit status (they
    end at 255), so both read the same everywhere. None for any other end."""
    if isinstance(returncode, bool) or not isinstance(returncode, int):
        return None
    status = returncode & 0xFFFFFFFF
    if status in WINDOWS_CRASHES:
        return f"0x{status:08X}, {WINDOWS_CRASHES[status]}"
    name = signal_name(returncode)
    return name if name in CRASH_SIGNALS else None


CRASH_DUMP = ("Fatal Python error:", "Windows fatal exception:")   # the first line of faulthandler's dump


def crash_of(returncode: Any, output: str | list[str] | None) -> str | None:
    """The crash that ended a child process, from its return code and its ``output`` (text or lines): crash_name,
    or on Windows an exit 3 that faulthandler's dump comes with: abort() ends a process so there, after the dump of
    its SIGABRT handler (transcribe.py's own exit 3, an environment that does not load, writes none)."""
    crash = crash_name(returncode)
    if crash or not (WINDOWS and returncode == 3):
        return crash
    lines = output.splitlines() if isinstance(output, str) else (output or [])
    return "exit 3, an abort" if any(line.lstrip().startswith(CRASH_DUMP) for line in lines) else None


def before_crash_dump(lines: list[str]) -> list[str]:
    """``lines`` of the output of a process that crashed, up to faulthandler's dump (its "Fatal Python error: ..."
    and the stacks of the threads, which stay in the log): what the process said last."""
    cut = [i for i, line in enumerate(lines) if line.lstrip().startswith(CRASH_DUMP)]
    return lines[:cut[-1]] if cut else lines


def ended_by(returncode: Any, crash: str | None = None) -> str | None:
    """How a child process ended when it did not exit by itself: ``crashed (SIGSEGV)``, ``was killed (SIGKILL:
    ...)`` or ``was stopped from outside (SIGTERM)``; None for an exit code. ``crash``: the crash crash_of found in
    its output (a Windows abort's exit 3)."""
    crash = crash or crash_name(returncode)
    if crash:
        return f"crashed ({crash})"
    name = signal_name(returncode)
    if name == "SIGKILL":
        return "was killed (SIGKILL: by the system, short of memory, or from outside)"
    return f"was stopped from outside ({name})" if name else None


# --- time --------------------------------------------------------------------------------

def _check_number(t: Any) -> float:
    if isinstance(t, bool) or not isinstance(t, (int, float)):
        raise TypeError(f"expected a number of seconds, got {type(t).__name__}: {t!r}")
    if not math.isfinite(t):
        raise ValueError(f"time must be finite, got {t!r}")
    return t


def s_to_ms(t: float) -> int:
    """Seconds -> integer milliseconds (half away from zero)."""
    t = _check_number(t)
    ms = int(math.floor(abs(t) * 1000.0 + 0.5))
    return -ms if t < 0 else ms


def ms_to_s(ms: int | float) -> float:
    """Milliseconds -> seconds with 3 decimals, as stored in JSON."""
    ms = _check_number(ms)
    return round(math.floor(ms + 0.5) / 1000.0, 3)


def fmt_hms(t: float, dec: int = 1) -> str:
    """Seconds -> "HH:MM:SS.d" (hours always shown, never truncated past 99).

    ``dec`` 1..3 rounds half-up at that decimal (00:02:58.697 -> "00:02:58.7").
    ``dec=0`` truncates to the whole second, like a clock reading and like
    ``fmt_hhmmss_compact`` (544.512 -> "00:09:04").
    """
    ms = s_to_ms(t)
    sign = "-" if ms < 0 else ""
    ms = abs(ms)
    if dec <= 0:
        secs, frac, dec = ms // 1000, 0, 0
    else:
        dec = min(int(dec), 3)
        scale = 10 ** dec
        div = 1000 // scale
        units = (ms + div // 2) // div
        secs, frac = divmod(units, scale)
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    out = f"{sign}{h:02d}:{m:02d}:{s:02d}"
    return f"{out}.{frac:0{dec}d}" if dec else out


def fmt_hhmmss_compact(t: float) -> str:
    """Seconds -> "HHMMSS" of the whole second (floored), for frame file names."""
    ms = s_to_ms(t)
    if ms < 0:
        raise ValueError(f"negative time: {t!r}")
    h, rem = divmod(ms // 1000, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}{m:02d}{s:02d}"


_CLOCK_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[.,](\d+))?$")
_SECONDS_RE = re.compile(r"^(\d+)(?:[.,](\d+))?$")


def _fraction_ms(frac: str | None) -> int:
    if not frac:
        return 0
    if len(frac) <= 3:
        return int(frac.ljust(3, "0"))  # "5" -> 500 ms (padded to the right)
    num, den = int(frac) * 1000, 10 ** len(frac)
    return (2 * num + den) // (2 * den)  # round half-up to the millisecond


def parse_time_ms(value: str | int | float) -> int:
    """Parse "[HH:]MM:SS[.mmm]" or plain seconds ("90", "90.5") -> integer milliseconds.

    Accepts "," as the decimal separator, 1-3 fraction digits padded to the right (more are
    rounded), any number of hour digits and an optional leading sign. Minutes and seconds
    must be below 60 in clock form. Numbers are taken as seconds. Raises ValueError.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return s_to_ms(value)
    if not isinstance(value, str):
        raise TypeError(f"expected str or number, got {type(value).__name__}")
    s = value.strip()
    sign = 1
    if s and s[0] in "+-":
        sign = -1 if s[0] == "-" else 1
        s = s[1:].strip()
    m = _CLOCK_RE.match(s)
    if m:
        hours, minutes, seconds = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
        if minutes >= 60 or seconds >= 60:
            raise ValueError(f"minutes and seconds must be < 60: {value!r}")
        return sign * (((hours * 60 + minutes) * 60 + seconds) * 1000 + _fraction_ms(m.group(4)))
    m = _SECONDS_RE.match(s)
    if m:
        return sign * (int(m.group(1)) * 1000 + _fraction_ms(m.group(2)))
    raise ValueError(f"invalid time {value!r}: use [HH:]MM:SS[.mmm] or seconds")


def parse_time(value: str | int | float) -> float:
    """Like ``parse_time_ms`` but returns seconds (3 decimals)."""
    return ms_to_s(parse_time_ms(value))


# --- names ---------------------------------------------------------------------------------

_TEAMS_STAMP_RE = re.compile(r"(?<![0-9])([0-9]{8})[_ ]([0-9]{6})(?![0-9])")
_SLUG_DROP = dict.fromkeys(map(ord, "\u2019\u2018\u201c\u201d'\"`"), None)
_SLUG_SEP_RE = re.compile(r"[^a-z0-9]+")


def _slug_base(text: str) -> str:
    return _SLUG_SEP_RE.sub("-", text.translate(_SLUG_DROP).lower()).strip("-")


def _cut_at_hyphen(slug: str, max_len: int) -> str:
    if len(slug) <= max_len:
        return slug
    if slug[max_len] == "-":
        return slug[:max_len].rstrip("-")
    cut = slug.rfind("-", 0, max_len)
    return (slug[:cut] if cut > 0 else slug[:max_len]).rstrip("-")


def slugify(stem: str, max_len: int = 24) -> str:
    """ASCII slug for folder names (spec section 1).

    NFKD, drop combining marks and quotes (’ ‘ “ ” ' " `), lowercase, runs of [^a-z0-9] -> "-",
    cut to ``max_len`` chars at a "-". A Teams stamp ``yyyymmdd_hhmmss`` (or with a space)
    is appended as "-yyyymmdd-hhmmss"; the base is then the text before the stamp (the text
    after it is the suffix Teams adds in the language of its interface: "Meeting Recording",
    or "Gravação de Reunião" in Portuguese), or the text after it when nothing comes before.
    Empty result -> "video". At most max_len + 16 chars.
    """
    text = unicodedata.normalize("NFKD", str(stem))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    stamp = _TEAMS_STAMP_RE.search(text)
    if stamp:
        suffix = f"-{stamp.group(1)}-{stamp.group(2)}"
        base = _slug_base(text[: stamp.start()]) or _slug_base(text[stamp.end():])
    else:
        suffix, base = "", _slug_base(text)
    base = _cut_at_hyphen(base, max_len)
    slug = f"{base}{suffix}" if base else suffix.lstrip("-")
    return slug or "video"


def frame_id(n: int, total: int = 0) -> str:
    """1-based frame id: "F0001"; 5 digits when the video has more than 9,999 frames."""
    width = 5 if max(n, total) > 9999 else 4
    return f"F{n:0{width}d}"


def frame_filename(n: int, captured_at: float, total: int = 0) -> str:
    """"F0041_000254.jpg": frame id + HHMMSS of captured_at (seconds, floored)."""
    return f"{frame_id(n, total)}_{fmt_hhmmss_compact(captured_at)}.jpg"


def cue_id(n: int) -> str:
    return NAMES["cue_id"].format(n=n)


def batch_id(n: int) -> str:
    return NAMES["batch_id"].format(n=n)


def batch_filename(kind: str, n: int) -> str:
    """``kind`` is "batch_md", "batch_json" or "sheet": batch_filename("sheet", 3) -> "sheet_003.jpg"."""
    if kind not in ("batch_md", "batch_json", "sheet"):
        raise ValueError(f"unknown batch file kind: {kind!r}")
    return NAMES[kind].format(NNN=f"{n:03d}")


# Control characters (category Cc: line feed, carriage return, tab, NUL, ESC, NEL...) plus the Unicode line
# and paragraph separators. Every character that str.splitlines() takes for the end of a line is one of them.
_CONTROL_RUN_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def one_line(text: str) -> str:
    """``text`` on one line: each run of control characters and line breaks becomes one space.

    For a text that comes from outside (a file name: on macOS and Linux it can hold a line break)
    and goes into a file the agents read, where a line of its own would pass for one of ours
    (a frame header, a section). Nothing else changes: a text without such characters comes
    back as it is."""
    return _CONTROL_RUN_RE.sub(" ", text)


def video_title(path: str | os.PathLike) -> str:
    """Display title: the file stem in NFC (the on-disk name may be NFD), on one line (``one_line``)."""
    return one_line(unicodedata.normalize("NFC", Path(path).stem))


def nfc_casefold(text: str) -> str:
    """Sort/compare key used everywhere (scandir order is not guaranteed)."""
    return unicodedata.normalize("NFC", text).casefold()


def is_appledouble(name: str) -> bool:
    """True for a file name that starts with "._": the AppleDouble file that macOS writes next to each file
    it copies to a volume without extended attributes (exFAT, FAT, a network share). It holds metadata under
    the name and the extension of the real file, and is never a video, subtitles or a role: folder listings
    and wildcards leave it out."""
    return name.startswith("._")


# --- paths ---------------------------------------------------------------------------------

class AmbiguousPathError(ValueError):
    """More than one existing path matches; ``matches`` lists them (sorted)."""

    def __init__(self, path: str | os.PathLike, matches: list[Path]):
        self.path = os.fspath(path)
        self.matches = list(matches)
        shown = ", ".join(as_posix(m) for m in self.matches[:5])
        more = f" (+{len(self.matches) - 5})" if len(self.matches) > 5 else ""
        super().__init__(f"{len(self.matches)} paths match {self.path!r}: {shown}{more}")


_QUOTE_FOLD = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u2032": "'", "\u00b4": "'",
                             "`": "'", "\u201c": '"', "\u201d": '"', "\u2033": '"'})
_SPACE_RUN_RE = re.compile(r"\s+")


def _key_nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def _key_quotes(name: str) -> str:
    return nfc_casefold(name).translate(_QUOTE_FOLD)


def _key_spaces(name: str) -> str:
    return _SPACE_RUN_RE.sub(" ", _key_quotes(name)).strip()


# Tried in order, only when the literal name is missing: NFC/NFD difference, then case,
# then curly vs straight quotes, then runs of spaces ("team  meetings").
_NAME_KEYS = (_key_nfc, nfc_casefold, _key_quotes, _key_spaces)
_GLOB_KEYS = (nfc_casefold, _key_quotes)


def _has_glob(text: str) -> bool:
    return "*" in text or "?" in text


def _glob_regex(pattern: str) -> re.Pattern[str]:
    # Only "*" and "?" are wildcards; "[" and "]" stay literal ("[KPI] ..." names exist).
    return re.compile("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern), re.DOTALL)


def _list_dir(folder: Path, denied: list[PermissionError] | None = None) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return [e.name for e in entries]
    except PermissionError as exc:
        if denied is not None:  # the folder is there and the system refuses to list it: not an empty folder
            exc.filename = exc.filename or str(folder)
            denied.append(exc)
        return []
    except OSError:
        return []


def _match_component(folder: Path, part: str, denied: list[PermissionError] | None = None) -> list[Path]:
    names = _list_dir(folder, denied)
    if not names:
        return []
    if _has_glob(part):
        names = [n for n in names if not is_appledouble(n)]  # a wildcard never selects the metadata files of macOS
        for key in _GLOB_KEYS:
            rx = _glob_regex(key(part))
            hits = [n for n in names if rx.fullmatch(key(n))]
            if hits:
                return [folder / n for n in hits]
        return []
    for key in _NAME_KEYS:
        wanted = key(part)
        hits = [n for n in names if key(n) == wanted]
        if hits:
            return [folder / n for n in hits]
    return []


def _same_entry(a: Path, b: Path) -> bool:
    """Whether the two paths are one file or folder (same device and inode; a link is not followed)."""
    try:
        return os.path.samestat(os.lstat(a), os.lstat(b))
    except OSError:
        return False


def _stored_name(folder: Path, name: str) -> str:
    """``name``, which exists in ``folder``, as the folder lists it. APFS also opens an entry typed in
    another case or Unicode normalization, and NTFS one typed in another case; the typed spelling would
    then go into the titles and the JSON files. The entry taken is equal to ``name`` by NFC.casefold (so
    the video key stays the same) and is the one that ``name`` opens (NTFS keeps an NFC and an NFD name
    apart). Without exactly one such entry, or when the folder cannot be listed, ``name`` stays."""
    names = _list_dir(folder)
    if not names or name in names:
        return name
    wanted = nfc_casefold(name)
    hits = [n for n in names if nfc_casefold(n) == wanted and _same_entry(folder / n, folder / name)]
    return hits[0] if len(hits) == 1 else name


def _stored_path(path: Path) -> Path:
    """``path`` (absolute, existing) with each component as its folder lists it (``_stored_name``);
    ``path`` itself when it is already spelled so."""
    stored = Path(path.anchor)
    for part in path.parts[1:]:
        stored = stored / _stored_name(stored, part)
    return path if stored.parts == path.parts else stored


def resolve_unicode_paths(p: str | os.PathLike, *, denied: list[PermissionError] | None = None) -> list[Path]:
    """All existing paths matching ``p`` (spec section 8, item 4), as absolute paths with the
    names exactly as stored on disk (possibly NFD), sorted by NFC.casefold (then by the name
    itself, so that names that differ only in case keep one order).

    The literal path wins when it exists, with each component as its folder lists it (on macOS
    and Windows a path typed in another case exists too, and on macOS one typed in NFC for an NFD
    name; see ``_stored_name``). Otherwise each component is matched against the
    folder entries, trying: same NFC text, NFC.casefold, curly/straight quotes folded, runs
    of whitespace collapsed. A component containing "*" or "?" is a glob (used only because
    the literal path is missing); "[" and "]" are always literal, and a glob never matches an
    AppleDouble file of macOS (``is_appledouble``). Returns [] if nothing matches
    (also for an empty string, which would otherwise mean the current folder).

    A folder that had to be listed and that the system refuses to list (no read permission, the
    privacy protection of macOS) counts as an empty one. ``denied`` receives the PermissionError
    (``filename``: the folder) of each such folder that ``p`` names, so that a caller can tell "nothing
    matches" from "could not look". The folders that a wildcard selected are not reported: the system
    folders at the root of a disk always refuse.
    """
    if not os.fspath(p).strip():
        return []
    absolute = os.path.abspath(os.path.expanduser(os.fspath(p)))
    if not _has_glob(absolute) and os.path.lexists(absolute):
        return [_stored_path(Path(absolute))]
    path = Path(absolute)
    current = [Path(path.anchor)]
    globbed = False  # after a wildcard, the folders are the ones it selected, not the ones ``p`` names
    for part in path.parts[1:]:
        found: list[Path] = []
        for folder in current:
            literal = folder / part
            if not _has_glob(part) and os.path.lexists(literal):
                found.append(folder / _stored_name(folder, part))
            else:
                found.extend(_match_component(folder, part, None if globbed else denied))
        current = list(dict.fromkeys(found))
        if not current:
            return []
        globbed = globbed or _has_glob(part)
    return sorted(current, key=lambda q: (nfc_casefold(str(q)), str(q)))


def resolve_unicode_path(p: str | os.PathLike) -> Path:
    """The single existing path matching ``p`` (see ``resolve_unicode_paths``).
    Raises FileNotFoundError when nothing matches, AmbiguousPathError when several do."""
    matches = resolve_unicode_paths(p)
    if not matches:
        raise FileNotFoundError(errno.ENOENT, "no such file or folder (also tried Unicode/case/quote variants)", os.fspath(p))
    if len(matches) > 1:
        raise AmbiguousPathError(p, matches)
    return matches[0]


def as_posix(p: str | os.PathLike) -> str:
    """Path -> string with forward slashes ("C:\\\\a\\\\b" -> "C:/a/b"). No filesystem access,
    no normalization: pass an absolute path to get an absolute result."""
    return os.fspath(p).replace("\\", "/")


def path_id(path: str | os.PathLike) -> tuple[int, int] | str:
    """What tells whether two paths are one file or folder. For a path that exists, the file system's
    own identity (device and file number): the letter case, the Unicode form of an accent, a Windows
    short name or a second mount of the same disk do not make two folders of one. For a path that does
    not exist, its text, case-folded where the file system usually ignores the case (Windows, macOS).
    A link counts as what it leads to."""
    try:
        st = os.stat(path)
        if st.st_ino:   # 0 on a file system without file numbers: the text then
            return (st.st_dev, st.st_ino)
    except (OSError, ValueError):
        pass
    text = unicodedata.normalize("NFC", os.path.normcase(os.fspath(path)))
    return text.casefold() if sys.platform in ("win32", "darwin") else text


def workspace_home(cli_value: str | os.PathLike | None = None) -> Path:
    """Workspace root: ``cli_value`` (--home), else env VIDEO_ANALYSIS_HOME, else
    ~/video-analysis (spec section 2: "--home PATH, default: env
    VIDEO_ANALYSIS_HOME or %USERPROFILE%\\video-analysis"; ``~`` is %USERPROFILE% on Windows and
    HOME on macOS and Linux, where a USERPROFILE does not count). Blank values and surrounding
    double quotes are ignored. Returned absolute; nothing is created."""
    cli = os.fspath(cli_value).strip().strip('"').strip() if cli_value is not None else ""
    env = os.environ.get(WORKSPACE_ENV, "").strip().strip('"').strip()
    if cli:
        value = cli
    elif env:
        value = env
    else:
        value = os.path.join(os.path.expanduser("~"), WORKSPACE_DEFAULT_NAME)
    return Path(os.path.abspath(os.path.expanduser(value)))
