"""Personal terms profile and display format preferences (Goal 5: D1-D8).

Standard library only (plus ``.contracts`` and ``.review``). Zero network calls, zero engine imports,
no audio or whole sentences stored, and no user terms or filesystem paths in ``repr`` or exceptions.

Matches ``src/profile.ts`` rule for rule (tested via ``fixtures/profile-parity.json``).
"""

from __future__ import annotations

import bisect
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from typing import Literal, Protocol

from .contracts import MAX_PHRASE_CHARS, MAX_PHRASES
from .review import ReviewTerm, glossary_reviewer

PROFILE_VERSION = 1
MAX_PROFILE_TERMS = 1000
MAX_TERM_CHARS = 64
MAX_TERM_UNITS = 8
MAX_CONTEXT_WORDS = 8
MAX_EDIT_RUNS = 3
MAX_TRIMMED_UNITS = 400
MAX_SEEN_ENTRIES = 2048
MAX_EXPORT_BYTES = 2 * 1024 * 1024  # 2 MiB
SIMILARITY_THRESHOLD_PCT = 75
SPELLING_FLOOR_PCT = 15

TermStatus = Literal["candidate", "active", "suppressed"]
TermMode = Literal["always", "evidence"]
LearnReason = Literal[
    "learned",
    "promoted",
    "known",
    "not-similar",
    "protected",
    "too-long",
    "rewrite",
    "suppressed",
    "full",
    "no-change",
]
NumberStyle = Literal["digits", "words"]
PunctuationStyle = Literal["full", "light"]

# GB2312 level-1 (3,755 characters) sorted in pinyin order: start code (signed 16-bit) and syllable.
_GB_V = (
    -20319, -20317, -20304, -20295, -20292, -20283, -20265, -20257, -20242, -20230, -20051, -20036,
    -20032, -20026, -20002, -19990, -19986, -19982, -19976, -19805, -19784, -19775, -19774, -19763,
    -19756, -19751, -19746, -19741, -19739, -19728, -19725, -19715, -19540, -19531, -19525, -19515,
    -19500, -19484, -19479, -19467, -19289, -19288, -19281, -19275, -19270, -19263, -19261, -19249,
    -19243, -19242, -19238, -19235, -19227, -19224, -19218, -19212, -19038, -19023, -19018, -19006,
    -19003, -18996, -18977, -18961, -18952, -18783, -18774, -18773, -18763, -18756, -18741, -18735,
    -18731, -18722, -18710, -18697, -18696, -18526, -18518, -18501, -18490, -18478, -18463, -18448,
    -18447, -18446, -18239, -18237, -18231, -18220, -18211, -18201, -18184, -18183, -18181, -18012,
    -17997, -17988, -17970, -17964, -17961, -17950, -17947, -17931, -17928, -17922, -17759, -17752,
    -17733, -17730, -17721, -17703, -17701, -17697, -17692, -17683, -17676, -17496, -17487, -17482,
    -17468, -17454, -17433, -17427, -17417, -17202, -17185, -16983, -16970, -16942, -16915, -16733,
    -16708, -16706, -16689, -16664, -16657, -16647, -16474, -16470, -16465, -16459, -16452, -16448,
    -16433, -16429, -16427, -16423, -16419, -16412, -16407, -16403, -16401, -16393, -16220, -16216,
    -16212, -16205, -16202, -16187, -16180, -16171, -16169, -16158, -16155, -15959, -15958, -15944,
    -15933, -15920, -15915, -15903, -15889, -15878, -15707, -15701, -15681, -15667, -15661, -15659,
    -15652, -15640, -15631, -15625, -15454, -15448, -15436, -15435, -15419, -15416, -15408, -15394,
    -15385, -15377, -15375, -15369, -15363, -15362, -15183, -15180, -15165, -15158, -15153, -15150,
    -15149, -15144, -15143, -15141, -15140, -15139, -15128, -15121, -15119, -15117, -15110, -15109,
    -14941, -14937, -14933, -14930, -14929, -14928, -14926, -14922, -14921, -14914, -14908, -14902,
    -14894, -14889, -14882, -14873, -14871, -14857, -14678, -14674, -14670, -14668, -14663, -14654,
    -14645, -14630, -14594, -14429, -14407, -14399, -14384, -14379, -14368, -14355, -14353, -14345,
    -14170, -14159, -14151, -14149, -14145, -14140, -14137, -14135, -14125, -14123, -14122, -14112,
    -14109, -14099, -14097, -14094, -14092, -14090, -14087, -14083, -13917, -13914, -13910, -13907,
    -13906, -13905, -13896, -13894, -13878, -13870, -13859, -13847, -13831, -13658, -13611, -13601,
    -13406, -13404, -13400, -13398, -13395, -13391, -13387, -13383, -13367, -13359, -13356, -13343,
    -13340, -13329, -13326, -13318, -13147, -13138, -13120, -13107, -13096, -13095, -13091, -13076,
    -13068, -13063, -13060, -12888, -12875, -12871, -12860, -12858, -12852, -12849, -12838, -12831,
    -12829, -12812, -12802, -12607, -12597, -12594, -12585, -12556, -12359, -12346, -12320, -12300,
    -12120, -12099, -12089, -12074, -12067, -12058, -12039, -11867, -11861, -11847, -11831, -11798,
    -11781, -11604, -11589, -11536, -11358, -11340, -11339, -11324, -11303, -11097, -11077, -11067,
    -11055, -11052, -11045, -11041, -11038, -11024, -11020, -11019, -11018, -11014, -10838, -10832,
    -10815, -10800, -10790, -10780, -10764, -10587, -10544, -10533, -10519, -10331, -10329, -10328,
    -10322, -10315, -10309, -10307, -10296, -10281, -10274, -10270, -10262, -10260, -10256, -10254,
)
_GB_P = tuple(
    (
        "a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu ca cai can cang "
        "cao ce ceng cha chai chan chang chao che chen cheng chi chong chou chu chuai chuan chuang chui "
        "chun chuo ci cong cou cu cuan cui cun cuo da dai dan dang dao de deng di dian diao die ding diu "
        "dong dou du duan dui dun duo e en er fa fan fang fei fen feng fo fou fu ga gai gan gang gao ge "
        "gei gen geng gong gou gu gua guai guan guang gui gun guo ha hai han hang hao he hei hen heng "
        "hong hou hu hua huai huan huang hui hun huo ji jia jian jiang jiao jie jin jing jiong jiu ju "
        "juan jue jun ka kai kan kang kao ke ken keng kong kou ku kua kuai kuan kuang kui kun kuo la lai "
        "lan lang lao le lei leng li lia lian liang liao lie lin ling liu long lou lu lv luan lue lun luo "
        "ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu na nai nan nang nao "
        "ne nei nen neng ni nian niang niao nie nin ning niu nong nu nv nuan nue nuo o ou pa pai pan pang "
        "pao pei pen peng pi pian piao pie pin ping po pu qi qia qian qiang qiao qie qin qing qiong qiu "
        "qu quan que qun ran rang rao re ren reng ri rong rou ru ruan rui run ruo sa sai san sang sao se "
        "sen seng sha shai shan shang shao she shen sheng shi shou shu shua shuai shuan shuang shui shun "
        "shuo si song sou su suan sui sun suo ta tai tan tang tao te teng ti tian tiao tie ting tong tou "
        "tu tuan tui tun tuo wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao xie xin xing xiong "
        "xiu xu xuan xue xun ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun za zai zan zang "
        "zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhen zheng zhi zhong zhou zhu zhua zhuai zhuan "
        "zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo"
    ).split()
)

# Exact same unit classes as review.py and src/review.ts.
_HAN = (
    r"\u3005-\u3007\u3021-\u3029\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff"
    r"\u3105-\u312f\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
)
_LETTERS = (
    r"0-9A-Za-z\u00aa\u00b2\u00b3\u00b5\u00b9\u00ba\u00bc-\u00be\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u1fff"
    r"\u20d0-\u218f\u2460-\u24ff\u2c00-\u2dff\ua640-\ud7ff\ufe20-\ufe2f\uff10-\uff19\uff21-\uff3a"
    r"\uff41-\uff5a\uff66-\uffdc\U00010000-\U0001cfff\U0001d400-\U0001efff"
)
_UNIT = re.compile(f"[{_HAN}]|[{_LETTERS}]+")
_HAS_HAN = re.compile(f"[{_HAN}]")
_HAS_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")
_HAS_DIGIT = re.compile(r"[0-9\uff10-\uff19]")
_CJK_BMP = re.compile(r"[\u3400-\u9fff]")
_NON_SOUND_CHARS = re.compile(r"[^0-9a-z\u00c0-\u024f\u3400-\u9fff]")
_C_SOFT = re.compile(r"c(?=[eiy])")
_DOUBLED = re.compile(r"(.)\1+")
_DROP_VOWELS = re.compile(r"[aeiouyhw]")
_HIDDEN = re.compile(
    r"[\u0000-\u001f\u007f-\u00a0\u00ad\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f"
    r"\u2000-\u200f\u2028-\u202f\u205f-\u206f\u2800\u3000\u3164\ud800-\udfff\ufdd0-\ufdef"
    r"\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\ufffe\uffff\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
    + "".join(chr(plane * 0x10000 + 0xFFFE) + chr(plane * 0x10000 + 0xFFFF) for plane in range(1, 17))
    + "]"
)


def _has_hidden(text: str) -> bool:
    return bool(_HIDDEN.search(text))


def _validate_id(value: object, name: str) -> str:
    if type(value) is not str or not value or _has_hidden(value):
        raise ValueError(f"Expected {name} to be a valid non-empty string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"Expected {name} to be valid UTF-8") from None
    if len(encoded) > 256:
        raise ValueError(f"Expected {name} to be at most 256 bytes of UTF-8")
    return value
_KEY_REPLACES = (
    ("zh", "z"),
    ("ch", "c"),
    ("sh", "s"),
    ("ph", "f"),
    ("ck", "k"),
    ("wr", "r"),
    ("kn", "n"),
    ("wh", "w"),
    ("ght", "t"),
    ("dge", "j"),
    ("tion", "sn"),
    ("x", "ks"),
    ("qu", "k"),
    ("ng", "n"),
)
_CONSONANT_MERGE = str.maketrans("cqgbdvz", "kkkptfs")
_FORMAT_KEYS = {
    "number_style": "numberStyle",
    "numberStyle": "numberStyle",
    "punctuation_style": "punctuationStyle",
    "punctuationStyle": "punctuationStyle",
    "pause_paragraphs": "pauseParagraphs",
    "pauseParagraphs": "pauseParagraphs",
}
_VALID_FORMATS: dict[str, tuple[object, ...]] = {
    "numberStyle": ("digits", "words"),
    "punctuationStyle": ("full", "light"),
    "pauseParagraphs": (True, False),
}


_UNSUPPORTED_DIR_FSYNC_ERRNOS = frozenset(
    code
    for code in (
        errno.EINVAL,
        errno.EBADF,
        errno.EROFS,
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "ENOSYS", None),
    )
    if code is not None
)


def _fsync_dir_required(directory: Path) -> None:
    if sys.platform == "win32":
        return
    dfd: int | None = None
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
        os.fsync(dfd)
    except OSError as error:
        if error.errno in _UNSUPPORTED_DIR_FSYNC_ERRNOS:
            return
        code = errno.ENOSPC if error.errno == errno.ENOSPC else errno.EIO
        raise OSError(code, "Profile store directory sync failed") from None
    finally:
        if dfd is not None:
            os.close(dfd)


def _reject_non_json_constant(token: str) -> None:
    raise ValueError(f"Non-standard JSON constant: {token}")


_JSON_DECODE = json.JSONDecoder(parse_constant=_reject_non_json_constant).decode


@dataclass(frozen=True, repr=False)
class ProfileTerm:
    """One learned or manual entry in a ``TermProfile``."""

    source: str | None
    target: str
    status: TermStatus
    mode: TermMode
    confirmations: int
    undone: int
    last_used: int
    context: tuple[str, ...]
    manual: bool

    def __repr__(self) -> str:
        return (
            f"ProfileTerm(status={self.status!r}, mode={self.mode!r}, "
            f"confirmations={self.confirmations}, undone={self.undone}, "
            f"manual={self.manual!r}, context_words={len(self.context)})"
        )


@dataclass(frozen=True)
class DisplayHints:
    """Learned display formatting preferences (display hints only; never alters recognized text)."""

    number_style: NumberStyle | None = None
    punctuation_style: PunctuationStyle | None = None
    pause_paragraphs: bool | None = None


class ProfileStore(Protocol):
    """Plain-text persistence seam for one profile at a time."""

    def load(self, profile_id: str) -> str | None: ...
    def save(self, profile_id: str, data: str) -> None: ...
    def erase(self, profile_id: str) -> None: ...


class FileProfileStore:
    """Atomic, mode-0600, hashed-filename ``ProfileStore`` backed by a local directory."""

    def __init__(self, directory: str | Path) -> None:
        self._dir = Path(directory)

    def __repr__(self) -> str:
        return "FileProfileStore()"

    def _profile_digest(self, profile_id: str) -> str:
        clean = _validate_id(profile_id, "profile_id")
        return hashlib.sha256(clean.encode("utf-8")).hexdigest()

    def _path(self, profile_id: str) -> Path:
        return self._dir / f"{self._profile_digest(profile_id)}.json"

    def load(self, profile_id: str) -> str | None:
        path = self._path(profile_id)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError:
            raise OSError(errno.EIO, "Profile store could not read profile") from None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError("Profile file is not a regular file")
        if st.st_size > MAX_EXPORT_BYTES:
            raise ValueError("Profile file exceeds size limit")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(str(path), flags)
        except FileNotFoundError:
            return None
        except OSError:
            raise OSError(errno.EIO, "Profile store could not open profile") from None
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode) or fst.st_size > MAX_EXPORT_BYTES:
                raise ValueError("Profile file is invalid")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_EXPORT_BYTES:
                    raise ValueError("Profile file exceeds size limit")
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Profile file is not valid UTF-8") from None
        except OSError:
            raise OSError(errno.EIO, "Profile store read failed") from None
        finally:
            os.close(fd)

    def save(self, profile_id: str, data: str) -> None:
        if type(data) is not str:
            raise TypeError("Expected profile data to be a string")
        try:
            payload = data.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Expected profile data to be valid UTF-8") from None
        if len(payload) > MAX_EXPORT_BYTES:
            raise ValueError("Profile data exceeds size limit")
        digest = self._profile_digest(profile_id)
        try:
            os.makedirs(self._dir, mode=0o700, exist_ok=True)
            if sys.platform != "win32":
                try:
                    os.chmod(self._dir, 0o700)
                except OSError:
                    pass
        except OSError:
            raise OSError(errno.EIO, "Profile store could not create directory") from None

        target = self._dir / f"{digest}.json"
        tmp = self._dir / f".{digest}+{secrets.token_hex(8)}.tmp"
        fd: int | None = None
        try:
            fd = os.open(
                str(tmp),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                0o600,
            )
            if sys.platform != "win32":
                try:
                    os.fchmod(fd, 0o600)
                except OSError:
                    pass
            view = memoryview(payload)
            written = 0
            while written < len(view):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise OSError(errno.ENOSPC, "short write")
                written += n
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(tmp, target)
            _fsync_dir_required(self._dir)
        except OSError as error:
            if fd is not None:
                os.close(fd)
            try:
                tmp.unlink()
            except OSError:
                pass
            code = errno.ENOSPC if error.errno == errno.ENOSPC else errno.EIO
            raise OSError(code, "Profile store write failed") from None

    def erase(self, profile_id: str) -> None:
        digest = self._profile_digest(profile_id)
        target = self._dir / f"{digest}.json"
        mutated = False
        try:
            target.unlink()
            mutated = True
        except FileNotFoundError:
            pass
        except OSError:
            raise OSError(errno.EIO, "Profile store erase failed") from None
        if self._dir.is_dir():
            prefix = f".{digest}+"
            try:
                entries = list(self._dir.iterdir())
            except OSError:
                raise OSError(errno.EIO, "Profile store erase scan failed") from None
            for entry in entries:
                if entry.name.startswith(prefix) and entry.name.endswith(".tmp"):
                    try:
                        entry.unlink()
                        mutated = True
                    except FileNotFoundError:
                        pass
                    except OSError:
                        raise OSError(errno.EIO, "Profile store temp cleanup failed") from None
            if mutated:
                _fsync_dir_required(self._dir)


# --- D1: Zero-dependency phonetic and orthographic similarity gate ---


def _gb2312_pinyin(ch: str) -> str | None:
    try:
        raw = ch.encode("gb2312")
    except (UnicodeEncodeError, LookupError):
        return None
    if len(raw) != 2:
        return None
    val = raw[0] * 256 + raw[1] - 65536
    if not (_GB_V[0] <= val <= -10247):
        return None
    return _GB_P[bisect.bisect_right(_GB_V, val) - 1]


def _romanize(text: str) -> str:
    parts: list[str] = []
    for ch in text.lower():
        if _CJK_BMP.match(ch):
            py = _gb2312_pinyin(ch)
            parts.append(f" {py or ch} ")
        else:
            parts.append(ch)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _sound_letters(text: str) -> str:
    return _NON_SOUND_CHARS.sub("", _romanize(text))


def sound_key(text: str) -> str:
    """Compute the normalized consonant/onset sound key for Latin, CJK (GB2312), or mixed text."""
    if type(text) is not str:
        raise TypeError("Expected text to be a string")
    s = _sound_letters(text)
    if not s:
        return ""
    for src, dst in _KEY_REPLACES:
        s = s.replace(src, dst)
    s = _C_SOFT.sub("s", s)
    # Collapse doubled letters BEFORE merging consonant classes so e.g. 'date' stays distinct from 'day'.
    s = _DOUBLED.sub(r"\1", s)
    s = s.translate(_CONSONANT_MERGE)
    head = s[:1]
    tail = _DROP_VOWELS.sub("", s[1:])
    head_norm = "a" if head in "aeiouy" else head
    return head_norm + tail


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            cost = 0 if x == y else 1
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + cost)
    return row[-1]


def _sim_at_least(a: str, b: str, pct: int) -> bool:
    n = max(len(a), len(b))
    if n == 0:
        return False
    d = _levenshtein(a, b)
    return 100 * (n - d) >= pct * n


def _onsets_agree(ka: str, kb: str) -> bool:
    if not ka or not kb:
        return False
    return (
        ka[:1] == kb[:1]
        or (ka[:1] == "a" and ka[1:2] == kb[:1])
        or (kb[:1] == "a" and kb[1:2] == ka[:1])
    )


def _passes_sound_gate(source: str, target: str) -> bool:
    la, lb = _sound_letters(source), _sound_letters(target)
    ka, kb = sound_key(source), sound_key(target)
    if not _onsets_agree(ka, kb):
        return False
    if not _sim_at_least(la, lb, SPELLING_FLOOR_PCT):
        return False
    return _sim_at_least(la, lb, SIMILARITY_THRESHOLD_PCT) or _sim_at_least(
        ka, kb, SIMILARITY_THRESHOLD_PCT
    )


def _extract_units(text: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m.group(0)) for m in _UNIT.finditer(text)]


def _check_glossary_usable(source: str, target: str) -> bool:
    try:
        glossary_reviewer([ReviewTerm(source, target, "homophone")])
    except ValueError:
        return False
    return True


def _validate_phrase_only(target: str) -> None:
    if type(target) is not str:
        raise ValueError("Expected target to be a string")
    if _has_hidden(target):
        raise ValueError("Term target contains hidden or surrogate characters")
    clean = target.strip(" ")
    if not clean or len(clean) > MAX_TERM_CHARS:
        raise ValueError("Term target is empty or too long")
    units = _extract_units(clean)
    if not units or len(units) > MAX_TERM_UNITS:
        raise ValueError("Term target must contain 1 to 8 units")


def _classify_pair(source: str, target: str) -> Literal["ok", "no-change", "too-long", "protected", "not-similar"]:
    if _has_hidden(source) or _has_hidden(target):
        return "protected"
    src = source.strip(" ")
    tgt = target.strip(" ")
    if not src or not tgt or src == tgt:
        return "no-change"
    if len(src) > MAX_TERM_CHARS or len(tgt) > MAX_TERM_CHARS:
        return "too-long"
    src_units = _extract_units(src)
    tgt_units = _extract_units(tgt)
    if not src_units or not tgt_units or len(src_units) > MAX_TERM_UNITS or len(tgt_units) > MAX_TERM_UNITS:
        return "too-long"
    if not _check_glossary_usable(src, tgt):
        return "protected"
    if not _passes_sound_gate(src, tgt):
        return "not-similar"
    return "ok"


def are_similar_sounding(source: str, target: str) -> bool:
    """Return True iff ``source -> target`` passes length, protected-word, and phonetic/orthographic gates."""
    if type(source) is not str or type(target) is not str:
        return False
    return _classify_pair(source, target) == "ok"


# --- LCS diff and context extraction ---


def _diff_runs(
    recognized: str, edited: str
) -> Literal["no-change", "rewrite"] | list[tuple[str, str, tuple[str, ...]]]:
    rec_units = _extract_units(recognized)
    ed_units = _extract_units(edited)

    start = 0
    min_len = min(len(rec_units), len(ed_units))
    while start < min_len and rec_units[start][2] == ed_units[start][2]:
        start += 1
    end_r, end_e = len(rec_units), len(ed_units)
    while end_r > start and end_e > start and rec_units[end_r - 1][2] == ed_units[end_e - 1][2]:
        end_r -= 1
        end_e -= 1

    rec_trim = rec_units[start:end_r]
    ed_trim = ed_units[start:end_e]
    if not rec_trim and not ed_trim:
        return "no-change"
    if len(rec_trim) > MAX_TRIMMED_UNITS or len(ed_trim) > MAX_TRIMMED_UNITS:
        return "rewrite"

    a = [u[2] for u in rec_trim]
    b = [u[2] for u in ed_trim]
    m, n = len(a), len(b)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        row = dp[i]
        next_row = dp[i + 1]
        ai = a[i]
        for j in range(n - 1, -1, -1):
            if ai == b[j]:
                row[j] = next_row[j + 1] + 1
            else:
                v1 = next_row[j]
                v2 = row[j + 1]
                row[j] = v1 if v1 >= v2 else v2

    runs: list[tuple[int, int, int, int]] = []
    i = j = 0
    while i < m or j < n:
        if i < m and j < n and a[i] == b[j]:
            i += 1
            j += 1
            continue
        ds, is_ = i, j
        while (i < m or j < n) and not (i < m and j < n and a[i] == b[j]):
            if i < m and (j == n or dp[i + 1][j] >= dp[i][j + 1]):
                i += 1
            else:
                j += 1
        runs.append((ds, i, is_, j))

    if len(runs) > MAX_EDIT_RUNS:
        return "rewrite"
    total_units = max(len(rec_units), len(ed_units))
    changed_units = sum(max(de - ds, ie - is_) for ds, de, is_, ie in runs)
    if total_units >= 5 and changed_units * 100 > total_units * 40:
        return "rewrite"

    out: list[tuple[str, str, tuple[str, ...]]] = []
    for ds, de, is_, ie in runs:
        if ds == de or is_ == ie:
            out.append(("", "", ()))
            continue
        src_text = recognized[rec_trim[ds][0] : rec_trim[de - 1][1]]
        tgt_text = edited[ed_trim[is_][0] : ed_trim[ie - 1][1]]
        # Context words from outside the replaced span in ``edited``.
        excl_start = start + is_
        excl_end = start + ie
        excluded_tokens = {u[2].lower() for u in _extract_units(src_text)} | {
            u[2].lower() for u in _extract_units(tgt_text)
        }
        surrounding: list[str] = []
        for idx, (_, _, tok) in enumerate(ed_units):
            if excl_start <= idx < excl_end:
                continue
            word = _normalize_context_word(tok)
            if word is not None and word not in excluded_tokens:
                surrounding.append(word)
        out.append((src_text, tgt_text, tuple(sorted(set(surrounding))[:MAX_CONTEXT_WORDS])))
    return out


def _normalize_context_word(token: str) -> str | None:
    if not token or len(token) > MAX_TERM_CHARS or _has_hidden(token) or _HAS_DIGIT.search(token):
        return None
    units = _extract_units(token)
    if len(units) != 1 or units[0][0] != 0 or units[0][1] != len(token):
        return None
    low = token.lower()
    if _HAS_HAN.search(low):
        return low
    if len(low) >= 2 and _HAS_LATIN.search(low):
        return low
    return None


def _extract_context_words(text: str) -> set[str]:
    words: set[str] = set()
    for _, _, tok in _extract_units(text):
        w = _normalize_context_word(tok)
        if w is not None:
            words.add(w)
    return words


def _target_is_name(src_units: list[tuple[int, int, str]], tgt_units: list[tuple[int, int, str]], target: str) -> bool:
    has_capital = any(ch != ch.lower() for ch in target)
    has_digit = bool(_HAS_DIGIT.search(target))
    digit_free_mixed = (not has_digit) and bool(_HAS_HAN.search(target)) and bool(_HAS_LATIN.search(target))
    joins_units = len(tgt_units) < len(src_units)
    return has_capital or digit_free_mixed or joins_units


def _is_edge(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _text_contains_source(text: str, source: str) -> bool:
    low_text = text.lower()
    low_src = source.lower()
    if not low_src:
        return False
    at = low_text.find(low_src)
    while at >= 0:
        end = at + len(low_src)
        left_ok = not (_is_edge(low_src[0]) and at > 0 and _is_edge(low_text[at - 1]))
        right_ok = not (_is_edge(low_src[-1]) and end < len(low_text) and _is_edge(low_text[end]))
        if left_ok and right_ok:
            return True
        at = low_text.find(low_src, at + 1)
    return False


@dataclass
class _TermRecord:
    source: str | None
    target: str
    status: TermStatus
    mode: TermMode
    confirmations: int
    undone: int
    last_used: int
    context: tuple[str, ...]
    manual: bool
    pending_recording_id: str | None = None
    last_recording_id: str | None = None  # In-memory only, never exported.

    def to_public(self) -> ProfileTerm:
        return ProfileTerm(
            source=self.source,
            target=self.target,
            status=self.status,
            mode=self.mode,
            confirmations=self.confirmations,
            undone=self.undone,
            last_used=self.last_used,
            context=self.context,
            manual=self.manual,
        )


@dataclass
class _FormatSlot:
    active: object = None
    pending_value: object = None
    pending_recording_id: str | None = None


class TermProfile:
    """Per-profile personal vocabulary, promotion/undo lifecycle, phrase ranking, and display hints."""

    def __init__(
        self,
        profile_id: str,
        store: ProfileStore | None = None,
        *,
        track_context: bool = True,
    ) -> None:
        clean_id = _validate_id(profile_id, "profile_id")
        if type(track_context) is not bool:
            raise ValueError("Expected track_context to be a bool")
        self._profile_id = clean_id
        self._store = store
        self._track_context = track_context
        self._terms: dict[tuple[str | None, str], _TermRecord] = {}
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._formats: dict[str, _FormatSlot] = {
            "numberStyle": _FormatSlot(),
            "punctuationStyle": _FormatSlot(),
            "pauseParagraphs": _FormatSlot(),
        }
        if self._store is not None:
            saved = self._store.load(self._profile_id)
            if saved is not None:
                _, scrubbed = self._import_internal(saved, replace=True, persist=False)
                if scrubbed:
                    self._persist()

    @property
    def profile_id(self) -> str:
        return self._profile_id

    def __repr__(self) -> str:
        active = sum(1 for item in self._terms.values() if item.status == "active")
        return f"TermProfile(terms={len(self._terms)}, active={active})"

    def _key(self, source: str | None, target: str) -> tuple[str | None, str]:
        return (source.lower() if source is not None else None, target)

    def _record_seen(self, phrase: str) -> None:
        key = phrase.lower()
        if not key:
            return
        if key in self._seen:
            self._seen.move_to_end(key)
        else:
            self._seen[key] = None
            if len(self._seen) > MAX_SEEN_ENTRIES:
                self._seen.popitem(last=False)

    def _was_seen(self, source: str) -> bool:
        low = source.lower()
        if low in self._seen:
            return True
        units = _extract_units(low)
        joined = " ".join(u[2] for u in units)
        return joined in self._seen

    def _compute_mode(self, source: str | None, target: str) -> TermMode:
        if source is None:
            return "evidence"
        src_units = _extract_units(source)
        tgt_units = _extract_units(target)
        if len(src_units) < 2:
            return "evidence"
        if self._was_seen(source):
            return "evidence"
        if not _target_is_name(src_units, tgt_units, target):
            return "evidence"
        return "always"

    def _merge_context(self, existing: tuple[str, ...], incoming: tuple[str, ...]) -> tuple[str, ...]:
        if not self._track_context or not incoming:
            return existing
        return tuple(sorted(set(existing) | set(incoming))[:MAX_CONTEXT_WORDS])

    def _make_room(self) -> bool:
        if len(self._terms) < MAX_PROFILE_TERMS:
            return True
        # Drop oldest candidate first, then oldest suppressed; never drop active.
        for status in ("candidate", "suppressed"):
            victim_key: tuple[str | None, str] | None = None
            victim_ts: int | None = None
            for k, rec in self._terms.items():
                if rec.status != status:
                    continue
                if victim_key is None or rec.last_used < victim_ts or (  # type: ignore[operator]
                    rec.last_used == victim_ts and (k[1], k[0] or "") < (victim_key[1], victim_key[0] or "")
                ):
                    victim_key = k
                    victim_ts = rec.last_used
            if victim_key is not None:
                del self._terms[victim_key]
                return True
        return False

    def _persist(self) -> None:
        if self._store is not None:
            self._store.save(self._profile_id, self.export())

    def learn(
        self,
        recording_id: str,
        recognized: str,
        edited: str,
        *,
        now: int,
    ) -> tuple[LearnReason, ...]:
        """Inspect one user edit and learn/promote sound-similar personal terms."""
        clean_rec_id = _validate_id(recording_id, "recording_id")
        if type(recognized) is not str or type(edited) is not str:
            raise ValueError("Expected recognized and edited to be strings")
        if type(now) is not int:
            raise ValueError("Expected now to be an integer timestamp (Unix ms)")
        if _has_hidden(recognized) or _has_hidden(edited):
            return ("protected",)

        diff = _diff_runs(recognized, edited)
        if diff == "no-change":
            return ("no-change",)
        if diff == "rewrite":
            return ("rewrite",)

        reasons: list[LearnReason] = []
        changed = False

        for src_raw, tgt_raw, ctx_words in diff:
            src = src_raw.strip(" ")
            tgt = tgt_raw.strip(" ")
            if not src or not tgt:
                reasons.append("not-similar")
                continue
            verdict = _classify_pair(src, tgt)
            if verdict != "ok":
                reasons.append(verdict)
                continue

            key = self._key(src, tgt)
            existing = self._terms.get(key)
            if existing is None:
                if not self._make_room():
                    reasons.append("full")
                    continue
                rec = _TermRecord(
                    source=src,
                    target=tgt,
                    status="candidate",
                    mode=self._compute_mode(src, tgt),
                    confirmations=1,
                    undone=0,
                    last_used=now,
                    context=ctx_words if self._track_context else (),
                    manual=False,
                    pending_recording_id=clean_rec_id,
                    last_recording_id=clean_rec_id,
                )
                self._terms[key] = rec
                reasons.append("learned")
                changed = True
            elif existing.status == "candidate":
                if existing.pending_recording_id == clean_rec_id:
                    existing.last_used = max(existing.last_used, now)
                    existing.context = self._merge_context(existing.context, ctx_words)
                    reasons.append("known")
                    changed = True
                else:
                    existing.status = "active"
                    existing.confirmations = 2
                    existing.undone = 0
                    existing.last_used = max(existing.last_used, now)
                    existing.context = self._merge_context(existing.context, ctx_words)
                    existing.pending_recording_id = None
                    existing.last_recording_id = clean_rec_id
                    if existing.mode == "always" and self._was_seen(existing.source or ""):
                        existing.mode = "evidence"
                    reasons.append("promoted")
                    changed = True
            elif existing.status == "active":
                existing.last_used = max(existing.last_used, now)
                existing.context = self._merge_context(existing.context, ctx_words)
                if existing.last_recording_id != clean_rec_id:
                    existing.confirmations += 1
                    existing.last_recording_id = clean_rec_id
                reasons.append("known")
                changed = True
            else:  # suppressed
                if existing.pending_recording_id is None:
                    existing.pending_recording_id = clean_rec_id
                    existing.last_used = max(existing.last_used, now)
                    reasons.append("suppressed")
                    changed = True
                elif existing.pending_recording_id == clean_rec_id:
                    existing.last_used = max(existing.last_used, now)
                    reasons.append("suppressed")
                    changed = True
                else:
                    existing.status = "active"
                    existing.confirmations = 2
                    existing.undone = 0
                    existing.last_used = max(existing.last_used, now)
                    existing.context = self._merge_context(existing.context, ctx_words)
                    existing.pending_recording_id = None
                    existing.last_recording_id = clean_rec_id
                    existing.mode = self._compute_mode(existing.source, existing.target)
                    reasons.append("promoted")
                    changed = True

        if changed:
            self._persist()
        return tuple(reasons)

    def add(self, target: str, source: str | None = None, *, now: int) -> ProfileTerm:
        """Manually add or promote an active term (``source=None`` adds a phrase-only entry)."""
        if type(now) is not int:
            raise ValueError("Expected now to be an integer timestamp (Unix ms)")
        if type(target) is not str:
            raise ValueError("Expected target to be a string")
        if _has_hidden(target):
            raise ValueError("Term target contains hidden or surrogate characters")
        clean_target = target.strip(" ")
        clean_source: str | None = None
        if source is None:
            _validate_phrase_only(clean_target)
        else:
            if type(source) is not str:
                raise ValueError("Expected source to be a string or None")
            if _has_hidden(source):
                raise ValueError("Term source contains hidden or surrogate characters")
            clean_source = source.strip(" ")
            if (
                not clean_source
                or not clean_target
                or clean_source == clean_target
                or len(clean_source) > MAX_TERM_CHARS
                or len(clean_target) > MAX_TERM_CHARS
            ):
                raise ValueError("Invalid term source or target")
            su = _extract_units(clean_source)
            tu = _extract_units(clean_target)
            if not su or not tu or len(su) > MAX_TERM_UNITS or len(tu) > MAX_TERM_UNITS:
                raise ValueError("Term exceeds unit limits")
            if not _check_glossary_usable(clean_source, clean_target):
                raise ValueError("Term violates protected review rules")

        key = self._key(clean_source, clean_target)
        existing = self._terms.get(key)
        if existing is None:
            if not self._make_room():
                raise ValueError("Profile term limit reached")
            rec = _TermRecord(
                source=clean_source,
                target=clean_target,
                status="active",
                mode=self._compute_mode(clean_source, clean_target),
                confirmations=2,
                undone=0,
                last_used=now,
                context=(),
                manual=True,
                pending_recording_id=None,
            )
            self._terms[key] = rec
        else:
            existing.status = "active"
            existing.manual = True
            existing.confirmations = max(existing.confirmations, 2)
            existing.undone = 0
            existing.last_used = max(existing.last_used, now)
            existing.pending_recording_id = None
            existing.mode = self._compute_mode(existing.source, existing.target)
            rec = existing

        self._persist()
        return rec.to_public()

    def remove(self, target: str, source: str | None = None) -> bool:
        """Remove a term by ``(source, target)``. If ``source is None``, removes the phrase-only entry."""
        if type(target) is not str:
            return False
        if source is not None and type(source) is not str:
            return False
        key = self._key(source.strip() if source is not None else None, target.strip())
        if key not in self._terms:
            return False
        del self._terms[key]
        self._persist()
        return True

    def undo(self, source: str, target: str) -> ProfileTerm | None:
        """Weaken a learned edit after the user undoes it; suppresses at ``undone >= 2`` or ``confirmations == 0``."""
        if type(source) is not str or type(target) is not str:
            return None
        key = self._key(source.strip(), target.strip())
        rec = self._terms.get(key)
        if rec is None:
            return None
        rec.confirmations = max(0, rec.confirmations - 1)
        rec.undone += 1
        if rec.undone >= 2 or rec.confirmations == 0:
            rec.status = "suppressed"
            rec.pending_recording_id = None
        self._persist()
        return rec.to_public()

    def seen(self, text: str) -> None:
        """Record accepted text so ordinary real words never become blind glossary rules."""
        if type(text) is not str or not text:
            return
        units = _extract_units(text)
        tokens = [u[2].lower() for u in units]
        # Record 1..4 unit spans (in-memory only, bounded FIFO).
        n = len(tokens)
        for span in range(1, min(5, n + 1)):
            for i in range(0, n - span + 1):
                self._record_seen(" ".join(tokens[i : i + span]))
                if span > 1 and all(_HAS_HAN.search(t) for t in tokens[i : i + span]):
                    self._record_seen("".join(tokens[i : i + span]))

        changed = False
        for rec in self._terms.values():
            if rec.source is not None and _text_contains_source(text, rec.source):
                self._record_seen(rec.source)
                if rec.mode == "always":
                    rec.mode = "evidence"
                    changed = True
        if changed:
            self._persist()

    def list(self) -> tuple[ProfileTerm, ...]:
        """Return all terms in deterministic sorted order."""
        items = sorted(self._terms.values(), key=lambda r: (r.target, r.source or ""))
        return tuple(rec.to_public() for rec in items)

    def phrases(self, *, context: str = "", now: int) -> tuple[str, ...]:
        """Return ranked active target phrases bounded by ``MAX_PHRASES`` (64) and ``MAX_PHRASE_CHARS`` (1024)."""
        if type(context) is not str:
            raise ValueError("Expected context to be a string")
        if type(now) is not int:
            raise ValueError("Expected now to be an integer timestamp (Unix ms)")
        ctx_words = _extract_context_words(context) if context else set()

        # Deduplicate active targets while combining best signals.
        by_target: dict[str, tuple[set[str], bool, int, int]] = {}
        for rec in self._terms.values():
            if rec.status != "active":
                continue
            prev = by_target.get(rec.target)
            if prev is None:
                by_target[rec.target] = (set(rec.context), rec.manual, rec.last_used, rec.confirmations)
            else:
                by_target[rec.target] = (
                    prev[0] | set(rec.context),
                    prev[1] or rec.manual,
                    max(prev[2], rec.last_used),
                    max(prev[3], rec.confirmations),
                )

        ranked = sorted(
            by_target.items(),
            key=lambda item: (
                -len(item[1][0] & ctx_words),
                0 if item[1][1] else 1,
                -item[1][2],
                -item[1][3],
                item[0],
            ),
        )

        selected: list[str] = []
        used_chars = 0
        for target, _ in ranked:
            if len(selected) >= MAX_PHRASES:
                break
            length = len(target)
            if used_chars + length <= MAX_PHRASE_CHARS:
                selected.append(target)
                used_chars += length
        return tuple(selected)

    def review_terms(self) -> tuple[ReviewTerm, ...]:
        """Return active ``mode='always'`` terms suitable for ``glossary_reviewer``."""
        best_by_source: dict[str, _TermRecord] = {}
        for rec in self._terms.values():
            if rec.status != "active" or rec.mode != "always" or rec.source is None:
                continue
            skey = rec.source.lower()
            prev = best_by_source.get(skey)
            if prev is None or (
                (0 if rec.manual else 1, -rec.last_used, -rec.confirmations, rec.target)
                < (0 if prev.manual else 1, -prev.last_used, -prev.confirmations, prev.target)
            ):
                best_by_source[skey] = rec
        ordered = sorted(best_by_source.values(), key=lambda r: (r.target, r.source or ""))
        return tuple(ReviewTerm(rec.source, rec.target, "homophone") for rec in ordered if rec.source is not None)

    def evidence_terms(self) -> tuple[ProfileTerm, ...]:
        """Return all active terms (both ``always`` and ``evidence`` modes)."""
        items = sorted(
            (rec for rec in self._terms.values() if rec.status == "active"),
            key=lambda r: (r.target, r.source or ""),
        )
        return tuple(rec.to_public() for rec in items)

    def observe_format(self, recording_id: str, key: str, value: str | bool) -> None:
        """Observe a display formatting preference; promotes after two distinct recordings agree."""
        clean_rec_id = _validate_id(recording_id, "recording_id")
        canon = _FORMAT_KEYS.get(key)
        if canon is None:
            raise ValueError("Unknown format preference key")
        allowed = _VALID_FORMATS[canon]
        if not any(type(value) is type(opt) and value == opt for opt in allowed):
            raise ValueError("Invalid format preference value")

        slot = self._formats[canon]
        if slot.active is not None and type(slot.active) is type(value) and slot.active == value:
            if slot.pending_value is not None or slot.pending_recording_id is not None:
                slot.pending_value = None
                slot.pending_recording_id = None
                self._persist()
            return

        if (
            slot.pending_value is not None
            and type(slot.pending_value) is type(value)
            and slot.pending_value == value
        ):
            if slot.pending_recording_id != clean_rec_id:
                slot.active = value
                slot.pending_value = None
                slot.pending_recording_id = None
                self._persist()
            return

        slot.pending_value = value
        slot.pending_recording_id = clean_rec_id
        self._persist()

    def display_hints(self) -> DisplayHints:
        """Return active display formatting hints (never alters recognized text)."""
        return DisplayHints(
            number_style=self._formats["numberStyle"].active,  # type: ignore[arg-type]
            punctuation_style=self._formats["punctuationStyle"].active,  # type: ignore[arg-type]
            pause_paragraphs=self._formats["pauseParagraphs"].active,  # type: ignore[arg-type]
        )

    def export(self) -> str:
        """Export the profile as canonical, sorted, plain-data JSON (no sentences or audio)."""
        terms_out: list[dict[str, object]] = []
        for rec in sorted(self._terms.values(), key=lambda r: (r.target, r.source or "")):
            entry: dict[str, object] = {
                "confirmations": rec.confirmations,
                "context": list(rec.context),
                "lastUsed": rec.last_used,
                "manual": rec.manual,
                "mode": rec.mode,
                "source": rec.source,
                "status": rec.status,
                "target": rec.target,
                "undone": rec.undone,
            }
            if rec.status != "active" and rec.pending_recording_id is not None:
                entry["pendingRecordingId"] = rec.pending_recording_id
            terms_out.append(entry)

        formats_out: dict[str, object] = {
            "numberStyle": self._formats["numberStyle"].active,
            "pauseParagraphs": self._formats["pauseParagraphs"].active,
            "punctuationStyle": self._formats["punctuationStyle"].active,
        }
        pending_formats: dict[str, dict[str, object]] = {}
        for k in ("numberStyle", "pauseParagraphs", "punctuationStyle"):
            slot = self._formats[k]
            if slot.pending_value is not None and slot.pending_recording_id is not None:
                pending_formats[k] = {
                    "recordingId": slot.pending_recording_id,
                    "value": slot.pending_value,
                }
        if pending_formats:
            formats_out["pending"] = pending_formats

        payload = {
            "formats": formats_out,
            "profileId": self._profile_id,
            "terms": terms_out,
            "version": PROFILE_VERSION,
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)

    def import_(self, data: str, *, replace: bool = False) -> int:
        """Validate and import a JSON profile export; refuses the entire payload if any term is invalid."""
        if type(replace) is not bool:
            raise ValueError("Expected replace to be a bool")
        imported, _ = self._import_internal(data, replace=replace, persist=True)
        return imported

    def _import_internal(self, data: str, *, replace: bool, persist: bool) -> tuple[int, bool]:
        if type(data) is not str:
            raise ValueError("Expected profile import data to be a string")
        try:
            encoded = data.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Profile import data is not valid UTF-8") from None
        if len(encoded) > MAX_EXPORT_BYTES:
            raise ValueError("Profile import data exceeds size limit")
        try:
            obj = _JSON_DECODE(data)
        except (ValueError, RecursionError):
            raise ValueError("Profile import data is not valid JSON") from None
        if type(obj) is not dict:
            raise ValueError("Profile import root must be a JSON object")
        if obj.get("version") != PROFILE_VERSION or type(obj.get("version")) is not int:
            raise ValueError("Unsupported profile version")
        if obj.get("profileId") != self._profile_id:
            raise ValueError("Profile ID mismatch")

        raw_terms = obj.get("terms")
        if not isinstance(raw_terms, list) or len(raw_terms) > MAX_PROFILE_TERMS:
            raise ValueError("Invalid or oversized terms list in profile import")

        parsed_terms: list[_TermRecord] = []
        scrubbed_context = False
        for item in raw_terms:
            if type(item) is not dict:
                raise ValueError("Term entry must be a JSON object")
            src = item.get("source")
            tgt = item.get("target")
            status = item.get("status")
            mode = item.get("mode")
            confirmations = item.get("confirmations")
            undone = item.get("undone")
            last_used = item.get("lastUsed")
            raw_ctx = item.get("context", [])
            manual = item.get("manual", False)
            pending_rec = item.get("pendingRecordingId")

            if src is not None and type(src) is not str:
                raise ValueError("Term source must be a string or null")
            if type(tgt) is not str:
                raise ValueError("Term target must be a string")
            if status not in ("candidate", "active", "suppressed"):
                raise ValueError("Invalid term status")
            if mode not in ("always", "evidence"):
                raise ValueError("Invalid term mode")
            if type(confirmations) is not int or confirmations < 0:
                raise ValueError("Invalid term confirmations")
            if type(undone) is not int or undone < 0:
                raise ValueError("Invalid term undone count")
            if type(last_used) is not int:
                raise ValueError("Invalid term lastUsed")
            if type(manual) is not bool:
                raise ValueError("Invalid term manual flag")
            if pending_rec is not None:
                _validate_id(pending_rec, "pendingRecordingId")
            if not isinstance(raw_ctx, list) or len(raw_ctx) > MAX_CONTEXT_WORDS:
                raise ValueError("Invalid term context")
            clean_ctx: list[str] = []
            for w in raw_ctx:
                if type(w) is not str:
                    raise ValueError("Context word must be a string")
                norm_w = _normalize_context_word(w)
                if norm_w is None or norm_w != w:
                    raise ValueError("Invalid context word in profile import")
                clean_ctx.append(norm_w)

            if _has_hidden(tgt) or (src is not None and _has_hidden(src)):
                raise ValueError("Imported term contains hidden or surrogate characters")
            clean_tgt = tgt.strip(" ")
            clean_src: str | None = src.strip(" ") if src is not None else None
            # Gate rules 1 and 2 checked on every imported term; whole import refused on failure.
            if clean_src is None:
                _validate_phrase_only(clean_tgt)
                if mode != "evidence":
                    raise ValueError("Phrase-only term must use evidence mode")
            else:
                if (
                    not clean_src
                    or not clean_tgt
                    or clean_src == clean_tgt
                    or len(clean_src) > MAX_TERM_CHARS
                    or len(clean_tgt) > MAX_TERM_CHARS
                ):
                    raise ValueError("Invalid term source or target")
                su = _extract_units(clean_src)
                tu = _extract_units(clean_tgt)
                if not su or not tu or len(su) > MAX_TERM_UNITS or len(tu) > MAX_TERM_UNITS:
                    raise ValueError("Term exceeds unit limits")
                if not _check_glossary_usable(clean_src, clean_tgt):
                    raise ValueError("Imported term violates protected review rules")
                if mode == "always" and self._compute_mode(clean_src, clean_tgt) != "always":
                    mode = "evidence"

            if not self._track_context and clean_ctx:
                scrubbed_context = True
            term_context = tuple(sorted(set(clean_ctx))[:MAX_CONTEXT_WORDS]) if self._track_context else ()
            parsed_terms.append(
                _TermRecord(
                    source=clean_src,
                    target=clean_tgt,
                    status=status,
                    mode=mode,
                    confirmations=confirmations,
                    undone=undone,
                    last_used=last_used,
                    context=term_context,
                    manual=manual,
                    pending_recording_id=pending_rec if status != "active" else None,
                )
            )

        raw_formats = obj.get("formats", {})
        if type(raw_formats) is not dict:
            raise ValueError("Invalid formats object in profile import")
        parsed_formats: dict[str, _FormatSlot] = {}
        raw_pending = raw_formats.get("pending", {})
        if raw_pending is None:
            raw_pending = {}
        if type(raw_pending) is not dict:
            raise ValueError("Invalid pending formats in profile import")
        for key in ("numberStyle", "punctuationStyle", "pauseParagraphs"):
            val = raw_formats.get(key)
            allowed = _VALID_FORMATS[key]
            if val is not None and not any(type(val) is type(opt) and val == opt for opt in allowed):
                raise ValueError("Invalid format value in profile import")
            p_val = None
            p_rec = None
            if key in raw_pending:
                entry = raw_pending[key]
                if type(entry) is not dict:
                    raise ValueError("Invalid pending format entry")
                pv = entry.get("value")
                pr = entry.get("recordingId")
                _validate_id(pr, "pending format recordingId")
                if not any(type(pv) is type(opt) and pv == opt for opt in allowed):
                    raise ValueError("Invalid pending format value")
                p_val, p_rec = pv, pr
            parsed_formats[key] = _FormatSlot(active=val, pending_value=p_val, pending_recording_id=p_rec)

        # Apply validated payload atomically.
        if replace:
            self._terms.clear()
            self._formats = parsed_formats
        else:
            for key, slot in parsed_formats.items():
                if slot.active is not None:
                    self._formats[key] = slot
                elif self._formats[key].active is None and slot.pending_value is not None:
                    self._formats[key] = slot

        imported = 0
        for rec in parsed_terms:
            k = self._key(rec.source, rec.target)
            if k not in self._terms and not self._make_room():
                break
            self._terms[k] = rec
            imported += 1

        if persist:
            self._persist()
        return imported, scrubbed_context

    def erase_all(self) -> None:
        """Erase all learned terms, candidates, format preferences, and backing storage."""
        self._terms.clear()
        self._seen.clear()
        self._formats = {
            "numberStyle": _FormatSlot(),
            "punctuationStyle": _FormatSlot(),
            "pauseParagraphs": _FormatSlot(),
        }
        if self._store is not None:
            self._store.erase(self._profile_id)


__all__ = [
    "DisplayHints",
    "FileProfileStore",
    "LearnReason",
    "MAX_CONTEXT_WORDS",
    "MAX_PHRASES",
    "MAX_PHRASE_CHARS",
    "MAX_PROFILE_TERMS",
    "MAX_TERM_CHARS",
    "MAX_TERM_UNITS",
    "NumberStyle",
    "PROFILE_VERSION",
    "ProfileStore",
    "ProfileTerm",
    "PunctuationStyle",
    "TermMode",
    "TermProfile",
    "TermStatus",
    "are_similar_sounding",
    "sound_key",
]
