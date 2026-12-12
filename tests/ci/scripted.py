"""Deterministic embeddings and scripted LLM replies for CI's stub model
server (docs/CI.md). Standard library only.

``embed`` is a hashed bag of words and character trigrams, L2-normalized:
texts that share words score high, and the same text always gives the
same vector, on every machine.

``reply`` answers one LLM request the way the backend that sent it
needs, telling the backends apart by what they ask:

- Graphiti asks for a JSON schema whose title is one of its response
  models (``ExtractedEntities``, ``ExtractedEdges``, ...): the user and
  one entity per fact, each fact worded as the write's text, no
  duplicates, no contradictions, no dates (the scripted LLM of
  ``tests/modules/memory/_graphiti_script.py``).
- A-MEM's analysis and evolution prompts: keywords are the content's
  capitalized words, the context "About: <content>", no evolution
  (``tests/modules/memory/_amem_script.py`` with ``evolve=False``).
- Mem0's additive extraction: one memory per new message, its text
  verbatim, so Mem0 stores what the writer wrote.
- Anything else is the assistant: ``A.``, then the lines of the memory
  block the kernel or agent put in the system message, so what an
  answer contains is what was injected.
"""
import hashlib
import json
import math
import re
from typing import Any, Dict, List, Optional

DIMENSION = 768
_TOKEN = re.compile(r"[a-z0-9]+")

# Graphiti (graphiti_core 0.31.2 prompts).
CURRENT = re.compile(
    r"<CURRENT[ _]MESSAGE>\n(.*?)\n</CURRENT[ _]MESSAGE>", re.DOTALL)
ROLE = re.compile(r"^(?:\[[^\]]*\]\s*)?(?:user|assistant): ",
                  re.IGNORECASE)
COUNT = re.compile(r"contains (\d+) entities")
ENTITIES = re.compile(r"<ENTITIES>\s*(.*?)\s*</ENTITIES>", re.DOTALL)

# A-MEM (A-mem-sys f303dfc).
AMEM_ANALYSIS = "Generate a structured analysis"
AMEM_EVOLUTION = "memory evolution agent"

# Mem0 2.0.2's ADDITIVE_EXTRACTION_PROMPT and its user prompt.
MEM0_EXTRACTION = "Memory Extractor"
MEM0_NEW = re.compile(r"## New Messages\n(.*?)\n## ", re.DOTALL)


def _features(text: str) -> List[str]:
    words = _TOKEN.findall(text.lower())
    grams = [f"#{w[i:i + 3]}" for w in words if len(w) > 3
             for i in range(len(w) - 2)]
    return words + grams


def embed(text: str, dimension: int = DIMENSION) -> List[float]:
    """A unit vector for ``text``: each word, and each trigram of a word
    longer than three letters at half weight, adds +-1 at a hashed
    index."""
    vector = [0.0] * dimension
    for feature in _features(text or ""):
        digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "little") % dimension
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign * (0.5 if feature.startswith("#") else 1.0)
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [round(v / norm, 6) for v in vector]


def topic(fact: str) -> str:
    return "topic " + hashlib.sha256(fact.encode()).hexdigest()[:8]


def _facts(prompt: str, split: bool = False) -> List[str]:
    match = CURRENT.search(prompt)
    text = match.group(1) if match else ""
    lines = [ROLE.sub("", line, count=1) for line in text.split("\n")]
    text = "\n".join(line for line in lines if line.strip())
    if not split:
        return [text] if text.strip() else []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text)
            if s.strip()]


# graphiti_core 0.31.2's response models that adding and summarizing
# ask for (graphiti_core/prompts).
GRAPHITI_MODELS = {
    "ExtractedEntities", "ExtractedEdges", "NodeResolutions",
    "EdgeDuplicate", "EdgeTimestamps", "BatchEdgeTimestamps",
    "SummarizedEntities", "EntitySummary", "Summary", "SummaryDescription",
}


def graphiti_reply(name: str, prompt: str, split: bool = False) -> Dict:
    """Graphiti's response model ``name`` for ``prompt``."""
    if name == "ExtractedEntities":
        return {"extracted_entities": [
            {"name": "user", "entity_type_id": 0}] + [
            {"name": topic(f), "entity_type_id": 0}
            for f in _facts(prompt, split)]}
    if name == "ExtractedEdges":
        return {"edges": [
            {"source_entity_name": "user", "target_entity_name": topic(f),
             "relation_type": "STATES", "fact": f,
             "valid_at": None, "invalid_at": None}
            for f in _facts(prompt, split)]}
    if name == "NodeResolutions":
        count = COUNT.search(prompt)
        n = int(count.group(1)) if count else 0
        names = [""] * n
        block = ENTITIES.search(prompt)
        try:
            for item in json.loads(block.group(1)) if block else []:
                if 0 <= int(item.get("id", -1)) < n:
                    names[int(item["id"])] = item.get("name", "")
        except (ValueError, TypeError, AttributeError):
            pass
        return {"entity_resolutions": [
            {"id": i, "name": names[i], "duplicate_candidate_id": -1}
            for i in range(n)]}
    if name == "EdgeDuplicate":
        return {"duplicate_facts": [], "contradicted_facts": []}
    if name == "EdgeTimestamps":
        return {"valid_at": None, "invalid_at": None}
    if name == "BatchEdgeTimestamps":
        return {"timestamps": []}
    if name == "SummarizedEntities":
        return {"summaries": []}
    if name in ("EntitySummary", "Summary"):
        return {"summary": ""}
    if name == "SummaryDescription":
        return {"description": ""}
    return {}


def amem_reply(prompt: str) -> Dict:
    """A-MEM's analysis or (declined) evolution for ``prompt``."""
    if AMEM_ANALYSIS in prompt:
        content = prompt.split("Content for analysis:", 1)[1].strip()
        return {"keywords": re.findall(r"\b[A-Z][a-zA-Z0-9-]+", content),
                "context": f"About: {content}", "tags": ["note"]}
    return {"should_evolve": False, "actions": [],
            "suggested_connections": [], "tags_to_update": [],
            "new_context_neighborhood": [], "new_tags_neighborhood": []}


def mem0_reply(prompt: str) -> Dict:
    """Mem0's extraction: each new message's text as one memory."""
    match = MEM0_NEW.search(prompt + "\n## ")
    raw = match.group(1).strip() if match else ""
    try:
        messages = json.loads(raw)
        texts = [m.get("content", "") for m in messages
                 if isinstance(m, dict)]
    except (ValueError, TypeError):
        texts = [raw]
    texts = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    return {"memory": [{"id": str(i), "text": t}
                       for i, t in enumerate(texts)]}


def assistant_reply(messages: List[Dict[str, Any]]) -> str:
    """``A.`` and the system message's lines that look like memory rows
    (bullets or numbered), at most 40."""
    system = "\n".join(str(m.get("content") or "") for m in messages
                       if m.get("role") == "system")
    rows = [line.strip() for line in system.splitlines()
            if re.match(r"\s*(?:[-*•]|\d+[.)]|\[)", line)]
    return "\n".join(["A."] + rows[:40])


def _text(messages: List[Dict[str, Any]]) -> str:
    return "\n".join(str(m.get("content") or "") for m in messages)


def reply(messages: List[Dict[str, Any]],
          fmt: Optional[Any] = None) -> str:
    """The reply text to one LLM request (``messages`` as role/content
    dicts; ``fmt`` the request's ``format``: a JSON schema, ``"json"`` or
    None)."""
    prompt = _text(messages)
    title = fmt.get("title") if isinstance(fmt, dict) else None
    if title in GRAPHITI_MODELS:
        return json.dumps(graphiti_reply(title, prompt))
    user = "\n".join(str(m.get("content") or "") for m in messages
                     if m.get("role") == "user")
    if AMEM_ANALYSIS in prompt or AMEM_EVOLUTION in prompt:
        return json.dumps(amem_reply(user or prompt))
    if MEM0_EXTRACTION in prompt:
        return json.dumps(mem0_reply(user or prompt))
    if isinstance(fmt, dict) and isinstance(fmt.get("properties"), dict):
        fields = writer_reply(user, fmt["properties"])
        if fields is not None:
            return json.dumps(fields)
    if fmt == "json":
        # A v1 writer through the kernel, which asks for ``json_object``
        # and no schema: its input, when that is a JSON object.
        try:
            given = json.loads(user)
        except ValueError:
            given = None
        return json.dumps(given if isinstance(given, dict) else {})
    if isinstance(fmt, dict):
        return "{}"
    return assistant_reply(messages)


EMPTY = {"string": "", "array": [], "object": {}, "integer": 0,
         "number": 0, "boolean": False}


def writer_reply(user: str, properties: Dict[str, Any]) -> Optional[Dict]:
    """A v1 writer's extraction (Subtask 22's LangGraph cells): its
    input is the profile or task context as JSON; answer the schema's
    fields from it, an empty value of the field's type for one it lacks.
    None when the input is not a JSON object."""
    try:
        given = json.loads(user)
    except (TypeError, ValueError):
        return None
    if not isinstance(given, dict):
        return None
    return {name: given.get(name, EMPTY.get(spec.get("type"), ""))
            for name, spec in properties.items()}
