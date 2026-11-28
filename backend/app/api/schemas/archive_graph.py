import json
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from hashlib import sha256

from app.domain.files import MAX_UPLOAD_BYTES
from app.domain.shared.errors import InvalidValue


def canonical_json(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _invalid(message: str) -> InvalidValue:
    return InvalidValue(message, field="file")


def _digest(content: bytes) -> str:
    return sha256(content).hexdigest()


class ArchiveGraph:
    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}
        self._size = 0
        self._node_sizes: dict[str, int] = {}
        self._content_sizes: dict[str, int] = {}

    def add(self, node: dict) -> str:
        encoded = canonical_json(node)
        key = _digest(encoded)
        if key not in self.objects:
            self._size += len(encoded)
            if self._size > MAX_UPLOAD_BYTES:
                raise InvalidValue(
                    "Архив превышает лимит обратной загрузки 16 МиБ", field="file_format"
                )
            self.objects[key] = node
            self._node_sizes[key] = len(encoded)
        return key

    def include(self, content: bytes, *, json_file: bool) -> str:
        if json_file:
            previous = self._canonical_archive(content)
            if previous is not None:
                root, graph = previous
                for node in graph.objects.values():
                    self.add(node)
                return root
        return self.add({"type": "blob", "content": b64encode(content).decode("ascii")})

    @staticmethod
    def _canonical_archive(content: bytes):
        try:
            document = json.loads(content)
            if not isinstance(document, dict) or document.get("version") != 3:
                return None
            root, graph = ArchiveGraph.parse(document)
            if graph.serialize(root) == content:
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
                encoded = canonical_json(node)
                actual = _digest(encoded)
            except (ValueError, RecursionError):
                raise _invalid("Некорректное содержимое объекта архива") from None
            if key != actual:
                raise _invalid("Контрольная сумма объекта не совпадает")
            graph._node_sizes[key] = len(encoded)
        graph.objects = objects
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
            if isinstance(node["state"], str) and isinstance(files, list):
                if all(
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

    def serialize(self, root: str) -> bytes:
        keys = self.reachable(root)
        content = canonical_json(
            {
                "version": 3,
                "root": root,
                "objects": {key: self.objects[key] for key in keys},
            }
        )
        if len(content) > MAX_UPLOAD_BYTES:
            raise InvalidValue(
                "Архив превышает лимит обратной загрузки 16 МиБ", field="file_format"
            )
        return content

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


def decode_archive_document(content: bytes) -> tuple[dict, ArchiveGraph | None]:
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
