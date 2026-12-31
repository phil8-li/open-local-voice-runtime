"""Evidence-based post-utterance correction (Goal 6: C7).

Standard library only (plus ``.review`` and ``.profile``). Zero network calls,
zero engine imports, and zero transcript text, context, or personal terms in
``repr`` or exceptions.

Every candidate edit must pass the phonetic sound gate (``are_similar_sounding``),
be supported by at least ``min_signals`` independent signals with a unique best
target (ties propose nothing), and pass ``validate_review`` (protecting numbers,
amounts, dates, identifiers, negations, and repetitions in code).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import re
from typing import Literal

from .profile import ProfileTerm, _onsets_agree, are_similar_sounding, sound_key
from .review import (
    ReviewEdit,
    ReviewKind,
    ReviewRequest,
    ReviewTerm,
    Reviewer,
    _HAS_HAN,
    _UNIT,
    validate_review,
)

Signal = Literal["alternatives", "terms", "context"]
ALL_SIGNALS: frozenset[Signal] = frozenset(("alternatives", "terms", "context"))

_MAX_TEXT_CHARS = 20_000
_MAX_DIFF_UNITS = 400
_MAX_SPAN_UNITS = 4
_MAX_CONTEXT_NOMINATORS = 256
_ASCII_LOWER = {code: code + 32 for code in range(65, 91)}


def _ascii_lower(text: str) -> str:
    return text.translate(_ASCII_LOWER)


def _unit_matches(text: str) -> list[re.Match[str]]:
    return list(_UNIT.finditer(text))


def _unit_key(text: str) -> tuple[str, ...]:
    return tuple(m[0].lower() for m in _UNIT.finditer(text))


def _lcs_replaced_runs(
    src_units: list[str], alt_units: list[str]
) -> list[tuple[int, int, int, int]]:
    """Return replaced (s0, s1, a0, a1) unit index runs between two unit sequences."""
    m, n = len(src_units), len(alt_units)
    start = 0
    while start < m and start < n and src_units[start] == alt_units[start]:
        start += 1
    end_s, end_a = m, n
    while end_s > start and end_a > start and src_units[end_s - 1] == alt_units[end_a - 1]:
        end_s -= 1
        end_a -= 1

    sm = end_s - start
    an = end_a - start
    if sm == 0 or an == 0 or sm > _MAX_DIFF_UNITS or an > _MAX_DIFF_UNITS:
        return []

    s_mid = src_units[start:end_s]
    a_mid = alt_units[start:end_a]

    dp = [[0] * (an + 1) for _ in range(sm + 1)]
    for i in range(sm - 1, -1, -1):
        si = s_mid[i]
        row = dp[i]
        nxt = dp[i + 1]
        for j in range(an - 1, -1, -1):
            if si == a_mid[j]:
                row[j] = nxt[j + 1] + 1
            else:
                row[j] = nxt[j] if nxt[j] >= row[j + 1] else row[j + 1]

    # Collect matching anchors in order.
    anchors: list[tuple[int, int]] = []
    i = j = 0
    while i < sm and j < an:
        if s_mid[i] == a_mid[j]:
            anchors.append((start + i, start + j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    anchors.append((end_s, end_a))

    runs: list[tuple[int, int, int, int]] = []
    prev_s, prev_a = start, start
    for cur_s, cur_a in anchors:
        if cur_s > prev_s and cur_a > prev_a:
            if (cur_s - prev_s) <= _MAX_SPAN_UNITS and (cur_a - prev_a) <= _MAX_SPAN_UNITS:
                runs.append((prev_s, cur_s, prev_a, cur_a))
        prev_s, prev_a = cur_s + 1, cur_a + 1
    return runs


def _build_context_index(parts: Iterable[str | None]) -> dict[tuple[str, ...], str]:
    """Index 1..4-unit sequences appearing in host context (key -> first original surface)."""
    index: dict[tuple[str, ...], str] = {}
    for part in parts:
        if not isinstance(part, str) or not part.strip():
            continue
        clipped = part[:_MAX_TEXT_CHARS]
        matches = _unit_matches(clipped)
        lows = [m[0].lower() for m in matches]
        n = len(matches)
        for i in range(n):
            max_w = min(_MAX_SPAN_UNITS, n - i)
            for w in range(1, max_w + 1):
                key = tuple(lows[i : i + w])
                if key not in index:
                    index[key] = clipped[matches[i].start() : matches[i + w - 1].end()]
    return index


def _onset_buckets(key: str) -> tuple[str, ...]:
    """Return every onset bucket matching ``_onsets_agree`` (leading vowel 'a' matches 2nd char)."""
    if not key:
        return ()
    if key[0] == "a" and len(key) > 1 and key[1] != "a":
        return (key[0], key[1])
    return (key[0],)


def _maybe_similar(
    src: str,
    src_key: str,
    tgt: str,
    tgt_key: str,
) -> bool:
    """Fast lossless pre-filter matching ``profile._onsets_agree`` before ``are_similar_sounding``."""
    if not _onsets_agree(src_key, tgt_key):
        return False
    kl = max(len(src_key), len(tgt_key))
    sl = max(len(src), len(tgt))
    if abs(len(src_key) - len(tgt_key)) * 4 > kl and abs(len(src) - len(tgt)) * 4 > sl:
        return False
    return True


def _is_cjk_only(text: str) -> bool:
    return bool(_HAS_HAN.search(text)) and not any(ch.isascii() and ch.isalpha() for ch in text)


def _preserve_sentence_capital(source: str, target: str) -> str:
    if (
        source
        and target
        and "A" <= source[0] <= "Z"
        and "a" <= target[0] <= "z"
        and target == _ascii_lower(target)
    ):
        return target[0].upper() + target[1:]
    return target


class _EvidenceReviewer:
    """Multi-signal evidence-gated reviewer (alternatives, personal terms, host context)."""

    def __init__(
        self,
        *,
        terms: Callable[[], Iterable[ProfileTerm | str]] = tuple,
        context: Callable[[], str] = str,
        signals: Iterable[Signal] = ALL_SIGNALS,
        min_signals: int = 2,
    ) -> None:
        if not callable(terms) or not callable(context):
            raise ValueError("Expected terms and context to be callables")
        sig_set = frozenset(signals)
        if not sig_set.issubset(ALL_SIGNALS):
            raise ValueError("Unknown evidence signal")
        if type(min_signals) is not int or min_signals < 1:
            raise ValueError("min_signals must be a positive integer")
        self._terms_fn = terms
        self._context_fn = context
        self._signals: frozenset[Signal] = sig_set
        self._min_signals = min_signals

    def __repr__(self) -> str:
        return (
            f"evidence_reviewer(signals={len(self._signals)}, "
            f"min_signals={self._min_signals})"
        )

    def __call__(self, request: ReviewRequest) -> list[ReviewEdit]:
        text = request.text
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT_CHARS:
            return []
        if self._min_signals > len(self._signals):
            return []

        matches = _unit_matches(text)
        if not matches:
            return []
        lows = [m[0].lower() for m in matches]
        n_units = len(matches)

        # (char_start, char_end) -> {target_low: [best_surface, priority, set_of_signals]}
        # Priority: 3 = terms, 2 = alternatives, 1 = context (prefers canonical term casing).
        candidates: dict[tuple[int, int], dict[str, list[object]]] = {}

        def add_candidate(
            start: int,
            end: int,
            target: str,
            signal: Signal,
            priority: int,
            *,
            explicit_pair: bool = False,
        ) -> None:
            if start < 0 or end <= start or end > len(text):
                return
            source = text[start:end]
            if not source or not target:
                return
            adjusted = _preserve_sentence_capital(source, target)
            if source == adjusted:
                return
            # Guard against high-collision single-character CJK edits (4.2% random collision rate)
            # and mismatched-length CJK-to-CJK phonetic expansions (e.g. "家" -> "记要").
            if not explicit_pair and _is_cjk_only(source) and _is_cjk_only(adjusted):
                src_u = _unit_matches(source)
                tgt_u = _unit_matches(adjusted)
                if len(src_u) <= 1 or len(src_u) != len(tgt_u):
                    return
            if not are_similar_sounding(source, adjusted):
                return
            span_map = candidates.setdefault((start, end), {})
            t_low = adjusted.lower()
            existing = span_map.get(t_low)
            if existing is None:
                span_map[t_low] = [adjusted, priority, {signal}]
            else:
                if priority > int(existing[1]):  # type: ignore[arg-type]
                    existing[0] = adjusted
                    existing[1] = priority
                existing[2].add(signal)  # type: ignore[attr-defined]

        # 1. Gather active personal terms (only when "terms" signal is enabled).
        # Bucket term targets by (onset_bucket, unit_len) -> [(target, target_low, target_key)]
        term_targets_by_bucket: dict[tuple[str, int], list[tuple[str, str, str]]] = {}
        explicit_sources: list[tuple[tuple[str, ...], str]] = []
        key_cache: dict[str, str] = {}

        def cached_key(s: str) -> str:
            k = key_cache.get(s)
            if k is None:
                k = sound_key(s)
                key_cache[s] = k
            return k

        def index_target(raw_target: str, seen_targets: set[str]) -> None:
            t_low = raw_target.lower()
            if t_low in seen_targets:
                return
            seen_targets.add(t_low)
            t_len = len(_unit_matches(raw_target))
            t_key = cached_key(raw_target)
            if 1 <= t_len <= _MAX_SPAN_UNITS and t_key:
                for b in _onset_buckets(t_key):
                    term_targets_by_bucket.setdefault((b, t_len), []).append(
                        (raw_target, t_low, t_key)
                    )

        if "terms" in self._signals:
            seen_targets: set[str] = set()
            try:
                raw_terms = list(self._terms_fn())
            except Exception:
                raw_terms = []
            for item in raw_terms:
                if isinstance(item, ProfileTerm):
                    if item.status != "active":
                        continue
                    if item.source is not None:
                        src_k = _unit_key(item.source)
                        if src_k:
                            explicit_sources.append((src_k, item.target))
                    index_target(item.target, seen_targets)
                elif isinstance(item, str) and item.strip():
                    index_target(item.strip(), seen_targets)
            for req_term in request.terms:
                if isinstance(req_term, str) and req_term.strip():
                    index_target(req_term.strip(), seen_targets)

        # 2. Signal A: alternatives (aligned via LCS diff against request.alternatives).
        if "alternatives" in self._signals:
            for alt in request.alternatives:
                if not isinstance(alt, str) or not alt.strip() or alt == text or len(alt) > _MAX_TEXT_CHARS:
                    continue
                alt_matches = _unit_matches(alt)
                if not alt_matches:
                    continue
                alt_lows = [m[0].lower() for m in alt_matches]
                for s0, s1, a0, a1 in _lcs_replaced_runs(lows, alt_lows):
                    c_start = matches[s0].start()
                    c_end = matches[s1 - 1].end()
                    alt_span = alt[alt_matches[a0].start() : alt_matches[a1 - 1].end()]
                    add_candidate(c_start, c_end, alt_span, "alternatives", 2)

        # 3. Signal B: active personal terms (explicit source matches + sound-similar target matches).
        if "terms" in self._signals:
            for src_key, target in explicit_sources:
                w = len(src_key)
                if w == 0 or w > n_units:
                    continue
                for i in range(n_units - w + 1):
                    if tuple(lows[i : i + w]) == src_key:
                        add_candidate(
                            matches[i].start(),
                            matches[i + w - 1].end(),
                            target,
                            "terms",
                            3,
                            explicit_pair=True,
                        )
            # Also match sound-similar spans against active personal targets (bucketed by onset).
            if term_targets_by_bucket:
                for i in range(n_units):
                    for w in range(1, min(_MAX_SPAN_UNITS, n_units - i) + 1):
                        c_start = matches[i].start()
                        c_end = matches[i + w - 1].end()
                        span_txt = text[c_start:c_end]
                        span_key = cached_key(span_txt)
                        if not span_key:
                            continue
                        span_low = span_txt.lower()
                        checked_targets: set[str] = set()
                        for onset in _onset_buckets(span_key):
                            for target_len in range(max(1, w - 1), min(_MAX_SPAN_UNITS, w + 1) + 1):
                                for target, t_low, t_key in term_targets_by_bucket.get((onset, target_len), ()):
                                    if t_low == span_low or t_low in checked_targets:
                                        continue
                                    checked_targets.add(t_low)
                                    if _maybe_similar(span_txt, span_key, target, t_key):
                                        add_candidate(c_start, c_end, target, "terms", 3)

        # 4. Signal C: host context (corroborates candidates where target is in context & source is NOT;
        #    also vetoes replacing a recognized span that is itself confirmed by host context!).
        if "context" in self._signals:
            try:
                host_ctx = self._context_fn()
            except Exception:
                host_ctx = ""
            ctx_index = _build_context_index((host_ctx, request.context, request.before, request.after))
            if ctx_index:
                # Corroborate or veto all existing nominated candidates.
                for (c_start, c_end), span_map in list(candidates.items()):
                    src_key = _unit_key(text[c_start:c_end])
                    if src_key in ctx_index:
                        # Host context explicitly contains the recognized source span:
                        # treat as negative evidence and veto replacing it.
                        del candidates[(c_start, c_end)]
                        continue
                    for entry in span_map.values():
                        tgt_key = _unit_key(str(entry[0]))
                        if tgt_key in ctx_index:
                            entry[2].add("context")  # type: ignore[attr-defined]

                # When min_signals == 1 (e.g. context_only ablation), allow context words
                # to nominate phonetic neighbors directly (bucketed by onset + unit length).
                if self._min_signals == 1:
                    ctx_buckets: dict[tuple[str, int], list[tuple[tuple[str, ...], str, str]]] = {}
                    for idx_c, (tgt_key, tgt_surface) in enumerate(ctx_index.items()):
                        if idx_c >= _MAX_CONTEXT_NOMINATORS:
                            break
                        tk = cached_key(tgt_surface)
                        if tk:
                            for b in _onset_buckets(tk):
                                ctx_buckets.setdefault((b, len(tgt_key)), []).append(
                                    (tgt_key, tgt_surface, tk)
                                )
                    for i in range(n_units):
                        for w in range(1, min(_MAX_SPAN_UNITS, n_units - i) + 1):
                            src_key = tuple(lows[i : i + w])
                            if src_key in ctx_index:
                                continue
                            c_start = matches[i].start()
                            c_end = matches[i + w - 1].end()
                            span_txt = text[c_start:c_end]
                            span_key = cached_key(span_txt)
                            if not span_key:
                                continue
                            checked_ctx: set[tuple[str, ...]] = set()
                            for onset in _onset_buckets(span_key):
                                for tlen in range(max(1, w - 1), min(_MAX_SPAN_UNITS, w + 1) + 1):
                                    for tgt_key, tgt_surface, tk in ctx_buckets.get((onset, tlen), ()):
                                        if tgt_key == src_key or tgt_key in checked_ctx:
                                            continue
                                        checked_ctx.add(tgt_key)
                                        if _maybe_similar(span_txt, span_key, tgt_surface, tk):
                                            add_candidate(c_start, c_end, tgt_surface, "context", 1)

        # 5. Select winners: require >= min_signals AND unique strict best target (ties propose nothing).
        ranked: list[tuple[int, int, int, ReviewEdit]] = []
        for (c_start, c_end), span_map in candidates.items():
            qualified: list[tuple[int, str, frozenset[Signal]]] = []
            for entry in span_map.values():
                sigs = frozenset(entry[2])  # type: ignore[arg-type]
                if len(sigs) >= self._min_signals:
                    qualified.append((len(sigs), str(entry[0]), sigs))
            if not qualified:
                continue
            best_score = max(q[0] for q in qualified)
            winners = [q for q in qualified if q[0] == best_score]
            if len(winners) != 1:
                continue  # Ambiguous tie: propose nothing!
            score, target, sigs = winners[0]
            kind: ReviewKind = "term" if "terms" in sigs else "homophone"
            ranked.append(
                (
                    -score,
                    -(c_end - c_start),
                    c_start,
                    ReviewEdit(c_start, c_end, text[c_start:c_end], target, kind),
                )
            )

        if not ranked:
            return []

        # Resolve overlapping spans greedily by (highest signal count, longest span, leftmost).
        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        chosen: list[ReviewEdit] = []
        for _, _, _, edit in ranked:
            if any(edit.start < other.end and other.start < edit.end for other in chosen):
                continue
            chosen.append(edit)
        chosen.sort(key=lambda e: e.start)

        # Validate strictly without any terms= bypass so every proposed edit agrees with
        # ReviewController and preserves word-after-number and cross-script rules.
        outcome = validate_review(text, chosen)
        return list(outcome.edits)


def _overlaps_edit(a: ReviewEdit, b: ReviewEdit) -> bool:
    return (a.start < b.end and b.start < a.end) or (a.start == a.end == b.start == b.end)


class _ComposedReviewer:
    """Run multiple reviewers in priority order, validating each before reserving spans."""

    def __init__(self, reviewers: tuple[Reviewer, ...]) -> None:
        self._reviewers = reviewers

    def __repr__(self) -> str:
        return f"compose_reviewers({len(self._reviewers)} reviewers)"

    def __call__(self, request: ReviewRequest) -> list[ReviewEdit]:
        accepted: list[ReviewEdit] = []
        for reviewer in self._reviewers:
            try:
                raw_edits = reviewer(request)
            except Exception:
                continue
            parsed: list[ReviewEdit] = []
            try:
                items = list(raw_edits)
            except Exception:
                continue
            for raw in items:
                if isinstance(raw, ReviewEdit):
                    edit = raw
                elif isinstance(raw, Mapping):
                    try:
                        start = raw["start"]
                        end = raw["end"]
                        before = raw["before"]
                        after = raw["after"]
                        kind = raw["kind"]
                    except Exception:
                        continue
                    if (
                        type(start) is not int
                        or type(end) is not int
                        or not isinstance(before, str)
                        or not isinstance(after, str)
                        or not isinstance(kind, str)
                    ):
                        continue
                    edit = ReviewEdit(start, end, before, after, kind)  # type: ignore[arg-type]
                else:
                    continue
                parsed.append(edit)
            if not parsed:
                continue
            # Validate this reviewer's own proposals before reserving spans so an invalid
            # edit from an earlier reviewer can never shadow a valid edit from a later one.
            rev_terms = getattr(reviewer, "terms", ())
            valid_edits = validate_review(request.text, parsed, terms=rev_terms).edits
            for edit in valid_edits:
                if any(_overlaps_edit(edit, prev) for prev in accepted):
                    continue
                accepted.append(edit)
        accepted.sort(key=lambda e: e.start)
        return accepted


def evidence_reviewer(
    *,
    terms: Callable[[], Iterable[ProfileTerm | str]] = tuple,
    context: Callable[[], str] = str,
    signals: Iterable[Signal] = ALL_SIGNALS,
    min_signals: int = 2,
) -> Reviewer:
    """Create a multi-signal evidence-gated reviewer (alternatives, terms, context)."""
    return _EvidenceReviewer(
        terms=terms,
        context=context,
        signals=signals,
        min_signals=min_signals,
    )


def compose_reviewers(*reviewers: Reviewer) -> Reviewer:
    """Compose reviewers in priority order without overlapping edits."""
    for rev in reviewers:
        if not callable(rev):
            raise ValueError("Expected each reviewer to be callable")
    return _ComposedReviewer(tuple(reviewers))


__all__ = [
    "ALL_SIGNALS",
    "Signal",
    "compose_reviewers",
    "evidence_reviewer",
]
