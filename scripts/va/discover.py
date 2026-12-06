"""Input expansion and same-basename VTT matching (spec section 8, items 4-5; plan, item 5).

- ``expand_inputs``: files, folders (non-recursive by default) and globs (``*``/``?`` only, used
  only when the literal path is missing; ``[`` and ``]`` are always literal) -> video paths as
  stored on disk (possibly NFD), deduplicated by the identity of the file on disk (not by the name:
  ``Lesson.mp4`` and ``lesson.mp4`` are two videos on Linux), in input order (folder contents sorted by
  NFC.casefold). Outside Windows, a video with a backslash in its path is refused (``has_backslash``).
- ``find_vtt``: the strict rule. The subtitle has the same stem as the video (compared with
  NFC.casefold) and the ``.vtt`` extension, in the same folder. Nothing is renamed.
- ``vtt_candidates`` / ``rename_suggestion``: what to show when the rule fails: stems that are a
  prefix of the video stem (the Teams "<name>-YYYYMMDD_HHMMSS-Meeting Recording" pattern, with the
  suffix in the language of Teams: "Gravação de Reunião" in Portuguese), stems that start with the
  video stem ("<video>.en.vtt"), and difflib ratio >= 0.6; plus a
  ``Rename-Item -LiteralPath '<path>' -NewName '<name>'`` line for PowerShell (``mv -n`` on macOS).
- The AppleDouble files of macOS (``._<name>``, ``common.is_appledouble``) are never videos or
  subtitles: folder listings, globs and the subtitle lookup leave them out.
- A folder the system refuses to list (no read permission, the privacy protection of macOS) is not
  an empty folder: ``expand_inputs`` reports it (``permission_denied``), and ``find_vtt``,
  ``vtt_candidates`` and ``match_vtts`` raise PermissionError, with the folder as ``filename``.

Pure functions: no printing, no exceptions for missing inputs (callers decide the error).
"""
from __future__ import annotations

import contextlib
import difflib
import os
import stat
from pathlib import Path

from .common import AmbiguousPathError, is_appledouble, nfc_casefold, resolve_unicode_paths

__all__ = [
    "VIDEO_EXTS", "VTT_EXT", "expand_inputs", "find_vtt", "vtt_candidates", "rename_suggestion",
    "ps_quote", "sh_quote", "match_vtts", "missing_vtt_detail", "is_video_name", "has_backslash",
]

VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts", ".flv")
VTT_EXT = ".vtt"
SIMILARITY_MIN = 0.6
MAX_CANDIDATES = 5

# PowerShell treats all of these as single quotes: inside a '...' literal each must be doubled.
_PS_SINGLE_QUOTES = ("'", "\u2018", "\u2019", "\u201a", "\u201b")


def is_video_name(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXTS


def _scan(folder: Path) -> list[os.DirEntry]:
    """The entries of ``folder``; [] when it is not there or is not a folder. PermissionError
    (``filename``: the folder) when the system refuses to list it: that is not an empty folder."""
    try:
        with os.scandir(folder) as it:
            return list(it)
    except PermissionError as exc:
        exc.filename = exc.filename or str(folder)
        raise
    except OSError:
        return []


def _videos_in(folder: Path, recursive: bool) -> list[Path]:
    """The videos of ``folder`` (with ``recursive``, of its subfolders too), each folder sorted by
    NFC.casefold. PermissionError when ``folder`` cannot be listed; a subfolder that cannot is skipped
    (the system folders at the root of a disk always refuse)."""
    found: list[Path] = []
    entries = sorted(_scan(folder), key=lambda e: (nfc_casefold(e.name), e.name))
    subdirs = []
    for e in entries:
        try:
            if e.is_file() and is_video_name(e.name) and not is_appledouble(e.name):
                found.append(Path(e.path))
            elif recursive and e.is_dir(follow_symlinks=False):
                subdirs.append(Path(e.path))
        except OSError:
            continue
    for sub in subdirs:
        with contextlib.suppress(PermissionError):
            found.extend(_videos_in(sub, True))
    return found


def _file_key(path: Path, st: os.stat_result | None = None) -> tuple:
    """What makes two paths one video: the file on disk (device and inode), so that two spellings of
    a name, or a link and its target, count once, while ``Lesson.mp4`` and ``lesson.mp4`` stay two videos
    where the file system keeps them apart (Linux). Where the system gives no inode (0, on some
    network shares), or the file cannot be examined: the normalised path. ``st``: the ``os.stat`` of
    ``path``, when the caller has it. PermissionError when the system refuses to examine the file."""
    if st is None:
        try:
            st = os.stat(path)
        except PermissionError:
            raise
        except (OSError, ValueError):
            st = None
    if st is not None and st.st_ino:
        return ("file", st.st_dev, st.st_ino)
    return ("path", os.path.normcase(os.path.normpath(str(path))))


def _clean_entry(entry: str) -> str:
    s = str(entry).strip()
    for q in ('"', "'", "`"):
        if len(s) >= 2 and s[0] == q and s[-1] == q:
            s = s[1:-1].strip()
    return s


def has_backslash(path: str | os.PathLike, posix: bool | None = None) -> bool:
    """True for a path the skill cannot name: outside Windows, one with a backslash. There a backslash
    is an ordinary character of a file or folder name, but every path the skill writes has "/" only
    (``common.as_posix`` would turn it into "/"), so the JSON files would point to another file. On
    Windows it is a separator, and this is always False. ``posix``: None for the system this runs on."""
    return (posix if posix is not None else os.name != "nt") and "\\" in os.fspath(path)


def expand_inputs(entries: list[str], recursive: bool = False,
                  posix: bool | None = None) -> tuple[list[Path], list[dict]]:
    """Expand the INPUT list. Returns ``(videos, problems)``.

    ``problems`` items: ``{"input", "reason"}`` with reason ``"not_found"`` (nothing
    matches), ``"folder_without_videos"`` (a folder without video files) or ``"glob_without_videos"``.
    An entry that gave no video because the system refused to read a folder (to list it, or to examine
    the files in it) has reason ``"permission_denied"`` instead, with ``"path"`` (that folder) and
    ``"error"`` (what the system said). With ``recursive``, a subfolder that cannot be listed is skipped.
    A file listed twice (or matched by two entries, or reached under another spelling of its name or
    through a link) is kept once, at its first position (``_file_key``).
    An explicit file is accepted whatever its extension (ffprobe decides later).
    A video found but refused by ``has_backslash`` (``posix`` as there) is left out of ``videos`` and
    reported with reason ``"backslash"`` and its own path as ``input``.
    """
    videos: list[Path] = []
    seen: set[tuple] = set()
    problems: list[dict] = []

    def add(p: Path, st: os.stat_result | None = None) -> None:
        key = _file_key(p, st)
        if key not in seen:
            seen.add(key)
            videos.append(p)

    for raw in entries:
        entry = _clean_entry(raw)
        if not entry:
            continue
        has_glob = "*" in entry or "?" in entry
        refused: list[tuple[Path, PermissionError]] = []   # folders the system would not read, for this entry
        unlisted: list[PermissionError] = []
        try:
            matches = resolve_unicode_paths(entry, denied=unlisted)
        except (OSError, ValueError, AmbiguousPathError):
            matches = []
        if not matches:
            refused.extend((Path(exc.filename), exc) for exc in unlisted)
        matched = 0
        for m in matches:
            try:
                st = os.stat(m)
            except PermissionError as exc:
                refused.append((m.parent, exc))
                continue
            except (OSError, ValueError):
                continue  # neither a file nor a folder: a link to nothing, for example
            if stat.S_ISDIR(st.st_mode):
                if has_glob and len(matches) > 1:
                    continue  # a glob selects files; folders matched by it are ignored
                try:
                    vids = _videos_in(m, recursive)
                except PermissionError as exc:
                    refused.append((m, exc))
                    continue
                if not vids:
                    problems.append({"input": entry, "reason": "folder_without_videos"})
                for v in vids:
                    try:
                        add(v)
                    except PermissionError as exc:
                        refused.append((v.parent, exc))
                    else:
                        matched += 1
            elif stat.S_ISREG(st.st_mode):
                if has_glob and not is_video_name(m.name):
                    continue  # "C:/x/*" also matches the .vtt files
                matched += 1
                add(m, st)
        if refused and not matched:
            folder, exc = refused[0]
            problems.append({"input": entry, "reason": "permission_denied", "path": str(folder),
                             "error": exc.strerror or str(exc)})
        elif not matches:
            problems.append({"input": entry, "reason": "not_found"})
        elif has_glob and not matched and not any(p["input"] == entry for p in problems):
            problems.append({"input": entry, "reason": "glob_without_videos"})
    for v in [v for v in videos if has_backslash(v, posix)]:
        videos.remove(v)
        problems.append({"input": str(v), "reason": "backslash"})
    return videos, problems


def _stem_key(name: str) -> str:
    return nfc_casefold(os.path.splitext(name)[0])


def _vtts_in(folder: Path) -> list[Path]:
    """The ``.vtt`` files of ``folder``, without the AppleDouble ones. PermissionError as ``_scan``."""
    out = []
    for e in _scan(folder):
        try:
            if os.path.splitext(e.name)[1].lower() == VTT_EXT and not is_appledouble(e.name) and e.is_file():
                out.append(Path(e.path))
        except OSError:
            continue
    return sorted(out, key=lambda p: (nfc_casefold(p.name), p.name))


def _opens(path: Path) -> bool:
    try:
        with open(path, "rb"):
            return True
    except OSError:
        return False


def find_vtt(video: Path) -> Path | None:
    """Same-basename subtitle: exact NFC.casefold stem match with a ``.vtt`` extension, in the
    video's folder (one directory scan). A byte-identical stem wins when several match.

    The expected name, ``<stem>.vtt``, is tried directly before the folder is listed: a folder may let
    its files be read and refuse to be listed (the privacy protection of macOS, a folder without read
    permission). The listing still decides the result when it works, because it has the name as stored
    on disk. When it is refused, the subtitles found directly are returned if they open; without
    them, the PermissionError of the listing is raised, because "no subtitles" would be a guess."""
    video = Path(video)
    direct = video.parent / (video.stem + VTT_EXT)
    there = not is_appledouble(direct.name) and os.path.isfile(direct)
    try:
        vtts = _vtts_in(video.parent)
    except PermissionError:
        if there and _opens(direct):
            return direct
        raise
    want = _stem_key(video.name)
    hits = [p for p in vtts if _stem_key(p.name) == want]
    if not hits:
        return direct if there else None  # there and not listed: the listing is incomplete
    exact = [p for p in hits if os.path.splitext(p.name)[0] == video.stem]
    return ([p for p in exact if p.name == direct.name] or exact or hits)[0]


def vtt_candidates(video: Path, limit: int = MAX_CANDIDATES) -> list[dict]:
    """Subtitles in the video's folder that probably belong to it, best first.

    Each item: ``{"path": Path, "name": str, "reason": "prefix"|"starts_with_video"|"similar",
    "score": float}``. ``prefix``: the subtitle stem is a prefix of the video stem (Teams
    downloads the transcript as "<meeting>.vtt" next to "<meeting>-YYYYMMDD_HHMMSS-Meeting
    Recording.mp4"); ``starts_with_video``: the subtitle stem starts with the video stem
    ("lesson.en.vtt"); ``similar``: difflib ratio >= 0.6 on the NFC.casefold stems.
    PermissionError when the system refuses to list the folder.
    """
    video = Path(video)
    vkey = _stem_key(video.name)
    out = []
    for p in _vtts_in(video.parent):
        skey = _stem_key(p.name)
        if not skey or skey == vkey:
            continue
        ratio = difflib.SequenceMatcher(None, vkey, skey).ratio()
        if vkey.startswith(skey):
            out.append({"path": p, "name": p.name, "reason": "prefix", "score": 2.0 + len(skey) / max(len(vkey), 1)})
        elif skey.startswith(vkey):
            out.append({"path": p, "name": p.name, "reason": "starts_with_video", "score": 1.5 + len(vkey) / max(len(skey), 1)})
        elif ratio >= SIMILARITY_MIN:
            out.append({"path": p, "name": p.name, "reason": "similar", "score": ratio})
    out.sort(key=lambda c: (-c["score"], nfc_casefold(c["name"])))
    for c in out:
        c["score"] = round(c["score"], 3)
    return out[:limit]


def ps_quote(text: str) -> str:
    """A PowerShell single-quoted literal: ', ‘, ’, ‚ and ‛ all close such a string, so each is
    doubled inside the quotes. Everything else (brackets, $, backticks) is literal there."""
    s = str(text)
    for q in _PS_SINGLE_QUOTES:
        s = s.replace(q, q + q)
    return f"'{s}'"


def sh_quote(text: str) -> str:
    """A POSIX shell single-quoted literal: nothing is special inside, and a ' becomes '\\''."""
    return "'" + str(text).replace("'", "'\\''") + "'"


def rename_suggestion(vtt: Path, video: Path, posix: bool | None = None) -> str:
    """The command that gives the subtitles the video's name, in the person's shell. On Windows,
    ``Rename-Item -LiteralPath '<vtt>' -NewName '<video stem>.vtt'`` (PowerShell; Windows separators and
    the names exactly as stored on disk, so -LiteralPath matches NFD names too); elsewhere (macOS),
    ``mv -n '<vtt>' '<folder>/<video stem>.vtt'`` (-n never overwrites). ``posix`` forces one (tests)."""
    new = Path(video).stem + VTT_EXT
    if posix if posix is not None else os.name != "nt":
        return f"mv -n {sh_quote(str(vtt))} {sh_quote(str(Path(video).with_name(new)))}"
    src = os.path.normpath(str(vtt))
    return f"Rename-Item -LiteralPath {ps_quote(src)} -NewName {ps_quote(new)}"


_REASON_TEXT = {"prefix": "prefix of the video name", "starts_with_video": "starts with the video name",
                "similar": "similar name"}


def match_vtts(videos: list[Path], explicit_vtt: Path | None = None,
               skip_missing: bool = False) -> tuple[list[tuple[Path, Path]], list[Path], list[dict]]:
    """Pair each video with its subtitle. Returns ``(pairs, skipped, missing)``.

    - ``explicit_vtt`` (--vtt) is used for the single video; callers enforce "exactly one".
    - ``missing`` items: ``{"video", "candidates", "suggestion"}`` (suggestion may be None).
      With ``skip_missing`` those videos go to ``skipped`` instead, and ``missing`` stays empty.
    - PermissionError (``filename``: the folder) when the folder of a video cannot be listed and its
      subtitles were not found directly (``find_vtt``): such a video is neither missing nor skipped.
    """
    pairs: list[tuple[Path, Path]] = []
    skipped: list[Path] = []
    missing: list[dict] = []
    for video in videos:
        vtt = Path(explicit_vtt) if explicit_vtt is not None else find_vtt(video)
        if vtt is not None:
            pairs.append((video, vtt))
            continue
        if skip_missing:
            skipped.append(video)
            continue
        cands = vtt_candidates(video)
        missing.append({"video": video, "candidates": cands,
                        "suggestion": rename_suggestion(cands[0]["path"], video) if cands else None})
    return pairs, skipped, missing


def missing_vtt_detail(missing: list[dict], allow_vtt_flag: bool) -> str:
    """The English ``error.detail`` for ``missing_vtt``: per video, the candidates in its folder and
    the suggested rename (``rename_suggestion``; the user decides; nothing is renamed automatically)."""
    n = len(missing)
    lines = [f"No .vtt subtitles with the same name for {n} video{'s' if n > 1 else ''} "
             "(strict rule: the same name as the video, with the .vtt extension, in the same folder):"]
    for m in missing:
        lines.append(f"- {os.path.normpath(str(m['video']))}")
        cands = m["candidates"]
        if cands:
            lines.append("  candidates in the folder: " + "; ".join(f"{c['name']} ({_REASON_TEXT[c['reason']]})" for c in cands))
            shell = "PowerShell" if str(m["suggestion"]).startswith("Rename-Item") else "Terminal"
            lines.append(f"  suggestion ({shell}): {m['suggestion']}")
        else:
            lines.append("  no similar .vtt in the folder")
    alt = ["--skip-missing skips the videos without subtitles"]
    if allow_vtt_flag:
        alt.insert(0, '--vtt "<path of the .vtt>" points to the subtitles (only with 1 video)')
    lines.append("Rename the .vtt, not the video (a renamed video is extracted again). Alternatives: " + "; ".join(alt) + ".")
    return "\n".join(lines)
