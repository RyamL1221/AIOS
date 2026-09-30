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


@dataclass
class UsageLabel:
    """One injected memory's usage label."""

    memory_id: Optional[str]
    semantic: float
    lexical: float
    used: bool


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
    ) -> None:
        self._model_getter = model_getter
        self.semantic_threshold = float(semantic_threshold)
        self.lexical_threshold = float(lexical_threshold)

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
        )

    def label_trial(
        self,
        injected: List[Dict[str, Any]],
        response_text: Optional[str],
    ) -> List[UsageLabel]:
        """Label each injected memory as used / not used for one trial.

        Args:
            injected: list of ``{"memory_id": str, "text": str}`` (the
                memories actually injected into the prompt).
            response_text: the assistant's response text.

        Returns:
            One ``UsageLabel`` per injected memory (empty list when there
            are no injections or the response is empty). Never raises.
        """
        if not injected or not (response_text or "").strip():
            return []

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
    ) -> None:
        self.enabled = bool(enabled)
        self._episode_logger = episode_logger
        self._labeler = UsageLabeler(
            model_getter=model_getter,
            semantic_threshold=semantic_threshold,
            lexical_threshold=lexical_threshold,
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
                    llm_core=llm_core,
                ),
                daemon=True,
            ).start()
        except Exception:  # pragma: no cover - defensive
            logger.warning("failed to spawn usage-labeler thread",
                           exc_info=True)

    def _label_and_emit(
        self, *, injected, response_text, run_id, trial_id, user_id,
        llm_core,
    ) -> None:
        try:
            labels = self._labeler.label_trial(injected, response_text)
            self._episode_logger.log_usage(
                run_id=run_id, trial_id=trial_id, user_id=user_id,
                llm_core=llm_core,
                labels=[
                    {
                        "memory_id": lb.memory_id,
                        "semantic": lb.semantic,
                        "lexical": lb.lexical,
                        "used": lb.used,
                    }
                    for lb in labels
                ],
                semantic_threshold=self._labeler.semantic_threshold,
                lexical_threshold=self._labeler.lexical_threshold,
                labeler_version=LABELER_VERSION,
            )
        except Exception:  # pragma: no cover - defensive
            logger.warning("usage labeling failed (swallowed)",
                           exc_info=True)
