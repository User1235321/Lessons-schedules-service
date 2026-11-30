import json
from hashlib import sha256

import pytest

from app.api.schemas import archive_graph
from app.api.schemas.archive_graph import ArchiveGraph, canonical_json, decode_archive_document
from app.domain.shared.errors import InvalidValue


def build_archive(graph, state, files):
    root = graph.add({"type": "manifest", "state": state, "files": files})
    return graph.serialize(root)


def test_archive_reconstructs_canonical_bytes_and_shares_blobs():
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": {"version": 2, "project": {"name": "Ёж"}}})
    content = b"\x00\x01\xff"
    blob = graph.include(content, json_file=False)
    assert graph.include(content, json_file=False) == blob
    first = build_archive(graph, state, [{"object_id": blob}])
    second_graph = ArchiveGraph()
    first_ref = second_graph.include(first, json_file=True)
    state_ref = second_graph.add(
        {"type": "state", "data": {"version": 2, "project": {"name": "Ёж"}}}
    )
    assert state_ref == state
    second = build_archive(
        second_graph, state, [{"object_id": first_ref}, {"object_id": blob}]
    )
    document, restored = decode_archive_document(second)
    assert restored is not None
    assert [restored.materialize(file["content"]) for file in document["files"]] == [first, content]
    for file in document["files"]:
        key = file["content"]
        assert restored.content_size(key) == len(restored.materialize(key))
    assert len(json.loads(second)["objects"]) == 4


def test_noncanonical_and_legacy_archives_are_preserved_verbatim():
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": {"version": 2}})
    original = build_archive(graph, state, [])
    noncanonical = json.dumps(json.loads(original), indent=2).encode()
    legacy = b'{ "version": 2, "files": [] }'
    for content in (noncanonical, legacy):
        ref = graph.include(content, json_file=True)
        assert graph.objects[ref]["type"] == "blob"
        assert graph.materialize(ref) == content


def test_archive_rejects_missing_objects_even_with_valid_manifest_hash():
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": {"version": 2}})
    original = build_archive(graph, state, [])
    document = json.loads(original)
    node = document["objects"].pop(document["root"])
    node["files"] = [{"object_id": "missing"}]
    key = sha256(canonical_json(node)).hexdigest()
    document["root"] = key
    document["objects"][key] = node
    with pytest.raises(InvalidValue, match="Отсутствует связанный объект"):
        decode_archive_document(canonical_json(document))


def test_archive_graph_detects_cycles_without_recursive_traversal():
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": {"version": 2}})
    graph.objects["a"] = {"type": "manifest", "state": state, "files": [{"object_id": "b"}]}
    graph.objects["b"] = {"type": "manifest", "state": state, "files": [{"object_id": "a"}]}
    with pytest.raises(InvalidValue, match="Циклическая ссылка"):
        graph.reachable("a")


def test_archive_serialization_preserves_canonical_bytes_across_chunks():
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": {"version": 2, "name": 'Ёж "\\\n'}})
    original = bytes(range(256)) * 1024
    blob = graph.include(original, json_file=False)
    root = graph.add({"type": "manifest", "state": state, "files": [{"object_id": blob}]})
    chunks = list(graph.iter_serialized(root))
    expected = canonical_json({"version": 3, "root": root, "objects": graph.objects})
    assert b"".join(chunks) == graph.serialize(root) == expected
    assert max(map(len, chunks)) <= 64 * 1024
    document, restored = decode_archive_document(expected)
    assert restored.materialize(document["files"][0]["content"]) == original


def test_archive_budget_counts_unique_nodes_and_serialization_overhead(monkeypatch):
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": {"version": 2}})
    blob = graph.include(b"abc", json_file=False)
    root = graph.add({"type": "manifest", "state": state, "files": [{"object_id": blob}]})
    content = graph.serialize(root)
    monkeypatch.setattr(archive_graph, "MAX_PROJECT_ARCHIVE_BYTES", len(content))
    assert graph.include(b"abc", json_file=False) == blob
    assert graph.serialize(root) == content
    decode_archive_document(content)
    with pytest.raises(InvalidValue, match="Размер архива"):
        graph.include(b"another", json_file=False)
    monkeypatch.setattr(archive_graph, "MAX_PROJECT_ARCHIVE_BYTES", len(content) - 1)
    with pytest.raises(InvalidValue, match="Размер архива"):
        graph.serialize(root)
    with pytest.raises(InvalidValue, match="Размер архива"):
        decode_archive_document(content)


def test_archive_budget_rejects_graph_before_retaining_large_node(monkeypatch):
    monkeypatch.setattr(archive_graph, "MAX_PROJECT_ARCHIVE_BYTES", 256)
    graph = ArchiveGraph()
    with pytest.raises(InvalidValue, match="Размер архива"):
        graph.include(b"a" * 256, json_file=False)
    assert graph.objects == {}
