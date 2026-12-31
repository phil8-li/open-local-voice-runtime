const one = (source) => new RegExp(source, "u");
const all = (source) => new RegExp(source, "gu");
const chars = (list) => list.replace(/ ?(\w+)/g, "\\u{$1}");
const HAN = chars("3005-3007 3021-3029 3041-3096 309d-309f 30a1-30fa 30fc-30ff 3105-312f 3400-9fff f900-faff 20000-3ffff");
const LETTERS = "0-9A-Za-z" + chars("aa b2 b3 b5 b9 ba bc-be c0-d6 d8-f6 f8-1fff 20d0-218f 2460-24ff 2c00-2dff a640-d7ff fe20-fe2f ff10-ff19 ff21-ff3a ff41-ff5a ff66-ffdc 10000-1cfff 1d400-1efff");
const DIGIT = "\\p{Nd}" + chars("11de0-11de9 b2 b3 b9 bc-be 2070-2089 2150-218b 2460-24ff 2776-2793 3220-32cb 3358-33fe");
const ZH_NUMBER = "零〇一二两兩三四五六七八九十百千万萬亿億半廿卅俩仨壹贰貳叁參肆伍陆陸柒捌玖拾佰仟\\u3021-\\u3029";
const EDGE = "0-9a-z_\\u00c0-\\u024f\\u0300-\\u036f";
const MONEY = "$€£¢¥₩₹₽\\uffe0\\uffe1\\uffe5%‰°№";
const UNIT_WORD = "((kilo|centi|milli)?((me|li)t(er|re)|gram)s?|feet|foot|inch(es)?|(mile|yard|ounce|ton|gallon|pint|degree|second|minute|hour|day|night|week|month|quarter|year|decade)s?|centur(y|ies))";
const UNITS = `([${MONEY}]|percent|[ap]m|mph|lbs?|oz|[ckmgt]?([mgbsw]|wh|hz?)|${UNIT_WORD})`;
const COUNT = "(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(twen|thir|four?|fif|six|seven|eigh|nine)t(een|y|ie(s|th))|(hundred|thousand|million|billion|trillion)s?|dozens?)";
const NUMBER = `(${COUNT}(ths?)?|first|second|thirds?|(fif|eigh|nin|twelf)ths?|minus|negative|half|once|twice|double|triple|quarters?(?= (of|to|past) )|(?<!th[ia][st] )(point|dot)(?= ([${DIGIT}]|oh|${COUNT}))|(mon|tues?|wed(nes)?|thu(rs?)?|fri|sat(ur)?|sun)(day)?|(yester|to)day|tomorrow|tonight|(jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)(r?uary|ch|il|ust|(em|o)ber)?|morning|(after)?noon|evening|(mid)?night|midday|weekend|(dai|hour|week|month|year)ly|ago|later|before|after|(dollar|cent|euro|pound|rupee|ruble|peso|franc)s?|yen|yuan|(us|hk|tw|nt|sg|au|ca)d|eur|gbp|jpy|cny|rmb|krw|inr|chf)`;
const FAR_UNIT = `( [a-z]+){1,2} ${UNIT_WORD}`;
const UNIT = all(`[${HAN}]|[${LETTERS}]+`);
const HAS_HAN = one(`[${HAN}]`);
const HAS_OTHER = one(`(?![${DIGIT}${HAN}])[${LETTERS}]`);
const INSIDE = new RegExp("(?<=\\u200d)[^]|(?<=\\r)\\n|(?<=[\\u{1f1e6}-\\u{1f1ff}])[\\u{1f1e6}-\\u{1f1ff}]|[" + chars("300-36f 483-489 591-5c7 64b-65f 93a-94f e31-e3a e47-e4e 1160-11ff 1ab0-1aff 1dc0-1dff 200d 20d0-20ff 3099 309a fe00-fe0f fe20-fe2f 1f3fb-1f3ff e0020-e01ef") + "]", "uy");
const HIDDEN = one("(?! )[\\s\\p{Cc}\\p{Cs}\\p{NChar}\\p{DI}\\u2800\\ufff9-\\ufffb]");
const FREE = {
    term: null,
    homophone: null,
    casing: /(?!)/g,
    spacing: all(`[\\s\\-/._·]+`),
    punctuation: all(`[\\s\\-/._·'"\`,;:!?()\\[\\]{}~‐-‟•…、。〈-】〔-〜！＂＇-），-／：；？［］｛｝-･]+`),
};
const RUN = all(`([${MONEY}+\\-−–#~±×=<>≤≥≈] +(?=[${DIGIT}]))?([${DIGIT}a-z_${MONEY}+\\-−–#~±×=<>≤≥≈^@&*/\\\\√]|[.'’](?=[${DIGIT}a-z])|(?<=[${DIGIT}])[,:](?=[${DIGIT}]))+(( ?${UNITS}|${FAR_UNIT})(?![${EDGE}]))?`);
const AMOUNT = one(`[${DIGIT}${MONEY}]`);
const WORDS = all(`(?<![${EDGE}])((last|next|this|past|previous|coming|every|each|per|an?|early|late|start|end)[ \\-]+((of|at|in|the|last|next|this) +){0,3}((?=[${DIGIT}])|((few|several|couple( of)?|business|working|other) +)?(${NUMBER}|${UNIT_WORD})(?![${EDGE}]))|(${COUNT}|half|once|twice)${FAR_UNIT}(?![${EDGE}])|${NUMBER}([ \\-]+(and +)?(${NUMBER}|${UNITS}))*(?![${EDGE}]))`);
const ZH_WEEK = "([周週]|星期|[礼禮]拜)";
const ZH_SIDE = "[前后後](?![天日年晚端])";
const ZH_AFTER = `[${DIGIT}${ZH_NUMBER}几幾]`;
const ZH_AMOUNT = all(`[几幾]?[${ZH_NUMBER}]+[几幾]?|((?<=${ZH_AFTER} ?)(分之|盎司|品脱|${ZH_SIDE}|[个個公英海毫厘平立方千小星礼禮工作加多来]{0,4}[年月日号號时時点點分秒刻天周週元块塊角毛円岁歲度倍折米里克斤吨噸升方尺寸期拜钟鐘亩畝仑侖磅夜][钟鐘头頭]?)|大?[今明昨后後前当當去次每早晚上下中正清凌深午傍白][天日年晚早晨夜午旬]|[早晚]上|${ZH_WEEK}[日天末]|[上下本这這那每]{1,3}[个個半]?([月季年]度?|${ZH_WEEK}[日天]?)|[年月季]度?)(${ZH_SIDE}|[内內初底末]|(?<!天)中(?![午旬]))?|(?<=${ZH_AFTER} ?)([多来]?[个個]| ?([ckm][gm]|${UNIT_WORD})(?![${EDGE}]))|[第负負前后後上下](?= ?${ZH_AFTER})|[过過]去|[之以][前后後内內外上下]|[^ ]?[币幣镑鎊]|[港台臺日韩韓美欧歐加澳]元|[卢盧][比布]|法郎`);
const NEAR = all(`((?<=[${DIGIT}${ZH_NUMBER}])(?<!(?<![${DIGIT}${ZH_NUMBER}])一)[ ,，、.\\-]{0,2}(?![${ZH_NUMBER}年月日号號时時点點分秒天周週元块塊])|(?<![${EDGE}])${COUNT}([ \\-]+(and +)?${COUNT})*[ ,.\\-]+)(?<w>[${HAN}]{1,3}|[${LETTERS}]+)`);
const NEGATION = all(`[不没沒未别別無无非莫勿否毋甭]|(?<![${EDGE}])((no(t|r|ne|pe|body|thing|where)?|never|neither|cannot|without)(?![${EDGE}])|(?<w>([a-z]*n['’‘\`´ʼ′]|(do(es)?|did|is|are|was|were|ca|wo|(c|w|sh)ould|ha[ds]|have|must|need|ai|sha|might|dare|ought)n ?)t(?![${EDGE}])))`);
const LOOKALIKE = /[a-z][\u0370-\u03bb\u03bd-\u058f]|[\u0370-\u03bb\u03bd-\u058f][a-z]|[\u{1d400}-\u{1d7cb}]/gu;
const STOP = all(`(?<![${EDGE}])\\.|\\.(?![${EDGE}])|[!?;。｡…\\u203c\\u2047-\\u2049\\n\\r\\u0085\\u2028\\u2029]`);
const lower = (text) => text.replace(/[A-Z]+/g, (run) => run.toLowerCase());
const fold = (text) => lower(text.replace(/[！-～]/g, (char) => char.normalize("NFKC")));
const units = (text) => text.match(UNIT) ?? [];
const codePoints = (text) => [...text].length;
const repeats = (text) => (units(text).join(" ") + " ").toLowerCase()
    .replace(/(?<![^ ])(?:[a-z] )+/g, (run, at) => /^(a |i )\1*$/.test(run) ? run : run.replace(/\w/g, (_, i) => `\0${at + i}`))
    .match(/(?<![^ ])(([^ ]+ ){1,8}?)(?=\1)/g)?.length ?? 0;
const loss = (before, after, moved, near) => {
    const [old, now] = [before, after].map((text) => {
        const folded = fold(text), joined = [], count = (part) => moved ? units(part).length : 0;
        const spans = (pattern, source = folded) => [...source.matchAll(pattern)].map(({ 0: all, groups, index }) => [index + all.length - (groups?.w ?? all).length, index + all.length, pattern, groups?.w?.replace(/['’‘`´ʼ′ ]/g, "")]);
        for (const span of [...spans(RUN), ...spans(WORDS), ...spans(ZH_AMOUNT)].sort(([a], [b]) => a - b)) {
            const [start, end, kind] = span, last = joined.at(-1), gap = folded.slice(last?.[1], start);
            if (kind === RUN && !AMOUNT.test(folded.slice(start, end)))
                continue;
            if (!last || !/^(( +(and|to|past|of|an?|the))+ +)?$/.test(gap) && (kind === last[2] || /[^ ]/.test(gap)))
                joined.push(span);
            else if (end > last[1])
                [, last[1], last[2]] = span;
        }
        return [joined, spans(/(?<![A-Za-z])([A-Z]{2,}(-[A-Z]{2,})+|(MM)?[IVX]{2,})(?![A-Za-z])/g, text), near ? spans(NEAR) : [], spans(NEGATION)]
            .map((list) => list.map(([start, end, , word]) => [count(text.slice(0, start)), count(text.slice(end)), word ?? text.slice(start, end)]));
    });
    const broken = old.findIndex((tokens, i) => tokens.length !== now[i].length || tokens.some(([left, right, word], k) => word !== now[i][k][2] || left !== now[i][k][0] && right !== now[i][k][1]));
    return broken < 0 ? null : broken < 3 ? "number" : "negation";
};
const script = (text) => +HAS_HAN.test(text) + 2 * +HAS_OTHER.test(fold(text));
const pairKey = (source, target) => lower(`${source}\0${target}`);
const isListed = ({ before, after }, pairs) => pairs.has(pairKey(before, after));
const excess = (text, edits, pairs) => {
    let changed = 0, added = 0, removed = 0;
    for (const edit of edits) {
        const [before, after] = [edit.before, edit.after].map((part) => units(part).length);
        changed += Math.max(before, after, 1);
        if (FREE[edit.kind] || isListed(edit, pairs))
            continue;
        added += Math.max(0, after - before);
        removed += Math.max(0, before - after);
    }
    return codePoints(text) >= 20 && changed * 5 > units(text).length * 2 ? "too-much" : added > 2 || removed > 3 ? "sentence" : null;
};
const marks = (text, pattern) => fold(text).match(pattern) ?? [];
const hasMore = (pattern, text, other) => marks(text, pattern).length > marks(other, pattern).length;
function refuse(text, edit, pairs) {
    const { start, end, before, after, kind } = edit;
    const listed = isListed(edit, pairs), free = FREE[kind];
    const [old, now] = [before, after].map((value) => text.slice(0, start).slice(-200) + value + text.slice(end).slice(0, 200));
    const plain = (value) => free ? value.replace(free, "").toLowerCase() : units(value).length > 0;
    return HIDDEN.test(after) ? "control-character"
        : script(before) * script(after) === 2 && !listed ? "translation"
            : loss(old, now, true, !listed) ?? (hasMore(LOOKALIKE, now, old) ? "control-character"
                : repeats(after) < repeats(before) ? "repetition"
                    : plain(before) !== plain(after) || !plain(before) && !free || kind === "punctuation" && hasMore(/(?<=[a-z])['’ʼ′](?=[a-z])/g, old, now) ? "kind"
                        : kind !== "punctuation" && String(marks(old, STOP)) !== String(marks(now, STOP)) ? "sentence"
                            : excess("", [edit], pairs) && excess(text, [edit], pairs));
}
function splits(text, at) {
    INSIDE.lastIndex = at;
    return text.codePointAt(at - 1) > 0xffff || INSIDE.test(text);
}
const field = (raw, key) => Object.getOwnPropertyDescriptor(raw ?? 0, key)?.value;
function place(text, raw) {
    const [start, end, before, after, kind] = ["start", "end", "before", "after", "kind"].map((key) => field(raw, key));
    return ![start, end].every(Number.isInteger) || start > end || !isKind(kind) ||
        [before, after].some((value) => typeof value !== "string" || value.length > 512 || codePoints(value) > 256) ? "malformed"
        : start < 0 || end > text.length ? "out-of-bounds"
            : splits(text, start) || splits(text, end) || splits(after, 0) ? "split-character"
                : text.slice(start, end) !== before ? "before-mismatch"
                    : before === after ? "no-change" : { start, end, before, after, kind };
}
const isKind = (kind) => typeof kind === "string" && Object.hasOwn(FREE, kind);
function judge(text, proposals, pairs) {
    let items;
    try {
        items = Array.isArray(proposals) && proposals.length <= 256 ? Array.from(Array(proposals.length), (_, i) => place(text, field(proposals, i))) : null;
    }
    catch { }
    if (!items)
        return { text, edits: [], rejected: [["malformed", -1]] };
    const reasons = items.map((a, i) => typeof a === "string" ? a : items.some((b, k) => k !== i && typeof b !== "string" &&
        (a.start === b.start && a.end === b.end || a.start < b.end && b.start < a.end)) ? "overlap" : refuse(text, a, pairs));
    const edits = items.filter((item, i) => !reasons[i]).sort((a, b) => a.start - b.start || a.end - b.end);
    const shown = edits.reduceRight((shown, { start, end, after }) => shown.slice(0, start) + after + shown.slice(end), text);
    const reason = loss(text, shown, false, false) ?? (repeats(shown) < repeats(text) ? "repetition"
        : hasMore(LOOKALIKE, shown, text) ? "control-character" : excess(text, edits, pairs));
    return { text: reason ? text : shown, edits: reason ? [] : edits,
        rejected: reasons.map((known, i) => [known ?? reason, i]).filter(([known]) => known) };
}
function readTerms(terms) {
    return Array.from(terms, (raw, index) => {
        const { source, target, kind = "term", notAfter = [], notBefore = [] } = (raw ?? {});
        if (!isKind(kind) || ![notAfter, notBefore].every(Array.isArray) ||
            [source, target, ...notAfter, ...notBefore].some((item, i) => typeof item !== "string" || i > 1 && !item)) {
            throw new TypeError(`Term ${index} can never be used: malformed`);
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
    const known = readTerms(terms), rules = new Map();
    known.forEach((term, index) => {
        const { source, target, kind } = term, folded = lower(source);
        const edit = place(source, { start: 0, end: source.length, before: source, after: target, kind });
        const both = `${source}\n${target}`;
        const reason = !folded ? "empty" : rules.has(folded) ? "duplicate" : typeof edit === "string" ? edit
            : marks(both, AMOUNT)[0] ? "number" : marks(both, NEGATION)[0] ? "negation" : refuse(source, edit, pairsOf([term]));
        if (reason)
            throw new TypeError(`Term ${index} can never be used: ${reason}`);
        rules.set(folded, term);
    });
    const sorted = [...rules].sort(([a], [b]) => codePoints(b) - codePoints(a));
    const reviewer = ({ text }) => {
        const folded = lower(text), taken = new Uint8Array(text.length), edits = [];
        const isIn = (at) => /^\w\w$/.test(text.slice(at - 1, at + 1));
        for (const [source, { target, kind, notAfter, notBefore }] of sorted) {
            for (let at = -1; (at = folded.indexOf(source, at + 1)) >= 0;) {
                const end = at + source.length;
                if (taken.subarray(at, end).includes(1) || isIn(at) || isIn(end) ||
                    notAfter.some((item) => folded.endsWith(item, at)) || notBefore.some((item) => folded.startsWith(item, end)))
                    continue;
                taken.fill(1, at, end);
                const before = text.slice(at, end);
                const after = kind !== "casing" && /^[A-Z]/.test(before) && /^[a-z][^A-Z]*$/.test(target) ? target[0].toUpperCase() + target.slice(1) : target;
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
    if ([timeoutMs, maxPending].some((value) => !Number.isInteger(value) || value < 1 || value >= 2 ** 31)) {
        throw new RangeError("Expected positive integers");
    }
    const known = options.terms ? readTerms(options.terms) : glossaries.get(reviewer) ?? [];
    const pairs = pairsOf(known);
    const terms = Object.freeze([...new Set(known.map(({ target }) => target))]);
    const utterances = new Map(), open = new Set(), locked = new Set(), waiters = new Set(), told = [];
    const counts = { committed: 0, reviewed: 0, unchanged: 0, skipped: 0, timeouts: 0, failed: 0, malformed: 0, rejected: 0, busy: 0,
        late: 0, appliedEdits: 0, rejectedEdits: 0, callbackErrors: 0, pending: 0 };
    let telling = false, closed = false;
    const view = ({ id, state, request: { text }, outcome, error, undone }) => ({
        utteranceId: id, state, rawText: text, displayText: undone ? text : outcome.text, edits: outcome.edits.map((edit) => ({ ...edit })),
        error: error && `review-${error}`, canUndo: outcome.edits.length > 0 && !undone && !locked.has(id), canRedo: undone && !locked.has(id)
    });
    const create = (id, state, request) => ({ id, state, request, undone: false, error: null,
        outcome: { text: request.text, edits: [], rejected: [] }, deadline: performance.now() + timeoutMs, abort: new AbortController() });
    const snapshot = (id) => view(utterances.get(id) ?? create(id, "listening", { text: "" }));
    function tell(utterance) {
        if (!onChange)
            return;
        told.push(view(utterance));
        if (telling)
            return;
        telling = true;
        while (told.length)
            try {
                onChange(told.shift());
            }
            catch {
                counts.callbackErrors++;
            }
        telling = false;
    }
    function settle(utterance, error, outcome) {
        clearTimeout(utterance.timer);
        open.delete(utterance);
        utterance.error = error;
        counts[utterance.state = error || !outcome ? "skipped" : outcome.edits.length ? "reviewed" : "unchanged"]++;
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
            outcome = judge(request.text, await reviewer(request, utterance.abort.signal), pairs);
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
        if (typeof id !== "string" || !id || typeof request.text !== "string")
            throw new TypeError("Expected a text");
        const old = utterances.get(id);
        if (old && locked.has(id))
            return view(old);
        if (closed)
            throw new Error("The controller is closed");
        clearTimeout(old?.timer);
        open.delete(old);
        old?.abort.abort();
        const utterance = create(id, "committed", Object.freeze(request));
        utterances.set(id, utterance);
        if (utterances.size > 4096)
            utterances.delete([...utterances.values()].find((item) => item !== utterance && !open.has(item))?.id);
        counts.committed++;
        if (locked.has(id) || open.size >= maxPending) {
            settle(utterance, locked.has(id) ? null : "busy");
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
        if (utterance?.outcome.edits.length && utterance.undone !== undone && !locked.has(id)) {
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
        commit(id, text, { before, after, context, alternatives = [] } = {}) {
            if (![before, after, context].every((value) => value == null || typeof value === "string") ||
                !Array.isArray(alternatives) || alternatives.some((value) => typeof value !== "string"))
                throw new TypeError("Expected a text");
            const old = utterances.get(id);
            if (!old)
                return begin(id, { text, before, after, terms, context, alternatives: Object.freeze([...alternatives]) });
            if (old.request.text !== text)
                throw new TypeError("Expected the same text");
            return view(old);
        },
        supersede(id, text) {
            return begin(id, { terms, ...utterances.get(id)?.request, text, alternatives: Object.freeze([]) });
        },
        cancel,
        lock(id) {
            if (typeof id !== "string" || !id)
                throw new TypeError("Expected a text");
            locked.add(id);
            if (locked.size > 4096)
                locked.delete(locked.values().next().value);
            cancel(id);
            return snapshot(id);
        },
        undo: (id) => show(id, true),
        redo: (id) => show(id, false),
        snapshot,
        wait: (timeoutMs) => new Promise((resolve) => {
            const done = () => {
                clearTimeout(timer);
                waiters.delete(done);
                resolve(!open.size);
            };
            const timer = timeoutMs === undefined ? timeoutMs : setTimeout(done, timeoutMs);
            waiters.add(done);
            if (!open.size)
                done();
        }),
        stats: () => ({ ...counts, pending: open.size }),
        close() {
            cancel();
            closed = true;
        },
    };
}
