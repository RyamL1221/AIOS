"""Known issue 31: the kernel's Mem0 per-user collection names kept only
the first 49 characters of a long user id, so two ids sharing that
prefix shared a collection. Long ids now keep a hash of the full id;
ids that fit keep their old name."""
import re

from aios.memory.providers.mem0 import Mem0Provider

VALID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,61}[a-zA-Z0-9]$")


def provider(prefix="mem0_memories"):
    p = Mem0Provider.__new__(Mem0Provider)
    p._default_collection_prefix = prefix
    return p


def test_long_ids_sharing_a_prefix_get_different_collections():
    p = provider()
    base = "jordan_mcallister_pilot-qwen-kmem0-kernel_shared-h2"
    a = p._collection_name_for_user(base + "_t10__kernel_shared")
    b = p._collection_name_for_user(base + "_t11__kernel_shared")
    assert a != b
    assert len(a) <= 63 and VALID.match(a) and VALID.match(b)


def test_a_long_id_keeps_the_name_it_had():
    """Subtask 20b, G4: every name now carries a digest. Ids too long
    to fit had one already and keep their names (values computed with
    the code before the change); ids that fit used to keep their bare
    name, which two ids could share."""
    p = provider()
    assert p._collection_name_for_user(
        "jordan_mcallister_pilot-qwen-kmem0-kernel_shared-h2_t10"
        "__kernel_shared"
    ) == "mem0_memories_jordan_mcallister_pilot-qwen-kmem0-ker_188f431b6f"
    assert p._collection_name_for_user(
        "u007_bench-v2-s17-kinh-kernel_shared-h0__kernel_shared"
    ) == "mem0_memories_u007_bench-v2-s17-kinh-kernel_shared-h_fb71e8946c"


def test_the_name_is_stable():
    p = provider()
    uid = "x" * 80
    assert p._collection_name_for_user(uid) == \
        p._collection_name_for_user(uid)


def test_a_long_prefix_still_gives_valid_distinct_names():
    p = provider(prefix="p" * 52)
    a = p._collection_name_for_user("user_" + "a" * 40 + "1")
    b = p._collection_name_for_user("user_" + "a" * 40 + "2")
    assert a != b and VALID.match(a) and VALID.match(b)


# --- Subtask 20b, G4: every name carries a digest of the raw id --------


def test_ids_that_sanitize_alike_get_different_collections():
    p = provider()
    names = {p._collection_name_for_user(uid) for uid in (
        "alice.smith", "alice_smith", "alice smith", "alice@smith")}
    assert len(names) == 4 and all(VALID.match(n) for n in names)


def test_ids_without_an_ascii_letter_or_digit_get_their_own_collections():
    p = provider()
    names = [p._collection_name_for_user(uid)
             for uid in ("张三", "李四", "@@@", "---", "default")]
    assert len(set(names)) == 5 and all(VALID.match(n) for n in names)


def test_a_short_id_keeps_its_readable_part_beside_the_digest():
    name = provider()._collection_name_for_user("alice")
    assert re.fullmatch(r"mem0_memories_alice_[0-9a-f]{10}", name)


def test_each_users_collection_is_logged_at_info(caplog):
    """The name holds a digest, so the log is how a store is inspected:
    which collection holds which user's rows (Subtask 20b, G4)."""
    import logging
    import threading
    from types import SimpleNamespace
    from unittest.mock import patch

    p = provider()
    p.default_user_id = "default"
    p._user_clients, p._user_clients_lock = {}, threading.RLock()
    p._persistent_client = object()
    p._base_mem0_config = {"vector_store": {"config": {}}}
    p._synced_llm = None
    with patch("mem0.Memory.from_config",
               return_value=SimpleNamespace()), \
            caplog.at_level(logging.DEBUG, logger="aios.memory.providers"):
        p._get_client_for_user("alice")
    (line,) = [r for r in caplog.records
               if r.getMessage().startswith("Mem0 collection for")]
    assert line.levelno == logging.INFO
    assert "'alice'" in line.getMessage()
    assert p._collection_name_for_user("alice") in line.getMessage()
