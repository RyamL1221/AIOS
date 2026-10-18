"""Answer-to-memory usage labeler (Subtask 9).

For every memory injected into a chat prompt, decide whether the
assistant's response actually DREW ON it — the "was this memory used?"
signal the gate learner depends on. The labeler is a pure OBSERVER: it
runs after the response, off the request path, and never changes
prompts, responses, gate decisions, or injected content.

Two cheap, model-free-ish signals per injected memory:

* SEMANTIC score — the maximum cosine between the memory's text and each
  SENTENCE of the response, using the SAME MiniLM model the redundancy
  gate already loads (``MemoryManager._get_redundancy_model``); no new
  model is loaded. Catches paraphrase / semantic reuse.
* LEXICAL score — the fraction of the memory's DISTINCTIVE tokens (names,
  tools, languages, numbers, other non-stopword content words) that also
  appear in the response, normalized by the memory's distinctive-token
  count. Catches verbatim reuse of a specific name/tool/number that the
  embedding might otherwise smooth over.

Label: ``used = semantic >= u_sem OR lexical >= u_lex``, with thresholds
from config (validated against a GPT-5.4 judge in Subtask 9 step 4).

Empty response or no injected memories → no labels, no error.

Internal log messages go to the ``usage_labeler`` logger (NOT under the
``aios.*`` tree the gate-policy golden test captures), mirroring the
episode logger.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("usage_labeler")

# Bump when the scoring method changes so a label's provenance is clear.
LABELER_VERSION = "v1"
# v2 (Subtask 15): memory-SPECIFIC features (see ``_label_trial_v2``).
LABELER_VERSION_V2 = "v2"
LABELER_VERSIONS = (LABELER_VERSION, LABELER_VERSION_V2)
# v2 thresholds per memory type: used = margin >= m OR specific_lexical
# >= x. Set from the pm_v1 re-validation (docs/USAGE_LABELER.md);
# "default" applies to any other memory type.
DEFAULT_V2_THRESHOLDS: Dict[str, Dict[str, float]] = {
    "conversation": {"margin": 0.175, "specific_lexical": 0.2},
    "profile": {"margin": 0.375, "specific_lexical": 0.15},
    "task_context": {"margin": 0.3, "specific_lexical": 0.3},
    "default": {"margin": 0.175, "specific_lexical": 0.2},
}

# Provisional thresholds (overridden by validated config defaults in
# Subtask 9 step 4). Used only when a caller constructs the labeler
# without explicit thresholds.
DEFAULT_SEMANTIC_THRESHOLD = 0.45
DEFAULT_LEXICAL_THRESHOLD = 0.30


# A compact English stopword set — enough to strip function words so the
# lexical overlap keys on DISTINCTIVE content (names / tools / numbers /
# domain nouns). Intentionally small (stdlib only, no nltk dependency).
_STOPWORDS = frozenset("""
a an the and or but if then else for while of to in on at by with from
into over under again further is are was were be been being have has had
do does did doing this that these those i you he she it we they me him her
us them my your his its our their mine yours hers ours theirs as so than
too very can will just should now not no nor only own same s t don should
about above below up down out off then once here there all any both each
few more most other some such who whom which what when where why how
""".split())

# Split a response into sentence-ish spans. Simple + dependency-free:
# break on ., !, ?, or newline. Good enough for the semantic max-cosine.
_SENTENCE_SPLIT = re.compile(r"[.!?\n]+")

# Distinctive-token extraction: word/number tokens of length >= 2. We
# keep the ORIGINAL casing for a second pass that captures capitalized
# names, but match case-insensitively for overlap.
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+#-]*")


def _formatter_template_tokens() -> set:
    """Tokens the MemoryFormatter templates add to every formatted
    profile / task-context memory ("User profile", "Their name is",
    "Next steps", ...). They are never evidence that a response used one
    particular memory."""
    try:
        import json as _json

        from aios.memory.memory_formatter import format_memory

        profile = _json.dumps({"user_name": "zzq", "preferred_tools": ["zzq"],
                               "preferred_language": "zzq",
                               "response_style": "zzq"})
        task = _json.dumps({"current_project": "zzq",
                            "active_experiment": "zzq", "goals": ["zzq"],
                            "blockers": ["zzq"], "next_steps": ["zzq"]})
        text = " ".join((
            format_memory(profile, {"memory_type": "profile"}),
            format_memory(task, {"memory_type": "task_context"}),
        ))
        tokens = _distinctive_tokens(text) - {"zzq"}
    except Exception:  # pragma: no cover - defensive
        tokens = set()
    # The schema keys and their aliases (raw JSON keys, or the generic
    # "key: value" rendering of older injected text) are structure too.
    try:
        from cerebrum.memory.schema import KEY_ALIASES, SCHEMA_KEYS

        for keys in SCHEMA_KEYS.values():
            tokens |= _distinctive_tokens(" ".join(keys))
        for aliases in KEY_ALIASES.values():
            tokens |= _distinctive_tokens(" ".join(aliases))
    except Exception:  # pragma: no cover - older SDK
        pass
    return tokens


_TEMPLATE_TOKENS: Optional[set] = None


def template_tokens() -> set:
    global _TEMPLATE_TOKENS
    if _TEMPLATE_TOKENS is None:
        _TEMPLATE_TOKENS = _formatter_template_tokens()
    return _TEMPLATE_TOKENS


def specific_tokens(mem_text: str, other_texts: List[str],
                    query_text: Optional[str]) -> set:
    """The memory's distinctive tokens that no other memory of the user
    (``other_texts``), the query, or the formatter templates contain:
    the tokens only THIS memory could have put in a response (v2)."""
    toks = _distinctive_tokens(mem_text)
    toks -= template_tokens()
    toks -= _distinctive_tokens(query_text or "")
    for other in other_texts or ():
        if not toks:
            break
        toks -= _distinctive_tokens(other)
    return toks


def specific_lexical(mem_text: str, other_texts: List[str],
                     query_text: Optional[str], resp_tokens: set):
    """``(score, n_specific, n_hit)``: the share of the memory's specific
    tokens (:func:`specific_tokens`) that appear in the response; 0.0
    when the memory has no specific token."""
    spec = specific_tokens(mem_text, other_texts, query_text)
    if not spec:
        return 0.0, 0, 0
    hit = len(spec & resp_tokens)
    return hit / len(spec), len(spec), hit


def _unit(rows):
    import numpy as _np

    arr = _np.asarray(rows, dtype=float)
    if arr.ndim == 1:
        arr = arr[None, :]
    norms = _np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return arr / norms


def semantic_margins(mem_emb, other_embs, sentence_embs):
    """``(best, margin_global, margin_sentence)`` (v2).

    ``best`` = max cosine of the memory to a response sentence (the v1
    semantic score). ``margin_global`` = best minus the best sentence
    match of any other text (the user's other memories and the query).
    ``margin_sentence`` = max over sentences of (memory cosine minus the
    best other cosine to that same sentence): how much better this
    memory explains its most specific sentence than anything else does.
    """
    import numpy as _np

    if sentence_embs is None or len(sentence_embs) == 0 or mem_emb is None:
        return 0.0, 0.0, 0.0
    sents = _unit(sentence_embs)
    m = _unit(mem_emb)[0]
    mem_cos = sents @ m
    best = float(mem_cos.max())
    if other_embs is None or len(other_embs) == 0:
        return best, best, best
    other_cos = (_unit(other_embs) @ sents.T).max(axis=0)
    return (best, best - float(other_cos.max()),
            float((mem_cos - other_cos).max()))


@dataclass
class UsageLabel:
    """One injected memory's usage label. ``margin`` and
    ``specific_lexical`` are the v2 features (None under v1)."""

    memory_id: Optional[str]
    semantic: float
    lexical: float
    used: bool
    margin: Optional[float] = None
    specific_lexical: Optional[float] = None


def _split_sentences(text: str) -> List[str]:
    parts = [s.strip() for s in _SENTENCE_SPLIT.split(text or "")]
    return [p for p in parts if p]


def _distinctive_tokens(text: str) -> set:
    """Distinctive content tokens of *text*, lowercased for matching.

    Keeps: numbers (incl. decimals / versions like ``3.11``), and
    non-stopword alphanumeric words of length >= 2. Names, tools, and
    languages survive because they are not stopwords; pure function
    words are dropped.
    """
    tokens = set()
    for raw in _TOKEN_RE.findall(text or ""):
        # Strip trailing/leading boundary punctuation (a sentence period
        # or dash glued to the token) so "Python." matches "python",
        # while internal punctuation in versions/tools ("3.11", "gpt-4o",
        # "c++") is preserved.
        low = raw.lower().strip("._+#-")
        if not low:
            continue
        # Keep anything containing a digit (numbers, versions, ids).
        if any(ch.isdigit() for ch in low):
            tokens.add(low)
            continue
        if len(low) < 2:
            continue
        if low in _STOPWORDS:
            continue
        tokens.add(low)
    return tokens


class UsageLabeler:
    """Compute per-memory usage labels for a trial (Subtask 9).

    ``model_getter`` is a zero-arg callable returning the shared MiniLM
    SentenceTransformer (e.g. ``MemoryManager._get_redundancy_model``) —
    the labeler NEVER loads its own model. When ``model_getter`` is None
    or fails, the semantic score degrades to 0.0 (the lexical signal
    still applies) rather than raising.
    """

    def __init__(
        self,
        model_getter: Optional[Callable[[], Any]] = None,
        semantic_threshold: float = DEFAULT_SEMANTIC_THRESHOLD,
        lexical_threshold: float = DEFAULT_LEXICAL_THRESHOLD,
        version: str = LABELER_VERSION,
        v2_thresholds: Optional[Dict[str, Dict[str, float]]] = None,
    ) -> None:
        if version not in LABELER_VERSIONS:
            raise ValueError(
                f"usage_labeler.version={version!r}; expected one of "
                f"{LABELER_VERSIONS}")
        self._model_getter = model_getter
        self.semantic_threshold = float(semantic_threshold)
        self.lexical_threshold = float(lexical_threshold)
        self.version = version
        self.v2_thresholds = {
            k: dict(v) for k, v in DEFAULT_V2_THRESHOLDS.items()}
        for mt, thr in (v2_thresholds or {}).items():
            merged = dict(self.v2_thresholds.get(
                mt, self.v2_thresholds["default"]))
            for key, val in (thr or {}).items():
                if key not in ("margin", "specific_lexical"):
                    raise ValueError(
                        f"usage_labeler.v2.{mt}: unknown key {key!r} "
                        "(margin, specific_lexical)")
                if isinstance(val, bool) or not isinstance(
                        val, (int, float)):
                    raise ValueError(
                        f"usage_labeler.v2.{mt}.{key}={val!r} must be a "
                        "number")
                merged[key] = float(val)
            self.v2_thresholds[mt] = merged

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @classmethod
    def from_config(
        cls, memory_config: Dict[str, Any],
        model_getter: Optional[Callable[[], Any]] = None,
    ) -> "UsageLabeler":
        cfg = (memory_config or {}).get("usage_labeler", {}) or {}
        return cls(
            model_getter=model_getter,
            semantic_threshold=cfg.get(
                "semantic_threshold", DEFAULT_SEMANTIC_THRESHOLD
            ),
            lexical_threshold=cfg.get(
                "lexical_threshold", DEFAULT_LEXICAL_THRESHOLD
            ),
            version=cfg.get("version", LABELER_VERSION),
            v2_thresholds=cfg.get("v2"),
        )

    def label_trial(
        self,
        injected: List[Dict[str, Any]],
        response_text: Optional[str],
        context: Optional[List[Dict[str, Any]]] = None,
        query_text: Optional[str] = None,
    ) -> List[UsageLabel]:
        """Label each injected memory as used / not used for one trial.

        Args:
            injected: list of ``{"memory_id": str, "text": str,
                "memory_type": str}`` (the memories actually injected
                into the prompt).
            response_text: the assistant's response text.
            context: (v2) the trial's retrieval candidates, ``{memory_id,
                text}`` formatted like injected memories: the user's
                other memories a response could also have drawn on.
            query_text: (v2) the user query (responses echo it).

        Returns:
            One ``UsageLabel`` per injected memory (empty list when there
            are no injections or the response is empty). Never raises.
        """
        if not injected or not (response_text or "").strip():
            return []
        if self.version == LABELER_VERSION_V2:
            return self._label_trial_v2(injected, response_text,
                                        context or [], query_text)

        sentences = _split_sentences(response_text)
        resp_tokens = _distinctive_tokens(response_text)

        # Batch-encode the response sentences ONCE (shared model), then
        # each memory against them, so a trial with K memories does one
        # sentence encode + K memory encodes rather than K*S pair calls.
        sentence_embs = self._encode(sentences) if sentences else None

        labels: List[UsageLabel] = []
        for mem in injected:
            mem_id = mem.get("memory_id") or mem.get("id")
            mem_text = mem.get("text", "") or ""
            semantic = self._semantic_score(mem_text, sentence_embs)
            lexical = self._lexical_score(mem_text, resp_tokens)
            used = (
                semantic >= self.semantic_threshold
                or lexical >= self.lexical_threshold
            )
            labels.append(UsageLabel(
                memory_id=mem_id,
                semantic=round(semantic, 6),
                lexical=round(lexical, 6),
                used=bool(used),
            ))
        return labels

    def _label_trial_v2(self, injected, response_text, context,
                        query_text) -> List[UsageLabel]:
        """v2: what is SPECIFIC to each memory (Subtask 15).

        * margin -- the sentence margin of :func:`semantic_margins`: how
          much better this memory explains its best response sentence
          than any other memory of the user (the trial's candidates and
          the other injected memories) or the query does;
        * specific_lexical -- :func:`specific_lexical`: the share of the
          memory's tokens that no other memory, the query or the
          formatter templates contain, found in the response.

        ``used = margin >= m OR specific_lexical >= x``, thresholds per
        memory type (``usage_labeler.v2``).
        """
        sentences = _split_sentences(response_text)
        resp_tokens = _distinctive_tokens(response_text)
        sentence_embs = self._encode(sentences) if sentences else None
        labels: List[UsageLabel] = []
        for mem in injected:
            mem_id = mem.get("memory_id") or mem.get("id")
            mem_text = mem.get("text", "") or ""
            others: List[str] = []
            for item in list(context) + list(injected):
                oid = item.get("memory_id") or item.get("id")
                text = item.get("text", "") or ""
                if oid == mem_id or not text.strip() or text in others:
                    continue
                others.append(text)
            mem_emb = self._encode([mem_text]) if mem_text.strip() else None
            other_embs = self._encode(
                others + ([query_text] if query_text else []))
            try:
                best, _mg, margin = semantic_margins(
                    mem_emb, other_embs, sentence_embs)
            except Exception:  # pragma: no cover - defensive
                best, margin = 0.0, 0.0
            spec, _n, _hit = specific_lexical(
                mem_text, others, query_text, resp_tokens)
            mem_tokens = _distinctive_tokens(mem_text)
            lex_v1 = (len(mem_tokens & resp_tokens) / len(mem_tokens)
                      if mem_tokens else 0.0)
            thr = self.v2_thresholds.get(
                mem.get("memory_type") or "",
                self.v2_thresholds["default"])
            used = (margin >= thr["margin"]
                    or spec >= thr["specific_lexical"])
            labels.append(UsageLabel(
                memory_id=mem_id, semantic=round(best, 6),
                lexical=round(lex_v1, 6), used=bool(used),
                margin=round(margin, 6), specific_lexical=round(spec, 6),
            ))
        return labels

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------
    def _encode(self, texts: List[str]):
        """Encode *texts* with the shared MiniLM model, or None on failure."""
        if not texts or self._model_getter is None:
            return None
        try:
            model = self._model_getter()
            return model.encode(texts)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "usage labeler encode failed (%s); "
                "semantic score degrades to 0.0", e,
            )
            return None

    def _semantic_score(self, mem_text: str, sentence_embs) -> float:
        """Max cosine between *mem_text* and each response sentence."""
        if sentence_embs is None or not (mem_text or "").strip():
            return 0.0
        try:
            import numpy as _np

            mem_emb = self._encode([mem_text])
            if mem_emb is None:
                return 0.0
            mv = mem_emb[0]
            mv_norm = float(_np.linalg.norm(mv))
            if mv_norm == 0.0:
                return 0.0
            best = 0.0
            for sv in sentence_embs:
                sv_norm = float(_np.linalg.norm(sv))
                if sv_norm == 0.0:
                    continue
                cos = float(_np.dot(mv, sv) / (mv_norm * sv_norm))
                if cos > best:
                    best = cos
            return best
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("usage semantic score failed (%s)", e)
            return 0.0

    @staticmethod
    def _lexical_score(mem_text: str, resp_tokens: set) -> float:
        """Fraction of the memory's distinctive tokens present in the
        response, normalized by the memory's distinctive-token count.

        Returns 0.0 when the memory has no distinctive tokens (a memory
        made entirely of stopwords carries no lexical signal).
        """
        mem_tokens = _distinctive_tokens(mem_text)
        if not mem_tokens:
            return 0.0
        overlap = mem_tokens & resp_tokens
        return len(overlap) / len(mem_tokens)


class UsageLabelerRunner:
    """Runs the usage labeler AFTER a chat response, off the request path.

    Constructed once at kernel init (when the episode logger + Mem0
    provider are available) and invoked by ``SyscallExecutor`` after each
    chat response via :meth:`label_async`, which spawns a daemon thread
    so response latency is unchanged. Emits one ``usage`` episode event
    per trial. Never raises into the caller.
    """

    def __init__(
        self,
        episode_logger,
        model_getter: Optional[Callable[[], Any]] = None,
        *,
        enabled: bool = True,
        semantic_threshold: float = DEFAULT_SEMANTIC_THRESHOLD,
        lexical_threshold: float = DEFAULT_LEXICAL_THRESHOLD,
        version: str = LABELER_VERSION,
        v2_thresholds: Optional[Dict[str, Dict[str, float]]] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self._episode_logger = episode_logger
        self._labeler = UsageLabeler(
            model_getter=model_getter,
            semantic_threshold=semantic_threshold,
            lexical_threshold=lexical_threshold,
            version=version, v2_thresholds=v2_thresholds,
        )

    @classmethod
    def from_config(
        cls, memory_config: Dict[str, Any], episode_logger,
        model_getter: Optional[Callable[[], Any]] = None,
    ) -> "UsageLabelerRunner":
        cfg = (memory_config or {}).get("usage_labeler", {}) or {}
        return cls(
            episode_logger,
            model_getter=model_getter,
            enabled=bool(cfg.get("enabled", True)),
            semantic_threshold=cfg.get(
                "semantic_threshold", DEFAULT_SEMANTIC_THRESHOLD
            ),
            lexical_threshold=cfg.get(
                "lexical_threshold", DEFAULT_LEXICAL_THRESHOLD
            ),
            version=cfg.get("version", LABELER_VERSION),
            v2_thresholds=cfg.get("v2"),
        )

    def label_async(
        self,
        *,
        injected: List[Dict[str, Any]],
        response_text: Optional[str],
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        context: Optional[List[Dict[str, Any]]] = None,
        query_text: Optional[str] = None,
    ) -> None:
        """Spawn a daemon thread to label + emit the usage event.

        No-op when disabled, when there is no episode logger, or when
        there are no injected memories (nothing to label). Never raises.
        """
        if not self.enabled:
            return
        el = self._episode_logger
        if el is None or not getattr(el, "enabled", False):
            return
        if not injected:
            return
        import threading

        try:
            threading.Thread(
                target=self._label_and_emit,
                kwargs=dict(
                    injected=injected, response_text=response_text,
                    run_id=run_id, trial_id=trial_id, user_id=user_id,
                    llm_core=llm_core, context=context,
                    query_text=query_text,
                ),
                daemon=True,
            ).start()
        except Exception:  # pragma: no cover - defensive
            logger.warning("failed to spawn usage-labeler thread",
                           exc_info=True)

    def _label_and_emit(
        self, *, injected, response_text, run_id, trial_id, user_id,
        llm_core, context=None, query_text=None,
    ) -> None:
        try:
            labels = self._labeler.label_trial(
                injected, response_text, context=context,
                query_text=query_text)
            v2 = self._labeler.version == LABELER_VERSION_V2
            self._episode_logger.log_usage(
                run_id=run_id, trial_id=trial_id, user_id=user_id,
                llm_core=llm_core,
                labels=[
                    {
                        "memory_id": lb.memory_id,
                        "semantic": lb.semantic,
                        "lexical": lb.lexical,
                        "used": lb.used,
                        **({"margin": lb.margin,
                            "specific_lexical": lb.specific_lexical}
                           if v2 else {}),
                    }
                    for lb in labels
                ],
                semantic_threshold=self._labeler.semantic_threshold,
                lexical_threshold=self._labeler.lexical_threshold,
                labeler_version=self._labeler.version,
                v2_thresholds=(self._labeler.v2_thresholds if v2
                               else None),
            )
        except Exception:  # pragma: no cover - defensive
            logger.warning("usage labeling failed (swallowed)",
                           exc_info=True)
