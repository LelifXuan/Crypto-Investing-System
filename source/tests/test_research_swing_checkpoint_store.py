"""Durable immutable chunks, failed admission and correct restart after I/O."""

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from test_research_swing import frame, prefix, swing_history
from test_research_swing_checkpoint import checkpoint, clocks

from app.repositories.research_archive_lock import ResearchArchiveError, archive_files
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.schemas.research_swing_checkpoint import SwingCheckpointRoot, SwingRestartState
from app.services.research_swing import CausalSwingEngine
from app.services.research_swing_continuation import (
    advance_swing_checkpoint,
    load_swing_checkpoint,
    save_swing_checkpoint,
)


def store_at(path):
    return SwingCheckpointStore(
        ResearchDocumentStore(path, max_storage_bytes=100_000_000, min_free_bytes=0)
    )


def files(store):
    return {path.name for path, _ in archive_files(store.documents.root)}


@pytest.mark.parametrize("cut", [1, 4, 14, 15, 19, 20, 63, 64, 65, 127, 128, 129])
def test_real_file_roundtrip_and_fresh_repository_restart_continue_exactly(tmp_path, cut):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 4)
    state = checkpoint(prefix(history, cut))
    store = store_at(tmp_path / "documents")
    identity = save_swing_checkpoint(store, state)
    fresh_store = store_at(store.documents.root)
    loaded = load_swing_checkpoint(fresh_store, identity)
    assert loaded == state
    # Deliberately use only one old bar and the remaining new source window.
    source = history.model_copy(update={"candles": history.candles[cut - 1 :]})
    advanced = advance_swing_checkpoint(
        loaded, source, as_of=history.received_at, reconstructed_at=history.received_at
    )
    expected = frame(history)
    assert CausalSwingEngine.restore(advanced.checkpoint).frame(**clocks(history)) == expected
    assert load_swing_checkpoint(store, identity) == state


def test_unchanged_chunks_are_reused_and_idempotent_retry_writes_nothing(tmp_path):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 4)
    store = store_at(tmp_path / "documents")
    old = checkpoint(prefix(history, 128))
    original = save_swing_checkpoint(store, old)
    initial_files = files(store)
    assert save_swing_checkpoint(store, old) == original
    assert files(store) == initial_files
    new = checkpoint(prefix(history, 129))
    latest = save_swing_checkpoint(store, new)
    old_root = SwingCheckpointRoot.model_validate_json(store.documents.get(original))
    new_root = SwingCheckpointRoot.model_validate_json(store.documents.get(latest))
    assert new_root.bar_hashes.documents[:2] == old_root.bar_hashes.documents
    assert len(new_root.bar_hashes.documents) == 3
    # At most one new partial leaf per stream plus a root for a single bar.
    assert len(files(store) - initial_files) <= 8
    after = files(store)
    assert save_swing_checkpoint(store, new) == latest
    assert files(store) == after
    assert load_swing_checkpoint(store, original) == old


def test_concurrent_identical_admission_has_one_immutable_root_and_coherent_leaves(tmp_path):
    history = swing_history()
    state = checkpoint(history)
    store = store_at(tmp_path / "documents")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: save_swing_checkpoint(store, state), range(8)))
    assert len(set(results)) == 1
    assert load_swing_checkpoint(store, results[0]) == state
    assert not list(store.documents.root.rglob("*.pending"))


def test_root_is_admitted_last_and_failed_publication_leaves_old_checkpoint_usable(
    tmp_path, monkeypatch
):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 4)
    store = store_at(tmp_path / "documents")
    old = checkpoint(prefix(history, 128))
    identity = save_swing_checkpoint(store, old)
    put = store.documents.put
    attempted = []

    def fail_root(content):
        payload = json.loads(content)
        attempted.append(payload["schema_version"])
        if payload["schema_version"] == "research-swing-checkpoint-v1":
            raise OSError("injected root admission failure")
        return put(content)

    monkeypatch.setattr(store.documents, "put", fail_root)
    newer = checkpoint(prefix(history, 129))
    with pytest.raises(OSError, match="injected root"):
        save_swing_checkpoint(store, newer)
    assert attempted[-1] == "research-swing-checkpoint-v1"
    assert load_swing_checkpoint(store, identity) == old
    before_retry = files(store)
    monkeypatch.setattr(store.documents, "put", put)
    latest = save_swing_checkpoint(store, newer)
    assert len(files(store) - before_retry) == 1
    assert load_swing_checkpoint(store, latest) == newer


def test_corrupt_new_leaf_cannot_replace_or_poison_the_old_root(tmp_path):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 4)
    store = store_at(tmp_path / "documents")
    old = checkpoint(prefix(history, 128))
    old_id = save_swing_checkpoint(store, old)
    new_id = save_swing_checkpoint(store, checkpoint(prefix(history, 129)))
    root = SwingCheckpointRoot.model_validate_json(store.documents.get(new_id))
    document = root.bar_hashes.documents[-1]
    path = store.documents.root / document[:2] / f"{document}.json.gz"
    path.write_bytes(b"broken")
    with pytest.raises(ValueError, match="missing_or_corrupt"):
        load_swing_checkpoint(store, new_id)
    assert load_swing_checkpoint(store, old_id) == old


@pytest.mark.parametrize("mutation", ["market", "degree", "order"])
def test_hash_valid_but_wrong_scope_or_reordered_leaves_are_rejected(tmp_path, mutation):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 4)
    store = store_at(tmp_path / "documents")
    identity = save_swing_checkpoint(store, checkpoint(prefix(history, 129)))
    root = json.loads(store.documents.get(identity))
    if mutation == "market":
        root["context"]["series"]["product"] = "SWAP"
    elif mutation == "degree":
        root["layers"][0]["anchors"] = root["layers"][1]["anchors"]
    else:
        root["bar_hashes"]["documents"] = list(reversed(root["bar_hashes"]["documents"]))
    forged = store.documents.put(json.dumps(root).encode())
    with pytest.raises(ValueError, match="leaf_identity_invalid"):
        load_swing_checkpoint(store, forged)
    assert load_swing_checkpoint(store, identity).context.frame_id == root["context"]["frame_id"]


def test_semantic_validation_precedes_all_writes(tmp_path):
    history = swing_history()
    state = checkpoint(prefix(history, 70))
    data = state.model_dump(mode="json")
    data["atr"] = data["buffer"][-1]["atr"] = str(Decimal(data["atr"]) + 1)
    forged = SwingRestartState.model_validate(data)
    store = store_at(tmp_path / "documents")
    with pytest.raises(ValueError, match="atr_recurrence"):
        save_swing_checkpoint(store, forged)
    assert not store.documents.root.exists()


def test_read_write_and_archive_budgets_fail_explicitly_without_discarding_lkg(tmp_path):
    history = swing_history()
    store = store_at(tmp_path / "documents")
    state = checkpoint(prefix(history, 70))
    identity = save_swing_checkpoint(store, state)
    low_budget = SwingCheckpointStore(store.documents, max_restore_bytes=100)
    with pytest.raises(ValueError, match="restore_budget_exceeded"):
        load_swing_checkpoint(low_budget, identity)
    before = files(store)
    with pytest.raises(ValueError, match="restore_budget_exceeded"):
        save_swing_checkpoint(low_budget, checkpoint(prefix(history, 71)))
    assert files(store) == before
    quota = SwingCheckpointStore(
        ResearchDocumentStore(store.documents.root, max_storage_bytes=1, min_free_bytes=0)
    )
    with pytest.raises(ResearchArchiveError, match="quota_exceeded"):
        save_swing_checkpoint(quota, checkpoint(prefix(history, 71)))
    assert load_swing_checkpoint(store, identity) == state
