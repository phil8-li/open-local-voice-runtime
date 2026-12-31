/**
 * Personal terms profile and display format preferences (Goal 5: D1-D8).
 *
 * Zero runtime dependencies (imports only from `./review.js`). Zero network calls, no audio or
 * whole sentences stored, and no user terms in error messages. Matches `local_voice_runtime/profile.py`.
 */
import { glossaryReviewer } from "./review.js";
export const PROFILE_VERSION = 1;
export const MAX_PROFILE_TERMS = 1000;
export const MAX_PHRASES = 64;
export const MAX_PHRASE_CHARS = 1024;
export const MAX_TERM_CHARS = 64;
export const MAX_TERM_UNITS = 8;
export const MAX_CONTEXT_WORDS = 8;
const MAX_EDIT_RUNS = 3;
const MAX_TRIMMED_UNITS = 400;
const MAX_SEEN_ENTRIES = 2048;
const MAX_EXPORT_BYTES = 2 * 1024 * 1024;
const SIMILARITY_THRESHOLD_PCT = 75;
const SPELLING_FLOOR_PCT = 15;
// GB2312 level-1 (3,755 characters) sorted in pinyin order: delta-encoded start codes from -20319.
const GB_V0 = -20319;
const GB_D = [
    2, 13, 9, 3, 9, 18, 8, 15, 12, 179, 15, 4, 6, 24, 12, 4, 4, 6, 171, 21, 9, 1, 11, 7, 5, 5, 5, 2, 11,
    3, 10, 175, 9, 6, 10, 15, 16, 5, 12, 178, 1, 7, 6, 5, 7, 2, 12, 6, 1, 4, 3, 8, 3, 6, 6, 174, 15, 5,
    12, 3, 7, 19, 16, 9, 169, 9, 1, 10, 7, 15, 6, 4, 9, 12, 13, 1, 170, 8, 17, 11, 12, 15, 15, 1, 1,
    207, 2, 6, 11, 9, 10, 17, 1, 2, 169, 15, 9, 18, 6, 3, 11, 3, 16, 3, 6, 163, 7, 19, 3, 9, 18, 2, 4,
    5, 9, 7, 180, 9, 5, 14, 14, 21, 6, 10, 215, 17, 202, 13, 28, 27, 182, 25, 2, 17, 25, 7, 10, 173,
    4, 5, 6, 7, 4, 15, 4, 2, 4, 4, 7, 5, 4, 2, 8, 173, 4, 4, 7, 3, 15, 7, 9, 2, 11, 3, 196, 1, 14, 11,
    13, 5, 12, 14, 11, 171, 6, 20, 14, 6, 2, 7, 12, 9, 6, 171, 6, 12, 1, 16, 3, 8, 14, 9, 8, 2, 6, 6,
    1, 179, 3, 15, 7, 5, 3, 1, 5, 1, 2, 1, 1, 11, 7, 2, 2, 7, 1, 168, 4, 4, 3, 1, 1, 2, 4, 1, 7, 6, 6,
    8, 5, 7, 9, 2, 14, 179, 4, 4, 2, 5, 9, 9, 15, 36, 165, 22, 8, 15, 5, 11, 13, 2, 8, 175, 11, 8, 2,
    4, 5, 3, 2, 10, 2, 1, 10, 3, 10, 2, 3, 2, 2, 3, 4, 166, 3, 4, 3, 1, 1, 9, 2, 16, 8, 11, 12, 16,
    173, 47, 10, 195, 2, 4, 2, 3, 4, 4, 4, 16, 8, 3, 13, 3, 11, 3, 8, 171, 9, 18, 13, 11, 1, 4, 15, 8,
    5, 3, 172, 13, 4, 11, 2, 6, 3, 11, 7, 2, 17, 10, 195, 10, 3, 9, 29, 197, 13, 26, 20, 180, 21, 10,
    15, 7, 9, 19, 172, 6, 14, 16, 33, 17, 177, 15, 53, 178, 18, 1, 15, 21, 206, 20, 10, 12, 3, 7, 4,
    3, 14, 4, 1, 1, 4, 176, 6, 17, 15, 10, 10, 16, 177, 43, 11, 14, 188, 2, 1, 6, 7, 6, 2, 11, 15, 7,
    4, 8, 2, 4, 2,
];
const GB_V = (() => {
    const out = [GB_V0];
    for (let i = 0; i < GB_D.length; i++)
        out.push(out[i] + GB_D[i]);
    return out;
})();
const GB_P = ("a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu ca cai can cang " +
    "cao ce ceng cha chai chan chang chao che chen cheng chi chong chou chu chuai chuan chuang chui " +
    "chun chuo ci cong cou cu cuan cui cun cuo da dai dan dang dao de deng di dian diao die ding diu " +
    "dong dou du duan dui dun duo e en er fa fan fang fei fen feng fo fou fu ga gai gan gang gao ge " +
    "gei gen geng gong gou gu gua guai guan guang gui gun guo ha hai han hang hao he hei hen heng " +
    "hong hou hu hua huai huan huang hui hun huo ji jia jian jiang jiao jie jin jing jiong jiu ju " +
    "juan jue jun ka kai kan kang kao ke ken keng kong kou ku kua kuai kuan kuang kui kun kuo la lai " +
    "lan lang lao le lei leng li lia lian liang liao lie lin ling liu long lou lu lv luan lue lun luo " +
    "ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu na nai nan nang nao " +
    "ne nei nen neng ni nian niang niao nie nin ning niu nong nu nv nuan nue nuo o ou pa pai pan pang " +
    "pao pei pen peng pi pian piao pie pin ping po pu qi qia qian qiang qiao qie qin qing qiong qiu " +
    "qu quan que qun ran rang rao re ren reng ri rong rou ru ruan rui run ruo sa sai san sang sao se " +
    "sen seng sha shai shan shang shao she shen sheng shi shou shu shua shuai shuan shuang shui shun " +
    "shuo si song sou su suan sui sun suo ta tai tan tang tao te teng ti tian tiao tie ting tong tou " +
    "tu tuan tui tun tuo wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao xie xin xing xiong " +
    "xiu xu xuan xue xun ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun za zai zan zang " +
    "zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhen zheng zhi zhong zhou zhu zhua zhuai zhuan " +
    "zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo").split(" ");
const chars = (list) => list.replace(/ ?(\w+)/g, "\\u{$1}");
const HAN = chars("3005-3007 3021-3029 3041-3096 309d-309f 30a1-30fa 30fc-30ff 3105-312f 3400-9fff f900-faff 20000-3ffff");
const LETTERS = "0-9A-Za-z" + chars("aa b2 b3 b5 b9 ba bc-be c0-d6 d8-f6 f8-1fff 20d0-218f 2460-24ff 2c00-2dff a640-d7ff fe20-fe2f ff10-ff19 ff21-ff3a ff41-ff5a ff66-ffdc 10000-1cfff 1d400-1efff");
const UNIT = new RegExp(`[${HAN}]|[${LETTERS}]+`, "gu");
const HAS_HAN = new RegExp(`[${HAN}]`, "u");
const HAS_LATIN = /[A-Za-z\u00c0-\u024f]/;
const HAS_DIGIT = /[0-9\uff10-\uff19]/;
const CJK_BMP = /[\u3400-\u9fff]/;
const NON_SOUND_CHARS = /[^0-9a-z\u00c0-\u024f\u3400-\u9fff]/g;
const HIDDEN = /(?! )[\s\p{Cc}\p{NChar}\p{DI}\u2800\ufff9-\ufffb]/u;
function hasLoneSurrogate(s) {
    for (let i = 0; i < s.length; i++) {
        const c = s.charCodeAt(i);
        if (c >= 0xd800 && c <= 0xdbff) {
            const next = s.charCodeAt(i + 1);
            if (next >= 0xdc00 && next <= 0xdfff)
                i++;
            else
                return true;
        }
        else if (c >= 0xdc00 && c <= 0xdfff) {
            return true;
        }
    }
    return false;
}
function hasHidden(s) {
    return hasLoneSurrogate(s) || HIDDEN.test(s);
}
function stripAsciiSpace(s) {
    return s.replace(/^ +| +$/g, "");
}
function validateId(value, name) {
    if (typeof value !== "string" || !value || hasHidden(value) || utf8ByteLength(value) > 256) {
        throw new Error(`Expected ${name} to be a valid non-empty string up to 256 bytes`);
    }
    return value;
}
const KEY_REPLACES = [
    ["zh", "z"], ["ch", "c"], ["sh", "s"], ["ph", "f"], ["ck", "k"], ["wr", "r"], ["kn", "n"],
    ["wh", "w"], ["ght", "t"], ["dge", "j"], ["tion", "sn"], ["x", "ks"], ["qu", "k"], ["ng", "n"],
];
const CONSONANT_MERGE = { c: "k", q: "k", g: "k", b: "p", d: "t", v: "f", z: "s" };
const FORMAT_KEYS = {
    number_style: "numberStyle",
    numberStyle: "numberStyle",
    punctuation_style: "punctuationStyle",
    punctuationStyle: "punctuationStyle",
    pause_paragraphs: "pauseParagraphs",
    pauseParagraphs: "pauseParagraphs",
};
const VALID_FORMATS = {
    numberStyle: ["digits", "words"],
    punctuationStyle: ["full", "light"],
    pauseParagraphs: [true, false],
};
let gbMapCache;
function loadGbMap() {
    if (gbMapCache !== undefined)
        return gbMapCache;
    try {
        const bytes = [];
        const vals = [];
        for (let hi = 0xb0; hi <= 0xd7; hi++) {
            const maxLo = hi === 0xd7 ? 0xf9 : 0xfe;
            for (let lo = 0xa1; lo <= maxLo; lo++) {
                bytes.push(hi, lo);
                vals.push(hi * 256 + lo - 65536);
            }
        }
        const decoded = new TextDecoder("gb2312", { fatal: true }).decode(new Uint8Array(bytes));
        if (decoded.length !== vals.length) {
            gbMapCache = null;
            return null;
        }
        const map = new Map();
        let pIdx = 0;
        for (let i = 0; i < vals.length; i++) {
            const v = vals[i];
            while (pIdx + 1 < GB_V.length && GB_V[pIdx + 1] <= v)
                pIdx++;
            map.set(decoded[i], GB_P[pIdx]);
        }
        gbMapCache = map;
    }
    catch {
        gbMapCache = null;
    }
    return gbMapCache;
}
function codePointLen(s) {
    let n = 0;
    for (const _ of s)
        n++;
    return n;
}
function compareCodePoints(a, b) {
    let i = 0, j = 0;
    while (i < a.length && j < b.length) {
        const ca = a.codePointAt(i);
        const cb = b.codePointAt(j);
        if (ca !== cb)
            return ca - cb;
        i += ca > 0xffff ? 2 : 1;
        j += cb > 0xffff ? 2 : 1;
    }
    return (a.length - i) - (b.length - j);
}
function utf8ByteLength(s) {
    return new TextEncoder().encode(s).length;
}
function romanize(text) {
    const gb = loadGbMap();
    let out = "";
    for (const ch of text.toLowerCase()) {
        if (CJK_BMP.test(ch)) {
            const py = gb?.get(ch);
            out += ` ${py ?? ch} `;
        }
        else {
            out += ch;
        }
    }
    return out.replace(/\s+/g, " ").trim();
}
function soundLetters(text) {
    return romanize(text).replace(NON_SOUND_CHARS, "");
}
export function soundKey(text) {
    if (typeof text !== "string")
        throw new TypeError("Expected text to be a string");
    let s = soundLetters(text);
    if (!s)
        return "";
    for (const [src, dst] of KEY_REPLACES)
        s = s.replaceAll(src, dst);
    s = s.replace(/c(?=[eiy])/g, "s");
    s = s.replace(/(.)\1+/gu, "$1");
    s = s.replace(/[cqgbdvz]/g, (ch) => CONSONANT_MERGE[ch]);
    const cps = [...s];
    const head = cps[0] ?? "";
    const tail = cps.slice(1).join("").replace(/[aeiouyhw]/g, "");
    const headNorm = "aeiouy".includes(head) && head.length === 1 ? "a" : head;
    return headNorm + tail;
}
function levenshtein(a, b) {
    if (a === b)
        return 0;
    const ca = [...a], cb = [...b];
    if (!ca.length)
        return cb.length;
    if (!cb.length)
        return ca.length;
    const row = Array.from({ length: cb.length + 1 }, (_, i) => i);
    for (let i = 1; i <= ca.length; i++) {
        let prev = row[0];
        row[0] = i;
        const x = ca[i - 1];
        for (let j = 1; j <= cb.length; j++) {
            const cost = x === cb[j - 1] ? 0 : 1;
            const cur = row[j];
            row[j] = Math.min(cur + 1, row[j - 1] + 1, prev + cost);
            prev = cur;
        }
    }
    return row[cb.length];
}
function simAtLeast(a, b, pct) {
    const n = Math.max(codePointLen(a), codePointLen(b));
    if (n === 0)
        return false;
    const d = levenshtein(a, b);
    return 100 * (n - d) >= pct * n;
}
function onsetsAgree(ka, kb) {
    const ca = [...ka], cb = [...kb];
    if (!ca.length || !cb.length)
        return false;
    return (ca[0] === cb[0] ||
        (ca[0] === "a" && ca[1] === cb[0]) ||
        (cb[0] === "a" && cb[1] === ca[0]));
}
function passesSoundGate(source, target) {
    const la = soundLetters(source), lb = soundLetters(target);
    const ka = soundKey(source), kb = soundKey(target);
    if (!onsetsAgree(ka, kb))
        return false;
    if (!simAtLeast(la, lb, SPELLING_FLOOR_PCT))
        return false;
    return simAtLeast(la, lb, SIMILARITY_THRESHOLD_PCT) || simAtLeast(ka, kb, SIMILARITY_THRESHOLD_PCT);
}
function extractUnits(text) {
    const out = [];
    UNIT.lastIndex = 0;
    let m;
    while ((m = UNIT.exec(text)) !== null) {
        out.push([m.index, m.index + m[0].length, m[0]]);
    }
    return out;
}
function checkGlossaryUsable(source, target) {
    try {
        glossaryReviewer([{ source, target, kind: "homophone" }]);
        return true;
    }
    catch {
        return false;
    }
}
function validatePhraseOnly(target) {
    if (typeof target !== "string")
        throw new Error("Expected target to be a string");
    if (hasHidden(target))
        throw new Error("Term target contains hidden or surrogate characters");
    const clean = stripAsciiSpace(target);
    if (!clean || codePointLen(clean) > MAX_TERM_CHARS) {
        throw new Error("Term target is empty or too long");
    }
    const units = extractUnits(clean);
    if (!units.length || units.length > MAX_TERM_UNITS) {
        throw new Error("Term target must contain 1 to 8 units");
    }
}
function classifyPair(source, target) {
    if (hasHidden(source) || hasHidden(target))
        return "protected";
    const src = stripAsciiSpace(source), tgt = stripAsciiSpace(target);
    if (!src || !tgt || src === tgt)
        return "no-change";
    if (codePointLen(src) > MAX_TERM_CHARS || codePointLen(tgt) > MAX_TERM_CHARS)
        return "too-long";
    const su = extractUnits(src), tu = extractUnits(tgt);
    if (!su.length || !tu.length || su.length > MAX_TERM_UNITS || tu.length > MAX_TERM_UNITS)
        return "too-long";
    if (!checkGlossaryUsable(src, tgt))
        return "protected";
    if (!passesSoundGate(src, tgt))
        return "not-similar";
    return "ok";
}
export function areSimilarSounding(source, target) {
    if (typeof source !== "string" || typeof target !== "string")
        return false;
    return classifyPair(source, target) === "ok";
}
function normalizeContextWord(token) {
    if (!token || codePointLen(token) > MAX_TERM_CHARS || hasHidden(token) || HAS_DIGIT.test(token))
        return null;
    const units = extractUnits(token);
    if (units.length !== 1 || units[0][0] !== 0 || units[0][1] !== token.length)
        return null;
    const low = token.toLowerCase();
    if (HAS_HAN.test(low))
        return low;
    if (codePointLen(low) >= 2 && HAS_LATIN.test(low))
        return low;
    return null;
}
function extractContextWords(text) {
    const out = new Set();
    for (const [, , tok] of extractUnits(text)) {
        const w = normalizeContextWord(tok);
        if (w !== null)
            out.add(w);
    }
    return out;
}
function diffRuns(recognized, edited) {
    const recUnits = extractUnits(recognized);
    const edUnits = extractUnits(edited);
    let start = 0;
    const minLen = Math.min(recUnits.length, edUnits.length);
    while (start < minLen && recUnits[start][2] === edUnits[start][2])
        start++;
    let endR = recUnits.length, endE = edUnits.length;
    while (endR > start && endE > start && recUnits[endR - 1][2] === edUnits[endE - 1][2]) {
        endR--;
        endE--;
    }
    const recTrim = recUnits.slice(start, endR);
    const edTrim = edUnits.slice(start, endE);
    if (!recTrim.length && !edTrim.length)
        return "no-change";
    if (recTrim.length > MAX_TRIMMED_UNITS || edTrim.length > MAX_TRIMMED_UNITS)
        return "rewrite";
    const a = recTrim.map((u) => u[2]);
    const b = edTrim.map((u) => u[2]);
    const m = a.length, n = b.length;
    const dp = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
    for (let i = m - 1; i >= 0; i--) {
        const row = dp[i], nextRow = dp[i + 1];
        const ai = a[i];
        for (let j = n - 1; j >= 0; j--) {
            if (ai === b[j])
                row[j] = nextRow[j + 1] + 1;
            else {
                const v1 = nextRow[j], v2 = row[j + 1];
                row[j] = v1 >= v2 ? v1 : v2;
            }
        }
    }
    const runs = [];
    let i = 0, j = 0;
    while (i < m || j < n) {
        if (i < m && j < n && a[i] === b[j]) {
            i++;
            j++;
            continue;
        }
        const ds = i, is_ = j;
        while ((i < m || j < n) && !(i < m && j < n && a[i] === b[j])) {
            if (i < m && (j === n || dp[i + 1][j] >= dp[i][j + 1]))
                i++;
            else
                j++;
        }
        runs.push([ds, i, is_, j]);
    }
    if (runs.length > MAX_EDIT_RUNS)
        return "rewrite";
    const totalUnits = Math.max(recUnits.length, edUnits.length);
    const changedUnits = runs.reduce((acc, [ds, de, is_, ie]) => acc + Math.max(de - ds, ie - is_), 0);
    if (totalUnits >= 5 && changedUnits * 100 > totalUnits * 40)
        return "rewrite";
    const out = [];
    for (const [ds, de, is_, ie] of runs) {
        if (ds === de || is_ === ie) {
            out.push(["", "", []]);
            continue;
        }
        const srcText = recognized.slice(recTrim[ds][0], recTrim[de - 1][1]);
        const tgtText = edited.slice(edTrim[is_][0], edTrim[ie - 1][1]);
        const exclStart = start + is_, exclEnd = start + ie;
        const excluded = new Set([
            ...extractUnits(srcText).map((u) => u[2].toLowerCase()),
            ...extractUnits(tgtText).map((u) => u[2].toLowerCase()),
        ]);
        const ctxSet = new Set();
        for (let idx = 0; idx < edUnits.length; idx++) {
            if (idx >= exclStart && idx < exclEnd)
                continue;
            const w = normalizeContextWord(edUnits[idx][2]);
            if (w !== null && !excluded.has(w))
                ctxSet.add(w);
        }
        const ctx = [...ctxSet].sort(compareCodePoints).slice(0, MAX_CONTEXT_WORDS);
        out.push([srcText, tgtText, ctx]);
    }
    return out;
}
function targetIsName(srcUnits, tgtUnits, target) {
    let hasCapital = false;
    for (const ch of target) {
        if (ch !== ch.toLowerCase()) {
            hasCapital = true;
            break;
        }
    }
    const hasDigit = HAS_DIGIT.test(target);
    const digitFreeMixed = !hasDigit && HAS_HAN.test(target) && HAS_LATIN.test(target);
    const joinsUnits = tgtUnits.length < srcUnits.length;
    return hasCapital || digitFreeMixed || joinsUnits;
}
function isEdge(ch) {
    const code = ch.charCodeAt(0);
    return (code >= 48 && code <= 57) || (code >= 65 && code <= 90) || (code >= 97 && code <= 122) || code === 95;
}
function textContainsSource(text, source) {
    const lowText = text.toLowerCase(), lowSrc = source.toLowerCase();
    if (!lowSrc)
        return false;
    let at = lowText.indexOf(lowSrc);
    while (at >= 0) {
        const end = at + lowSrc.length;
        const leftOk = !(isEdge(lowSrc[0]) && at > 0 && isEdge(lowText[at - 1]));
        const rightOk = !(isEdge(lowSrc[lowSrc.length - 1]) && end < lowText.length && isEdge(lowText[end]));
        if (leftOk && rightOk)
            return true;
        at = lowText.indexOf(lowSrc, at + 1);
    }
    return false;
}
function isSafeInt(v) {
    return typeof v === "number" && Number.isSafeInteger(v);
}
function canonicalJson(value) {
    if (value === null || typeof value !== "object")
        return JSON.stringify(value);
    if (Array.isArray(value))
        return "[" + value.map(canonicalJson).join(",") + "]";
    const obj = value;
    const keys = Object.keys(obj).sort(compareCodePoints);
    return "{" + keys.map((k) => JSON.stringify(k) + ":" + canonicalJson(obj[k])).join(",") + "}";
}
function compareRecords(a, b) {
    const c = compareCodePoints(a.target, b.target);
    return c !== 0 ? c : compareCodePoints(a.source ?? "", b.source ?? "");
}
export function createTermProfile(profileId, options = {}) {
    validateId(profileId, "profileId");
    const store = options.store;
    const trackContext = options.trackContext ?? true;
    if (typeof trackContext !== "boolean")
        throw new Error("Expected trackContext to be a boolean");
    const terms = new Map();
    const seenSet = new Map();
    let formats = {
        numberStyle: { active: null, pendingValue: null, pendingRecordingId: null },
        punctuationStyle: { active: null, pendingValue: null, pendingRecordingId: null },
        pauseParagraphs: { active: null, pendingValue: null, pendingRecordingId: null },
    };
    let chain = Promise.resolve();
    let pendingError = null;
    const enqueue = (op) => {
        chain = chain.then(async () => {
            try {
                await op();
            }
            catch {
                pendingError = new Error("Profile store operation failed");
            }
        });
    };
    const termKey = (source, target) => `${source === null ? "\0" : source.toLowerCase()}\u0001${target}`;
    const toPublic = (r) => ({
        source: r.source,
        target: r.target,
        status: r.status,
        mode: r.mode,
        confirmations: r.confirmations,
        undone: r.undone,
        lastUsed: r.lastUsed,
        context: [...r.context],
        manual: r.manual,
    });
    const recordSeen = (phrase) => {
        const k = phrase.toLowerCase();
        if (!k)
            return;
        if (seenSet.has(k))
            seenSet.delete(k);
        seenSet.set(k, true);
        if (seenSet.size > MAX_SEEN_ENTRIES) {
            const oldest = seenSet.keys().next().value;
            if (oldest !== undefined)
                seenSet.delete(oldest);
        }
    };
    const wasSeen = (source) => {
        const low = source.toLowerCase();
        if (seenSet.has(low))
            return true;
        const joined = extractUnits(low).map((u) => u[2]).join(" ");
        return seenSet.has(joined);
    };
    const computeMode = (source, target) => {
        if (source === null)
            return "evidence";
        const su = extractUnits(source), tu = extractUnits(target);
        if (su.length < 2)
            return "evidence";
        if (wasSeen(source))
            return "evidence";
        if (!targetIsName(su, tu, target))
            return "evidence";
        return "always";
    };
    const mergeContext = (existing, incoming) => {
        if (!trackContext || !incoming.length)
            return existing;
        return [...new Set([...existing, ...incoming])].sort(compareCodePoints).slice(0, MAX_CONTEXT_WORDS);
    };
    const compareEvictionKey = (a, b) => {
        const c = compareCodePoints(a.target, b.target);
        return c !== 0 ? c : compareCodePoints((a.source ?? "").toLowerCase(), (b.source ?? "").toLowerCase());
    };
    const makeRoom = () => {
        if (terms.size < MAX_PROFILE_TERMS)
            return true;
        for (const status of ["candidate", "suppressed"]) {
            let victimKey = null;
            let victimRec = null;
            for (const [k, rec] of terms) {
                if (rec.status !== status)
                    continue;
                if (victimRec === null ||
                    rec.lastUsed < victimRec.lastUsed ||
                    (rec.lastUsed === victimRec.lastUsed && compareEvictionKey(rec, victimRec) < 0)) {
                    victimKey = k;
                    victimRec = rec;
                }
            }
            if (victimKey !== null) {
                terms.delete(victimKey);
                return true;
            }
        }
        return false;
    };
    const persist = () => {
        if (!store)
            return;
        const snapshot = exportData();
        enqueue(() => store.save(profileId, snapshot));
    };
    const exportData = () => {
        const sorted = [...terms.values()].sort(compareRecords);
        const termsOut = sorted.map((rec) => {
            const entry = {
                confirmations: rec.confirmations,
                context: [...rec.context],
                lastUsed: rec.lastUsed,
                manual: rec.manual,
                mode: rec.mode,
                source: rec.source,
                status: rec.status,
                target: rec.target,
                undone: rec.undone,
            };
            if (rec.status !== "active" && rec.pendingRecordingId !== null) {
                entry.pendingRecordingId = rec.pendingRecordingId;
            }
            return entry;
        });
        const formatsOut = {
            numberStyle: formats.numberStyle.active,
            pauseParagraphs: formats.pauseParagraphs.active,
            punctuationStyle: formats.punctuationStyle.active,
        };
        const pending = {};
        for (const k of ["numberStyle", "pauseParagraphs", "punctuationStyle"]) {
            const slot = formats[k];
            if (slot.pendingValue !== null && slot.pendingRecordingId !== null) {
                pending[k] = { recordingId: slot.pendingRecordingId, value: slot.pendingValue };
            }
        }
        if (Object.keys(pending).length)
            formatsOut.pending = pending;
        return canonicalJson({ formats: formatsOut, profileId, terms: termsOut, version: PROFILE_VERSION });
    };
    const importInternal = (data, replace, shouldPersist) => {
        if (typeof data !== "string")
            throw new Error("Expected profile import data to be a string");
        if (hasLoneSurrogate(data))
            throw new Error("Profile import data is not valid UTF-8");
        if (utf8ByteLength(data) > MAX_EXPORT_BYTES)
            throw new Error("Profile import data exceeds size limit");
        let obj;
        try {
            obj = JSON.parse(data);
        }
        catch {
            throw new Error("Profile import data is not valid JSON");
        }
        if (!obj || typeof obj !== "object" || Array.isArray(obj))
            throw new Error("Profile import root must be a JSON object");
        const root = obj;
        if (root.version !== PROFILE_VERSION)
            throw new Error("Unsupported profile version");
        if (root.profileId !== profileId)
            throw new Error("Profile ID mismatch");
        if (!Array.isArray(root.terms) || root.terms.length > MAX_PROFILE_TERMS) {
            throw new Error("Invalid or oversized terms list in profile import");
        }
        const parsedTerms = [];
        let scrubbedContext = false;
        for (const raw of root.terms) {
            if (!raw || typeof raw !== "object" || Array.isArray(raw))
                throw new Error("Term entry must be a JSON object");
            const item = raw;
            const src = item.source, tgt = item.target, status = item.status;
            const rawMode = item.mode;
            const confirmations = item.confirmations, undone = item.undone, lastUsed = item.lastUsed;
            const rawCtx = item.context === undefined ? [] : item.context;
            const manual = item.manual === undefined ? false : item.manual;
            const pendingRec = item.pendingRecordingId ?? null;
            if (src !== null && typeof src !== "string")
                throw new Error("Term source must be a string or null");
            if (typeof tgt !== "string")
                throw new Error("Term target must be a string");
            if (status !== "candidate" && status !== "active" && status !== "suppressed")
                throw new Error("Invalid term status");
            if (rawMode !== "always" && rawMode !== "evidence")
                throw new Error("Invalid term mode");
            let mode = rawMode;
            if (!isSafeInt(confirmations) || confirmations < 0)
                throw new Error("Invalid term confirmations");
            if (!isSafeInt(undone) || undone < 0)
                throw new Error("Invalid term undone count");
            if (!isSafeInt(lastUsed))
                throw new Error("Invalid term lastUsed");
            if (typeof manual !== "boolean")
                throw new Error("Invalid term manual flag");
            if (pendingRec !== null)
                validateId(pendingRec, "pendingRecordingId");
            if (!Array.isArray(rawCtx) || rawCtx.length > MAX_CONTEXT_WORDS)
                throw new Error("Invalid term context");
            const cleanCtx = [];
            for (const w of rawCtx) {
                if (typeof w !== "string")
                    throw new Error("Context word must be a string");
                const nw = normalizeContextWord(w);
                if (nw === null || nw !== w)
                    throw new Error("Invalid context word in profile import");
                cleanCtx.push(nw);
            }
            if (hasHidden(tgt) || (src !== null && hasHidden(src))) {
                throw new Error("Imported term contains hidden or surrogate characters");
            }
            const cleanTgt = stripAsciiSpace(tgt);
            const cleanSrc = src === null ? null : stripAsciiSpace(src);
            if (cleanSrc === null) {
                validatePhraseOnly(cleanTgt);
                if (mode !== "evidence")
                    throw new Error("Phrase-only term must use evidence mode");
            }
            else {
                if (!cleanSrc || !cleanTgt || cleanSrc === cleanTgt ||
                    codePointLen(cleanSrc) > MAX_TERM_CHARS || codePointLen(cleanTgt) > MAX_TERM_CHARS)
                    throw new Error("Invalid term source or target");
                const su = extractUnits(cleanSrc), tu = extractUnits(cleanTgt);
                if (!su.length || !tu.length || su.length > MAX_TERM_UNITS || tu.length > MAX_TERM_UNITS) {
                    throw new Error("Term exceeds unit limits");
                }
                if (!checkGlossaryUsable(cleanSrc, cleanTgt))
                    throw new Error("Imported term violates protected review rules");
                if (mode === "always" && computeMode(cleanSrc, cleanTgt) !== "always")
                    mode = "evidence";
            }
            if (!trackContext && cleanCtx.length)
                scrubbedContext = true;
            parsedTerms.push({
                source: cleanSrc,
                target: cleanTgt,
                status,
                mode,
                confirmations,
                undone,
                lastUsed,
                context: trackContext ? [...new Set(cleanCtx)].sort(compareCodePoints).slice(0, MAX_CONTEXT_WORDS) : [],
                manual,
                pendingRecordingId: status !== "active" ? pendingRec : null,
                lastRecordingId: null,
            });
        }
        const rawFormats = root.formats === undefined ? {} : root.formats;
        if (!rawFormats || typeof rawFormats !== "object" || Array.isArray(rawFormats)) {
            throw new Error("Invalid formats object in profile import");
        }
        const fmtObj = rawFormats;
        const rawPending = fmtObj.pending === undefined ? {} : fmtObj.pending;
        if (!rawPending || typeof rawPending !== "object" || Array.isArray(rawPending)) {
            throw new Error("Invalid pending formats in profile import");
        }
        const pendObj = rawPending;
        const parsedFormats = {
            numberStyle: { active: null, pendingValue: null, pendingRecordingId: null },
            punctuationStyle: { active: null, pendingValue: null, pendingRecordingId: null },
            pauseParagraphs: { active: null, pendingValue: null, pendingRecordingId: null },
        };
        for (const key of ["numberStyle", "punctuationStyle", "pauseParagraphs"]) {
            const val = fmtObj[key] ?? null;
            const allowed = VALID_FORMATS[key];
            if (val !== null && !allowed.includes(val)) {
                throw new Error("Invalid format value in profile import");
            }
            let pVal = null;
            let pRec = null;
            if (key in pendObj) {
                const entry = pendObj[key];
                if (!entry || typeof entry !== "object" || Array.isArray(entry))
                    throw new Error("Invalid pending format entry");
                const eo = entry;
                validateId(eo.recordingId, "pending format recordingId");
                if (!allowed.includes(eo.value))
                    throw new Error("Invalid pending format value");
                pVal = eo.value;
                pRec = eo.recordingId;
            }
            parsedFormats[key] = { active: val, pendingValue: pVal, pendingRecordingId: pRec };
        }
        if (replace) {
            terms.clear();
            formats = parsedFormats;
        }
        else {
            for (const key of ["numberStyle", "punctuationStyle", "pauseParagraphs"]) {
                const slot = parsedFormats[key];
                if (slot.active !== null)
                    formats[key] = slot;
                else if (formats[key].active === null && slot.pendingValue !== null)
                    formats[key] = slot;
            }
        }
        let imported = 0;
        for (const rec of parsedTerms) {
            const k = termKey(rec.source, rec.target);
            if (!terms.has(k) && !makeRoom())
                break;
            terms.set(k, rec);
            imported++;
        }
        if (shouldPersist)
            persist();
        return [imported, scrubbedContext];
    };
    // Synchronous initial load only; async ProfileStore MUST use openTermProfile().
    if (store) {
        const loaded = store.load(profileId);
        if (loaded !== null && typeof loaded === "object" && typeof loaded.then === "function") {
            throw new Error("Use openTermProfile() with an asynchronous ProfileStore");
        }
        if (typeof loaded === "string") {
            const [, scrubbed] = importInternal(loaded, true, false);
            if (scrubbed)
                persist();
        }
    }
    return {
        get profileId() { return profileId; },
        learn(recordingId, recognized, edited, { now }) {
            validateId(recordingId, "recordingId");
            if (typeof recognized !== "string" || typeof edited !== "string")
                throw new Error("Expected recognized and edited to be strings");
            if (!isSafeInt(now))
                throw new Error("Expected now to be an integer timestamp (Unix ms)");
            if (hasHidden(recognized) || hasHidden(edited))
                return ["protected"];
            const diff = diffRuns(recognized, edited);
            if (diff === "no-change")
                return ["no-change"];
            if (diff === "rewrite")
                return ["rewrite"];
            const reasons = [];
            let changed = false;
            for (const [srcRaw, tgtRaw, ctxWords] of diff) {
                const src = stripAsciiSpace(srcRaw), tgt = stripAsciiSpace(tgtRaw);
                if (!src || !tgt) {
                    reasons.push("not-similar");
                    continue;
                }
                const verdict = classifyPair(src, tgt);
                if (verdict !== "ok") {
                    reasons.push(verdict);
                    continue;
                }
                const k = termKey(src, tgt);
                const existing = terms.get(k);
                if (!existing) {
                    if (!makeRoom()) {
                        reasons.push("full");
                        continue;
                    }
                    terms.set(k, {
                        source: src,
                        target: tgt,
                        status: "candidate",
                        mode: computeMode(src, tgt),
                        confirmations: 1,
                        undone: 0,
                        lastUsed: now,
                        context: trackContext ? [...ctxWords] : [],
                        manual: false,
                        pendingRecordingId: recordingId,
                        lastRecordingId: recordingId,
                    });
                    reasons.push("learned");
                    changed = true;
                }
                else if (existing.status === "candidate") {
                    if (existing.pendingRecordingId === recordingId) {
                        existing.lastUsed = Math.max(existing.lastUsed, now);
                        existing.context = mergeContext(existing.context, ctxWords);
                        reasons.push("known");
                        changed = true;
                    }
                    else {
                        existing.status = "active";
                        existing.confirmations = 2;
                        existing.undone = 0;
                        existing.lastUsed = Math.max(existing.lastUsed, now);
                        existing.context = mergeContext(existing.context, ctxWords);
                        existing.pendingRecordingId = null;
                        existing.lastRecordingId = recordingId;
                        if (existing.mode === "always" && wasSeen(existing.source ?? ""))
                            existing.mode = "evidence";
                        reasons.push("promoted");
                        changed = true;
                    }
                }
                else if (existing.status === "active") {
                    existing.lastUsed = Math.max(existing.lastUsed, now);
                    existing.context = mergeContext(existing.context, ctxWords);
                    if (existing.lastRecordingId !== recordingId) {
                        existing.confirmations++;
                        existing.lastRecordingId = recordingId;
                    }
                    reasons.push("known");
                    changed = true;
                }
                else {
                    if (existing.pendingRecordingId === null) {
                        existing.pendingRecordingId = recordingId;
                        existing.lastUsed = Math.max(existing.lastUsed, now);
                        reasons.push("suppressed");
                        changed = true;
                    }
                    else if (existing.pendingRecordingId === recordingId) {
                        existing.lastUsed = Math.max(existing.lastUsed, now);
                        reasons.push("suppressed");
                        changed = true;
                    }
                    else {
                        existing.status = "active";
                        existing.confirmations = 2;
                        existing.undone = 0;
                        existing.lastUsed = Math.max(existing.lastUsed, now);
                        existing.context = mergeContext(existing.context, ctxWords);
                        existing.pendingRecordingId = null;
                        existing.lastRecordingId = recordingId;
                        existing.mode = computeMode(existing.source, existing.target);
                        reasons.push("promoted");
                        changed = true;
                    }
                }
            }
            if (changed)
                persist();
            return reasons;
        },
        add(target, source = null, { now }) {
            if (!isSafeInt(now))
                throw new Error("Expected now to be an integer timestamp (Unix ms)");
            if (typeof target !== "string")
                throw new Error("Expected target to be a string");
            if (hasHidden(target))
                throw new Error("Term target contains hidden or surrogate characters");
            const cleanTgt = stripAsciiSpace(target);
            let cleanSrc = null;
            if (source === null) {
                validatePhraseOnly(cleanTgt);
            }
            else {
                if (typeof source !== "string")
                    throw new Error("Expected source to be a string or null");
                if (hasHidden(source))
                    throw new Error("Term source contains hidden or surrogate characters");
                cleanSrc = stripAsciiSpace(source);
                if (!cleanSrc || !cleanTgt || cleanSrc === cleanTgt ||
                    codePointLen(cleanSrc) > MAX_TERM_CHARS || codePointLen(cleanTgt) > MAX_TERM_CHARS)
                    throw new Error("Invalid term source or target");
                const su = extractUnits(cleanSrc), tu = extractUnits(cleanTgt);
                if (!su.length || !tu.length || su.length > MAX_TERM_UNITS || tu.length > MAX_TERM_UNITS) {
                    throw new Error("Term exceeds unit limits");
                }
                if (!checkGlossaryUsable(cleanSrc, cleanTgt))
                    throw new Error("Term violates protected review rules");
            }
            const k = termKey(cleanSrc, cleanTgt);
            let rec = terms.get(k);
            if (!rec) {
                if (!makeRoom())
                    throw new Error("Profile term limit reached");
                rec = {
                    source: cleanSrc,
                    target: cleanTgt,
                    status: "active",
                    mode: computeMode(cleanSrc, cleanTgt),
                    confirmations: 2,
                    undone: 0,
                    lastUsed: now,
                    context: [],
                    manual: true,
                    pendingRecordingId: null,
                    lastRecordingId: null,
                };
                terms.set(k, rec);
            }
            else {
                rec.status = "active";
                rec.manual = true;
                rec.confirmations = Math.max(rec.confirmations, 2);
                rec.undone = 0;
                rec.lastUsed = Math.max(rec.lastUsed, now);
                rec.pendingRecordingId = null;
                rec.mode = computeMode(rec.source, rec.target);
            }
            persist();
            return toPublic(rec);
        },
        remove(target, source = null) {
            if (typeof target !== "string")
                return false;
            if (source !== null && typeof source !== "string")
                return false;
            const k = termKey(source === null ? null : source.trim(), target.trim());
            if (!terms.delete(k))
                return false;
            persist();
            return true;
        },
        undo(source, target) {
            if (typeof source !== "string" || typeof target !== "string")
                return null;
            const rec = terms.get(termKey(source.trim(), target.trim()));
            if (!rec)
                return null;
            rec.confirmations = Math.max(0, rec.confirmations - 1);
            rec.undone++;
            if (rec.undone >= 2 || rec.confirmations === 0) {
                rec.status = "suppressed";
                rec.pendingRecordingId = null;
            }
            persist();
            return toPublic(rec);
        },
        seen(text) {
            if (typeof text !== "string" || !text)
                return;
            const tokens = extractUnits(text).map((u) => u[2].toLowerCase());
            const n = tokens.length;
            for (let span = 1; span <= Math.min(4, n); span++) {
                for (let i = 0; i <= n - span; i++) {
                    const slice = tokens.slice(i, i + span);
                    recordSeen(slice.join(" "));
                    if (span > 1 && slice.every((t) => HAS_HAN.test(t)))
                        recordSeen(slice.join(""));
                }
            }
            let changed = false;
            for (const rec of terms.values()) {
                if (rec.source !== null && textContainsSource(text, rec.source)) {
                    recordSeen(rec.source);
                    if (rec.mode === "always") {
                        rec.mode = "evidence";
                        changed = true;
                    }
                }
            }
            if (changed)
                persist();
        },
        list() {
            return [...terms.values()].sort(compareRecords).map(toPublic);
        },
        phrases({ context = "", now }) {
            if (typeof context !== "string")
                throw new Error("Expected context to be a string");
            if (!isSafeInt(now))
                throw new Error("Expected now to be an integer timestamp (Unix ms)");
            const ctxWords = context ? extractContextWords(context) : new Set();
            const byTarget = new Map();
            for (const rec of terms.values()) {
                if (rec.status !== "active")
                    continue;
                const prev = byTarget.get(rec.target);
                if (!prev) {
                    byTarget.set(rec.target, {
                        ctx: new Set(rec.context),
                        manual: rec.manual,
                        lastUsed: rec.lastUsed,
                        confirmations: rec.confirmations,
                    });
                }
                else {
                    for (const w of rec.context)
                        prev.ctx.add(w);
                    prev.manual = prev.manual || rec.manual;
                    prev.lastUsed = Math.max(prev.lastUsed, rec.lastUsed);
                    prev.confirmations = Math.max(prev.confirmations, rec.confirmations);
                }
            }
            const overlap = (set) => {
                let count = 0;
                for (const w of set)
                    if (ctxWords.has(w))
                        count++;
                return count;
            };
            const ranked = [...byTarget.entries()].sort(([ta, a], [tb, b]) => {
                const ov = overlap(b.ctx) - overlap(a.ctx);
                if (ov !== 0)
                    return ov;
                const mn = (a.manual ? 0 : 1) - (b.manual ? 0 : 1);
                if (mn !== 0)
                    return mn;
                if (b.lastUsed !== a.lastUsed)
                    return b.lastUsed - a.lastUsed;
                if (b.confirmations !== a.confirmations)
                    return b.confirmations - a.confirmations;
                return compareCodePoints(ta, tb);
            });
            const selected = [];
            let usedChars = 0;
            for (const [target] of ranked) {
                if (selected.length >= MAX_PHRASES)
                    break;
                const len = codePointLen(target);
                if (usedChars + len <= MAX_PHRASE_CHARS) {
                    selected.push(target);
                    usedChars += len;
                }
            }
            return selected;
        },
        reviewTerms() {
            const best = new Map();
            for (const rec of terms.values()) {
                if (rec.status !== "active" || rec.mode !== "always" || rec.source === null)
                    continue;
                const skey = rec.source.toLowerCase();
                const prev = best.get(skey);
                if (!prev ||
                    (rec.manual ? 0 : 1) < (prev.manual ? 0 : 1) ||
                    ((rec.manual === prev.manual) && (rec.lastUsed > prev.lastUsed ||
                        (rec.lastUsed === prev.lastUsed && (rec.confirmations > prev.confirmations ||
                            (rec.confirmations === prev.confirmations && compareCodePoints(rec.target, prev.target) < 0)))))) {
                    best.set(skey, rec);
                }
            }
            return [...best.values()].sort(compareRecords).map((r) => ({
                source: r.source,
                target: r.target,
                kind: "homophone",
            }));
        },
        evidenceTerms() {
            return [...terms.values()].filter((r) => r.status === "active").sort(compareRecords).map(toPublic);
        },
        observeFormat(recordingId, key, value) {
            validateId(recordingId, "recordingId");
            const canon = FORMAT_KEYS[key];
            if (!canon)
                throw new Error("Unknown format preference key");
            const allowed = VALID_FORMATS[canon];
            if (!allowed.includes(value))
                throw new Error("Invalid format preference value");
            const slot = formats[canon];
            if (slot.active === value) {
                if (slot.pendingValue !== null || slot.pendingRecordingId !== null) {
                    slot.pendingValue = null;
                    slot.pendingRecordingId = null;
                    persist();
                }
                return;
            }
            if (slot.pendingValue === value) {
                if (slot.pendingRecordingId !== recordingId) {
                    slot.active = value;
                    slot.pendingValue = null;
                    slot.pendingRecordingId = null;
                    persist();
                }
                return;
            }
            slot.pendingValue = value;
            slot.pendingRecordingId = recordingId;
            persist();
        },
        displayHints() {
            return {
                numberStyle: formats.numberStyle.active,
                punctuationStyle: formats.punctuationStyle.active,
                pauseParagraphs: formats.pauseParagraphs.active,
            };
        },
        export: exportData,
        import(data, options = {}) {
            const replace = options.replace ?? false;
            if (typeof replace !== "boolean")
                throw new Error("Expected replace to be a boolean");
            return importInternal(data, replace, true)[0];
        },
        eraseAll() {
            terms.clear();
            seenSet.clear();
            formats = {
                numberStyle: { active: null, pendingValue: null, pendingRecordingId: null },
                punctuationStyle: { active: null, pendingValue: null, pendingRecordingId: null },
                pauseParagraphs: { active: null, pendingValue: null, pendingRecordingId: null },
            };
            if (store) {
                enqueue(() => store.erase(profileId));
            }
        },
        async flush() {
            await chain;
            if (pendingError !== null) {
                const err = pendingError;
                pendingError = null;
                throw err;
            }
        },
    };
}
export async function openTermProfile(profileId, store, options = {}) {
    if (!store)
        return createTermProfile(profileId, options);
    const initial = await store.load(profileId);
    let loaded = false;
    const preloadedStore = {
        load(id) {
            if (!loaded) {
                loaded = true;
                return initial;
            }
            return store.load(id);
        },
        save(id, data) { return store.save(id, data); },
        erase(id) { return store.erase(id); },
    };
    return createTermProfile(profileId, { ...options, store: preloadedStore });
}
