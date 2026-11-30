import json
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from collections.abc import Iterator
from hashlib import sha256
from io import BytesIO

from app.domain.files import MAX_PROJECT_ARCHIVE_BYTES
from app.domain.shared.errors import InvalidValue

_CANONICAL_ENCODER = json.JSONEncoder(
    ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
)
_CHUNK_SIZE = 64 * 1024


def canonical_json(value) -> bytes:
    return _CANONICAL_ENCODER.encode(value).encode("utf-8")


def _node_chunks(node: dict) -> Iterator[bytes]:
    content = node.get("content")
    if set(node) == {"type", "content"} and node["type"] == "blob" and isinstance(content, str):
        yield b'{"content":"'
        for offset in range(0, len(content), _CHUNK_SIZE):
            yield canonical_json(content[offset : offset + _CHUNK_SIZE])[1:-1]
        yield b'","type":"blob"}'
        return
    for part in _CANONICAL_ENCODER.iterencode(node):
        yield part.encode("utf-8")


def _node_fingerprint(node: dict) -> tuple[str, int]:
    digest = sha256()
    size = 0
    for chunk in _node_chunks(node):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _invalid(message: str) -> InvalidValue:
    return InvalidValue(message, field="file")


class ArchiveGraph:
    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}
        self._node_sizes: dict[str, int] = {}
        self._content_sizes: dict[str, int] = {}
        self._serialized_size = len(canonical_json({"objects": {}, "root": "0" * 64, "version": 3}))

    def add(self, node: dict) -> str:
        key, size = _node_fingerprint(node)
        self._store_node(key, node, size)
        return key

    def _store_node(self, key: str, node: dict, size: int) -> None:
        if key in self.objects:
            return
        total = self._serialized_size + len(key) + 3 + size + bool(self.objects)
        _check_archive_size(total)
        self.objects[key] = node
        self._node_sizes[key] = size
        self._serialized_size = total

    def include(self, content: bytes, *, json_file: bool) -> str:
        if json_file:
            previous = self._canonical_archive(content)
            if previous is not None:
                root, graph = previous
                for node in graph.objects.values():
                    self.add(node)
                return root
        _check_archive_size(4 * ((len(content) + 2) // 3))
        return self.add({"type": "blob", "content": b64encode(content).decode("ascii")})

    @staticmethod
    def _canonical_archive(content: bytes):
        try:
            document = json.loads(content)
            if not isinstance(document, dict) or document.get("version") != 3:
                return None
            root, graph = ArchiveGraph.parse(document)
            if graph._matches_serialization(root, content):
                return root, graph
        except (ValueError, RecursionError, InvalidValue):
            return None
        return None

    @classmethod
    def parse(cls, document: dict) -> tuple[str, "ArchiveGraph"]:
        if set(document) != {"version", "root", "objects"} or document["version"] != 3:
            raise _invalid("Некорректная структура архива")
        objects = document["objects"]
        root = document["root"]
        if not isinstance(objects, dict) or not isinstance(root, str):
            raise _invalid("Некорректный манифест архива")
        graph = cls()
        for key, node in objects.items():
            graph._validate_node(node)
            try:
                actual, size = _node_fingerprint(node)
            except (ValueError, RecursionError):
                raise _invalid("Некорректное содержимое объекта архива") from None
            if key != actual:
                raise _invalid("Контрольная сумма объекта не совпадает")
            graph._store_node(key, node, size)
        graph._node(root, "manifest")
        if graph.reachable(root) != set(objects):
            raise _invalid("Архив содержит несвязанные объекты")
        return root, graph

    @staticmethod
    def _validate_node(node) -> None:
        if not isinstance(node, dict):
            raise _invalid("Некорректный объект архива")
        kind = node.get("type")
        if kind == "blob" and set(node) == {"type", "content"}:
            if isinstance(node["content"], str):
                try:
                    b64decode(node["content"], validate=True)
                    return
                except (ValueError, Base64Error):
                    pass
        elif kind == "state" and set(node) == {"type", "data"}:
            data = node["data"]
            if isinstance(data, dict) and data.get("version") == 2 and "files" not in data:
                return
        elif kind == "manifest" and set(node) == {"type", "state", "files"}:
            files = node["files"]
            if isinstance(node["state"], str) and isinstance(files, list) and all(
                isinstance(file, dict)
                and isinstance(file.get("object_id"), str)
                and "content" not in file
                for file in files
            ):
                return
        raise _invalid("Некорректная структура объекта архива")

    def _node(self, key: str, *kinds: str) -> dict:
        node = self.objects.get(key)
        if node is None or node["type"] not in kinds:
            raise _invalid("Отсутствует связанный объект архива")
        return node

    def _dependencies(self, key: str) -> list[str]:
        node = self._node(key, "blob", "state", "manifest")
        if node["type"] != "manifest":
            return []
        state = node["state"]
        self._node(state, "state")
        files = [file["object_id"] for file in node["files"]]
        for file in files:
            self._node(file, "blob", "manifest")
        return [state, *files]

    def reachable(self, root: str) -> set[str]:
        visited: set[str] = set()
        active: set[str] = set()
        stack = [(root, False)]
        while stack:
            key, leaving = stack.pop()
            if leaving:
                active.remove(key)
                visited.add(key)
            elif key in active:
                raise _invalid("Циклическая ссылка в архиве")
            elif key not in visited:
                active.add(key)
                stack.append((key, True))
                stack.extend((child, False) for child in self._dependencies(key))
        return visited

    def iter_serialized(self, root: str) -> Iterator[bytes]:
        keys = sorted(self.reachable(root))
        yield b'{"objects":{'
        for index, key in enumerate(keys):
            if index:
                yield b","
            yield canonical_json(key)
            yield b":"
            yield from _node_chunks(self.objects[key])
        yield b'},"root":'
        yield canonical_json(root)
        yield b',"version":3}'

    def serialize(self, root: str) -> bytes:
        with BytesIO() as output:
            for chunk in self.iter_serialized(root):
                _check_archive_size(output.tell() + len(chunk))
                output.write(chunk)
            return output.getvalue()

    def _matches_serialization(self, root: str, content: bytes) -> bool:
        original = memoryview(content)
        offset = 0
        for chunk in self.iter_serialized(root):
            end = offset + len(chunk)
            if original[offset:end] != chunk:
                return False
            offset = end
        return offset == len(content)

    def content_size(self, key: str) -> int:
        if key not in self._content_sizes:
            node = self._node(key, "blob", "manifest")
            if node["type"] == "blob":
                size = len(b64decode(node["content"], validate=True))
            else:
                keys = self.reachable(key)
                empty = canonical_json({"version": 3, "root": key, "objects": {}})
                size = len(empty) + sum(len(k) + 3 + self._node_sizes[k] for k in keys)
                size += len(keys) - 1
            self._content_sizes[key] = size
        return self._content_sizes[key]

    def materialize(self, key: str) -> bytes:
        node = self._node(key, "blob", "manifest")
        if node["type"] == "manifest":
            return self.serialize(key)
        return b64decode(node["content"], validate=True)

    def unpack(self, root: str) -> dict:
        manifest = self._node(root, "manifest")
        state = self._node(manifest["state"], "state")["data"]
        files = []
        for file in manifest["files"]:
            metadata = {name: value for name, value in file.items() if name != "object_id"}
            files.append(dict(metadata, content=file["object_id"]))
        return dict(state, files=files)


def _check_archive_size(size: int) -> None:
    if size > MAX_PROJECT_ARCHIVE_BYTES:
        raise _invalid("Размер архива проекта превышает 64 МиБ")


def decode_archive_document(content: bytes) -> tuple[dict, ArchiveGraph | None]:
    _check_archive_size(len(content))
    try:
        document = json.loads(content)
    except (ValueError, RecursionError):
        raise _invalid("Некорректный JSON архива") from None
    if not isinstance(document, dict):
        raise _invalid("Ожидается объект архива")
    if document.get("version") != 3:
        return document, None
    root, graph = ArchiveGraph.parse(document)
    return graph.unpack(root), graph
