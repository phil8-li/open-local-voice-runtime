const one = (source) => new RegExp(source, "u");
const all = (source) => new RegExp(source, "gu");
const chars = (list) => list.replace(/(\w+) ?/g, "\\u{$1}");
const HAN = chars("3005-3007 3021-3029 3041-3096 309d-309f 30a1-30fa 30fc-30ff 3105-312f 3400-4dbf 4e00-9fff f900-faff 20000-3ffff");
const LETTERS = "0-9A-Za-z" + chars("aa b2 b3 b5 b9 ba bc-be c0-d6 d8-f6 f8-1fff 20d0-20ff 2100-218f 2460-24ff 2c00-2dff a640-d7ff fe20-fe2f ff10-ff19 ff21-ff3a ff41-ff5a ff66-ffdc 10000-1cfff 1d400-1efff");
const DIGIT = "\\p{Nd}" + chars("11de0-11de9 b2 b3 b9 bc-be 2070-2089 2150-218b 2460-249b 24ea-24ff 2776-2793 3220-3229 3248-325f 3280-3289 32b1-32cb 3358-3370 33e0-33fe");
const ZH_NUMBER = "零〇一二两兩三四五六七八九十百千万萬亿億半廿卅俩仨壹贰貳叁參肆伍陆陸柒捌玖拾佰仟\\u3021-\\u3029";
const EDGE = "0-9a-z_\\u00c0-\\u024f\\u0300-\\u036f";
const MONEY = "$€£¢¥₩₹₽\\uffe0\\uffe1\\uffe5%‰°№";
const UNIT_WORD = "(?:(?:kilo|centi|milli)?(?:(?:me|li)t(?:er|re)|gram)s?|feet|foot|inch(?:es)?|(?:mile|yard|ounce|ton|degree|second|minute|hour|day|night|week|month|quarter|year)s?)";
const UNITS = `(?:percent|[ap]m|mph|lbs?|oz|[ckmgt]?(?:[mgbsw]|wh|hz?)|${UNIT_WORD})`;
const CARDINAL = "(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:twen|thir|four?|fif|six|seven|eigh|nine)t(?:een|y|ie(?:s|th))|(?:hundred|thousand|million|billion|trillion)s?|dozens?)";
const NUMBER_WORD = `(?:${CARDINAL}(?:th)?|first|second|third|(?:fif|eigh|nin|twelf)th|minus|half|once|twice|double|triple|quarters?(?= of )|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun|(?:mon|tues|wednes|thurs|fri|satur|sun|yester|to)day|tomorrow|tonight|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|(?:nov|dec)(?:ember)?|morning|(?:after)?noon|evening|(?:mid)?night|midday|weekend|(?:dai|hour|week|month|year)ly|ago|later|(?:dollar|cent|euro|pound|rupee|ruble|peso|franc)s?|yen|yuan|(?:us|hk|tw|nt|sg|au|ca)d|eur|gbp|jpy|cny|rmb|krw|inr|chf)`;
const FAR_UNIT = `(?: [a-z]+){1,2} ${UNIT_WORD}`;
const SPACES = chars("9-d 20 a0 1680 2000-200a 2028 2029 202f 205f 3000");
const UNIT = all(`[${HAN}]|[${LETTERS}]+`);
const HAS_HAN = one(`[${HAN}]`);
const HAS_OTHER = one(`(?![${DIGIT}${HAN}])[${LETTERS}]`);
const MARK = one("^[" + chars("300-36f 483-489 591-5c7 64b-65f 93a-93c 93e-94f e31 e34-e3a e47-e4e 1160-11ff 1ab0-1aff 1dc0-1dff 200d 20d0-20ff 3099 309a fe00-fe0f fe20-fe2f 1f3fb-1f3ff e0020-e01ef") + "]");
const FLAGS = /[\u{1f1e6}-\u{1f1ff}]{2}/u;
const HIDDEN = one("[\\p{NChar}\\p{DI}" + chars("0-1f 7f-a0 1680 2000-200f 2028-202f 205f-206f 2800 3000 d800-dfff fff0-fffb") + "]");
const FREE = {
    term: null,
    homophone: null,
    casing: /(?!)/g,
    spacing: all(`[${SPACES}\\-/._·]+`),
    punctuation: all(`[${SPACES}\\-/._·'"\`,;:!?()\\[\\]{}~${chars("2010-201f 2022 2026 3001 3002 3008-3011 3014-301b 301c ff01 ff02 ff07-ff09 ff0c-ff0f ff1a ff1b ff1f ff3b ff3d ff5b ff5d-ff65")}]+`),
};
const RUN = all(`(?:[${DIGIT}${MONEY}a-z_+\\-\\u2212\\u2013#~±×=<>≤≥≈^@&*/\\\\√]|[.'’](?=[${DIGIT}a-z])|(?<=[${DIGIT}])[,:](?=[${DIGIT}]))+(?:(?: ?${UNITS}|${FAR_UNIT})(?![${EDGE}]))?`);
const AMOUNT = one(`[${DIGIT}${MONEY}]`);
const WORDS = all(`(?<![${EDGE}])(?:(?:last|next|this|past|previous|coming|every|each|per|an?) +(?:(?=[${DIGIT}])|(?:${NUMBER_WORD}|${UNIT_WORD})(?![${EDGE}]))|(?:${CARDINAL}|half|once|twice)${FAR_UNIT}(?![${EDGE}])|${NUMBER_WORD}(?:[ \\-]+(?:and +)?(?:${NUMBER_WORD}|${UNITS}))*(?![${EDGE}]))`);
const ZH_AMOUNT = all(`[第负負](?=[${DIGIT}${ZH_NUMBER}])|[${ZH_NUMBER}]+|(?<=[${DIGIT}${ZH_NUMBER}])(?:分之|[个個]?[公英海毫厘平立千小星礼禮]?[年月日号號时時点點分秒天周週元块塊角毛円岁歲度倍折米里克斤吨噸升方尺寸期拜]|[个個])[前后後内內初底末]?|[年月][初底末]|大?[今明昨后後前当當去][天日年晚早]|(?:[周週]|星期|[礼禮]拜)[日天末]|[上下本这這]+[个個半]?(?:[月季年]|(?:[周週]|星期|[礼禮]拜))|[早晚]上|[清凌早]晨|傍晚|[深半午]夜|白天|[上下中正]午|[港台臺日韩韓美欧歐民][币幣元]|英[镑鎊]|[卢盧][比布]|法郎`);
const NEAR = all(`(?:(?<=[${DIGIT}${ZH_NUMBER}])(?<!(?<![${DIGIT}${ZH_NUMBER}])一)[ ,，、.\\-]{0,2}(?![${ZH_NUMBER}年月日号號时時点點分秒天周週元块塊])|(?<![${EDGE}])${CARDINAL}(?:[ \\-]+(?:and +)?${CARDINAL})*[ ,.\\-]+)([${HAN}]{1,3}|[${LETTERS}]+)`);
const CODE = /(?<![A-Za-z])(?:[A-Z]{2,}(?:-[A-Z]{2,})+|[IVX]{2,})(?![A-Za-z])/g;
const NEGATION = all(`[不没沒未别別無无非莫勿否毋甭]|(?<![${EDGE}])(?:(?:no(?:t|r|ne|pe|body|thing|where)?|never|neither|cannot|without)(?![${EDGE}])|((?:[a-z]*n['’‘\`´]|(?:do(?:es)?|did|is|are|was|were|ca|wo|(?:c|w|sh)ould|ha[ds]|have|must|need|ai|sha|might)n ?)t(?![${EDGE}])))`);
const LOOKALIKE = /[a-z][\u0370-\u03bb\u03bd-\u058f]|[\u0370-\u03bb\u03bd-\u058f][a-z]|[\u{1d400}-\u{1d7cb}]/gu;
const APOSTROPHE = /(?<=[a-z])['’](?=[a-z])/g;
const STOP = all(`(?<![${EDGE}])\\.|\\.(?![${EDGE}])|[!?;。｡…\\u203c\\u2047-\\u2049\\n\\r\\u0085\\u2028\\u2029]`);
const lower = (text) => text.replace(/[A-Z]+/g, (run) => run.toLowerCase());
const fold = (text) => lower(text.replace(/[！-～]/g, (char) => String.fromCharCode(char.charCodeAt(0) - 0xfee0)));
const units = (text) => text.match(UNIT) ?? [];
const codePoints = (text) => [...text].length;
const repeats = (text) => units(text).map((unit) => unit.toLowerCase() + " ").join("")
    .replace(/(?<![^ ])(?:[a-z] )+/g, (run, at) => /^(?:(?:a )+|(?:i )+)$/.test(run) ? run : run.replace(/\w/g, (_, i) => `\0${at + i}`))
    .match(/(?<![^ ])((?:[^ ]+ ){1,8}?)(?=\1)/g)?.length ?? 0;
const guarded = (text, moved, near) => {
    const folded = fold(text), places = moved ? [...text.matchAll(UNIT)].map(({ index }) => index) : [];
    const upTo = (at) => places.filter((place) => place < at).length;
    const tokens = (pattern, source = folded, only = /^/) => [...source.matchAll(pattern)].filter(([all]) => only.test(all)).map(({ 0: all, 1: word, index }) => {
        const end = index + all.length, start = end - (word ?? all).length;
        return [upTo(start), places.length - upTo(end), word?.replace(/['’‘`´ ]/g, "") ?? text.slice(start, end)];
    });
    return [tokens(NEGATION), tokens(RUN, folded, AMOUNT), tokens(WORDS), tokens(ZH_AMOUNT), tokens(CODE, text), near ? tokens(NEAR) : []];
};
function loss(before, after, moved, near) {
    const lists = guarded(after, moved, near);
    const [negations, ...numbers] = guarded(before, moved, near).map((tokens, i) => {
        const others = lists[i];
        return tokens.length !== others.length || tokens.some(([left, right, word], k) => word !== others[k][2] || (left !== others[k][0] && right !== others[k][1]));
    });
    return numbers.includes(true) ? "number" : negations ? "negation" : null;
}
const script = (text) => +HAS_HAN.test(text) + 2 * +HAS_OTHER.test(fold(text));
const pairKey = (source, target) => JSON.stringify([lower(source), lower(target)]);
const isLong = (growth) => growth < -3 || growth > 2;
const isTooMuch = (text, changed) => codePoints(text) >= 20 && changed * 5 > units(text).length * 2;
const size = ({ before, after }) => Math.max(units(before).length, units(after).length, 1);
const isListed = ({ before, after }, pairs) => pairs.has(pairKey(before, after));
const growth = (edit, pairs) => !FREE[edit.kind] && !isListed(edit, pairs) ? units(edit.after).length - units(edit.before).length : 0;
function refuse(text, edit, pairs) {
    const { start, end, before, after, kind } = edit;
    const listed = isListed(edit, pairs), free = FREE[kind];
    if (HIDDEN.test(after))
        return "control-character";
    if (script(before) * script(after) === 2 && !listed)
        return "translation";
    const contexts = [before, after].map((value) => text.slice(Math.max(0, start - 200), start) + value + text.slice(end, end + 200));
    const reason = loss(contexts[0], contexts[1], true, !listed);
    if (reason)
        return reason;
    const [had, has] = contexts.map((value) => [LOOKALIKE, APOSTROPHE, STOP].map((pattern) => fold(value).match(pattern) ?? []));
    const grown = (i) => has[i].length - had[i].length;
    if (grown(0) > 0)
        return "control-character";
    if (repeats(after) < repeats(before))
        return "repetition";
    const plain = (value) => free ? value.replace(free, "").toLowerCase() : units(value).length > 0;
    if (plain(before) !== plain(after) || !plain(before) && !free || (kind === "punctuation" && grown(1) < 0))
        return "kind";
    if (kind !== "punctuation" && String(had[2]) !== String(has[2]))
        return "sentence";
    return isLong(growth(edit, pairs)) ? isTooMuch(text, size(edit)) ? "too-much" : "sentence" : null;
}
function splits(text, at) {
    const last = text.slice(0, at).slice(-2), next = text.slice(at, at + 2);
    return MARK.test(next) || (next !== "" && (text.codePointAt(at - 1) > 0xffff || last.endsWith("\u200d") || (last + next[0]).endsWith("\r\n") ||
        FLAGS.test(last + next)));
}
const field = (raw, key) => Object.getOwnPropertyDescriptor(raw, key)?.value;
function place(text, raw) {
    if (!raw || typeof raw !== "object")
        return "malformed";
    const [start, end, before, after, kind] = ["start", "end", "before", "after", "kind"].map((key) => field(raw, key));
    if (![start, end].every(Number.isSafeInteger) || start > end || !isKind(kind) ||
        [before, after].some((value) => typeof value !== "string" || value.length > 512 || codePoints(value) > 256))
        return "malformed";
    if (start < 0 || end > text.length)
        return "out-of-bounds";
    if (splits(text, start) || splits(text, end) || MARK.test(after))
        return "split-character";
    if (text.slice(start, end) !== before)
        return "before-mismatch";
    return before === after ? "no-change" : { start, end, before, after, kind };
}
const isKind = (kind) => typeof kind === "string" && Object.hasOwn(FREE, kind);
function judge(text, proposals, pairs) {
    let items;
    try {
        if (!Array.isArray(proposals) || proposals.length > 256)
            throw 0;
        items = Array.from({ length: proposals.length }, (_, i) => place(text, field(proposals, String(i))));
    }
    catch {
        return { text, edits: [], rejected: [["malformed", -1]] };
    }
    let reasons = items.map((a, i) => typeof a === "string" ? a : items.some((b, k) => k !== i && typeof b !== "string" &&
        ((a.start < b.end && b.start < a.end) || (a.start === a.end && b.start === a.start && b.end === a.end))) ? "overlap" : refuse(text, a, pairs));
    let edits = items.filter((item, i) => !reasons[i]).sort((a, b) => a.start - b.start || a.end - b.end);
    const sum = (count) => edits.reduce((total, edit) => total + count(edit, pairs), 0);
    let shown = "", at = 0;
    for (const { start, end, after } of edits) {
        shown += text.slice(at, start) + after;
        at = end;
    }
    shown += text.slice(at);
    const reason = !edits.length ? null : loss(text, shown, false, false) ?? (repeats(shown) < repeats(text) ? "repetition"
        : isTooMuch(text, sum(size)) ? "too-much" : codePoints(text) < 20 && isLong(sum(growth)) ? "sentence" : null);
    if (reason) {
        reasons = reasons.map((known) => known ?? reason);
        edits = [];
        shown = text;
    }
    return { text: shown, edits, rejected: reasons.flatMap((known, i) => known ? [[known, i]] : []) };
}
function readTerms(terms) {
    return Array.from(terms, (raw, index) => {
        const { source, target, kind = "term", notAfter = [], notBefore = [] } = (raw ?? {});
        if (typeof source !== "string" || typeof target !== "string" || !isKind(kind) ||
            ![notAfter, notBefore].every(Array.isArray) || ![...notAfter, ...notBefore].every((item) => item && typeof item === "string")) {
            throw new TypeError(`Term ${index} needs a source, a target and a known kind`);
        }
        return { source, target, kind, notAfter: notAfter.map(lower), notBefore: notBefore.map(lower) };
    });
}
const pairsOf = (terms) => new Set(terms.map(({ source, target }) => pairKey(source, target)));
export function validateReview(text, proposals, options = {}) {
    if (typeof text !== "string")
        throw new TypeError("Expected a text");
    return judge(text, proposals, pairsOf(readTerms(options.terms ?? [])));
}
const glossaries = new WeakMap();
export function glossaryReviewer(terms) {
    const known = readTerms(terms);
    const rules = new Map();
    known.forEach((term, index) => {
        const { source, target, kind } = term;
        const folded = lower(source);
        const edit = place(source, { start: 0, end: source.length, before: source, after: target, kind });
        const [negations, runs] = guarded(`${source}\n${target}`, false, false);
        const reason = !folded ? "empty" : rules.has(folded) ? "duplicate" : typeof edit === "string" ? edit
            : runs.length ? "number" : negations.length ? "negation" : refuse(source, edit, pairsOf([term]));
        if (reason)
            throw new TypeError(`Term ${index} can never be used: ${reason}`);
        rules.set(folded, term);
    });
    const sorted = [...rules].sort(([a], [b]) => codePoints(b) - codePoints(a));
    const reviewer = ({ text }) => {
        const folded = lower(text), taken = new Uint8Array(text.length), edits = [];
        const isInWord = (at) => /^\w\w$/.test(text.slice(at - 1, at + 1));
        for (const [source, { target, kind, notAfter, notBefore }] of sorted) {
            for (let at = folded.indexOf(source), end = 0; at >= 0; at = folded.indexOf(source, end)) {
                end = at + source.length;
                if (taken.subarray(at, end).includes(1) || isInWord(at) || isInWord(end) ||
                    notAfter.some((guard) => folded.endsWith(guard, at)) || notBefore.some((guard) => folded.startsWith(guard, end))) {
                    end = at + 1;
                    continue;
                }
                taken.fill(1, at, end);
                const before = text.slice(at, end);
                const after = kind !== "casing" && /^[A-Z]/.test(before) && !/[A-Z]/.test(target) ? target.replace(/^[a-z]/, (char) => char.toUpperCase()) : target;
                if (before !== after)
                    edits.push({ start: at, end, before, after, kind });
            }
        }
        return edits.sort((a, b) => a.start - b.start);
    };
    glossaries.set(reviewer, known);
    return reviewer;
}
function convert(edits, move) {
    return edits.map((edit) => ({ ...edit, start: move(edit?.start), end: move(edit?.end) }));
}
export function toCodePointEdits(text, edits) {
    return convert(edits, (at) => at > 0 ? codePoints(text.slice(0, at)) + Math.max(0, at - text.length) : at);
}
export function toUtf16Edits(text, edits) {
    const chars = [...text];
    return convert(edits, (at) => Number.isInteger(at) && at > 0 ? chars.slice(0, at).join("").length + Math.max(0, at - chars.length) : at);
}
export function createReviewController(reviewer, options = {}) {
    const { timeoutMs = 3000, maxPending = 16, onChange } = options;
    for (const [name, value] of Object.entries({ timeoutMs, maxPending })) {
        if (!Number.isInteger(value) || value < 1 || value >= 2 ** 31)
            throw new RangeError(`${name} must be a positive integer`);
    }
    const known = options.terms ? readTerms(options.terms) : glossaries.get(reviewer) ?? [];
    const pairs = pairsOf(known);
    const terms = Object.freeze([...new Set(known.map(({ target }) => target))]);
    const utterances = new Map();
    const open = new Set();
    const outbox = [];
    const waiters = new Set();
    const counts = { committed: 0, reviewed: 0, unchanged: 0, skipped: 0, timeouts: 0, failed: 0, malformed: 0, rejected: 0, busy: 0,
        late: 0, appliedEdits: 0, rejectedEdits: 0, callbackErrors: 0, pending: 0 };
    let speaking = false, closed = false;
    const view = ({ id, state, request: { text }, outcome, error, undone }) => ({
        utteranceId: id, state, rawText: text, displayText: undone ? text : outcome.text, edits: outcome.edits.map((edit) => ({ ...edit })),
        error: error && `review-${error}`, canUndo: outcome.edits.length > 0 && !undone, canRedo: undone
    });
    const snapshot = (id) => view(utterances.get(id) ??
        { id, state: "listening", request: { text: "" }, outcome: { text: "", edits: [] }, error: null, undone: false });
    function tell(utterance) {
        if (!onChange)
            return;
        outbox.push(view(utterance));
        if (speaking)
            return;
        speaking = true;
        for (let next; (next = outbox.shift());) {
            try {
                onChange(next);
            }
            catch {
                counts.callbackErrors++;
            }
        }
        speaking = false;
    }
    function settle(utterance, error, outcome) {
        const state = error || !outcome ? "skipped" : outcome.edits.length ? "reviewed" : "unchanged";
        clearTimeout(utterance.timer);
        open.delete(utterance);
        utterance.state = state;
        utterance.error = error;
        counts[state]++;
        if (error)
            counts[error === "timeout" ? "timeouts" : error]++;
        if (outcome) {
            utterance.outcome = outcome;
            counts.appliedEdits += outcome.edits.length;
            counts.rejectedEdits += outcome.rejected.length;
        }
        else
            utterance.abort.abort();
        tell(utterance);
        if (!open.size)
            waiters.forEach((done) => done());
    }
    async function review(utterance) {
        await null;
        const { request } = utterance, isNow = (state) => open.has(utterance) && utterance.state === state;
        if (!isNow("committed"))
            return;
        utterance.state = "reviewing";
        tell(utterance);
        if (!isNow("reviewing"))
            return;
        let outcome;
        try {
            const answer = await reviewer(request, utterance.abort.signal);
            outcome = judge(request.text, answer, pairs);
        }
        catch { }
        if (!isNow("reviewing"))
            counts.late++;
        else if (performance.now() > utterance.deadline) {
            counts.late++;
            settle(utterance, "timeout");
        }
        else if (!outcome)
            settle(utterance, "failed");
        else
            settle(utterance, outcome.edits.length || !outcome.rejected.length ? null : outcome.rejected[0][1] < 0 ? "malformed" : "rejected", outcome);
    }
    function begin(id, request) {
        const { text } = request;
        if (typeof id !== "string" || !id || typeof text !== "string")
            throw new TypeError("Expected an utterance ID and a text");
        if (closed)
            throw new Error("This controller is closed");
        const old = utterances.get(id);
        if (old) {
            clearTimeout(old.timer);
            open.delete(old);
            old.abort.abort();
        }
        const utterance = { id, request: Object.freeze(request), state: "committed", outcome: { text, edits: [], rejected: [] },
            error: null, undone: false, deadline: performance.now() + timeoutMs, timer: undefined, abort: new AbortController() };
        utterances.set(id, utterance);
        if (utterances.size > 4096)
            utterances.delete([...utterances.values()].find((known) => known !== utterance && !open.has(known))?.id ?? "");
        counts.committed++;
        if (open.size >= maxPending) {
            settle(utterance, "busy");
            return view(utterance);
        }
        open.add(utterance);
        utterance.timer = setTimeout(() => settle(utterance, "timeout"), timeoutMs);
        const first = view(utterance);
        void review(utterance);
        tell(utterance);
        return first;
    }
    function show(id, undone) {
        const utterance = utterances.get(id);
        if (utterance?.outcome.edits.length && utterance.undone !== undone) {
            utterance.undone = undone;
            tell(utterance);
        }
        return snapshot(id);
    }
    function cancel(id) {
        for (const utterance of [...open])
            if (id === undefined || utterance.id === id)
                settle(utterance, null);
    }
    return {
        commit(id, text, { before, after } = {}) {
            if (![before, after].every((value) => value == null || typeof value === "string"))
                throw new TypeError("Expected the context to be text");
            const old = utterances.get(id);
            if (!old)
                return begin(id, { text, before, after, terms });
            if (old.request.text !== text)
                throw new TypeError("This utterance has another text. Use supersede()");
            return view(old);
        },
        supersede(id, text) {
            return begin(id, { terms, ...utterances.get(id)?.request, text });
        },
        cancel,
        undo: (id) => show(id, true),
        redo: (id) => show(id, false),
        snapshot,
        wait: (timeoutMs) => new Promise((resolve) => {
            if (!open.size)
                return resolve(true);
            let timer;
            const done = () => {
                clearTimeout(timer);
                waiters.delete(done);
                resolve(!open.size);
            };
            waiters.add(done);
            if (timeoutMs !== undefined)
                timer = setTimeout(done, timeoutMs);
        }),
        stats: () => ({ ...counts, pending: open.size }),
        close() {
            cancel();
            closed = true;
        },
    };
}
