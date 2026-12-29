from __future__ import annotations

import base64
import hashlib
import json
import os
import tarfile
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

from pheasant.evaluation.public.sets import fetch

FILES = ("model.onnx", "tokenizer.json")


class MissingExtra(RuntimeError): ...


class SmallModel:
    def __init__(self, spec: dict[str, Any], cache: Path) -> None:
        try:
            import onnxruntime
            from tokenizers import Tokenizer
        except ImportError as error:
            raise MissingExtra(
                "The free vector model needs the benchmark extra: pip install -e '.[benchmark]'"
            ) from error
        self.dimensions = int(spec["dimensions"])
        folder = cache / "vector-model"
        self._unpack(spec, folder)
        self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self._tokenizer.enable_truncation(int(spec["max_tokens"]))
        self._tokenizer.enable_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = os.cpu_count() or 1
        self._session = onnxruntime.InferenceSession(
            str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._store = folder / f"known-{spec['archive']['sha256'][:12]}.npz"
        self._known: dict[str, np.ndarray] = {}
        self._used: set[str] = set()
        self._lock = threading.Lock()
        self.computed = 0
        self._read_store()

    @staticmethod
    def _unpack(spec: dict[str, Any], folder: Path) -> None:
        archive = fetch(spec["archive"]["url"], spec["archive"]["sha256"], folder / "onnx.tar.gz")
        if all((folder / name).is_file() for name in FILES):
            return
        with tarfile.open(archive, mode="r:gz") as opened:
            for name in FILES:
                handle = opened.extractfile(f"onnx/{name}")
                if handle is None:
                    raise ValueError(f"{name} is missing from the model archive")
                (folder / name).write_bytes(handle.read())

    def _read_store(self) -> None:
        if not self._store.is_file():
            return
        with np.load(self._store, allow_pickle=False) as saved:
            self._known = dict(zip(saved["keys"].tolist(), saved["vectors"], strict=True))

    def save(self) -> None:
        keys = sorted(self._used)
        if not keys or set(keys) == set(self._known) and not self.computed:
            return
        partial = self._store.with_name("partial.npz")
        np.savez(partial, keys=np.array(keys), vectors=np.stack([self._known[k] for k in keys]))
        partial.replace(self._store)

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        keys = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in texts]
        with self._lock:
            missing = {
                key: text for key, text in zip(keys, texts, strict=True) if key not in self._known
            }
            if missing:
                self._known.update(zip(missing, self._compute(list(missing.values())), strict=True))
                self.computed += len(missing)
            self._used.update(keys)
            return np.stack([self._known[key] for key in keys])

    def _compute(self, texts: list[str], batch: int = 32) -> np.ndarray:
        order = np.argsort([len(text) for text in texts], kind="stable")
        out = np.zeros((len(texts), self.dimensions), np.float32)
        for start in range(0, len(texts), batch):
            rows = order[start : start + batch]
            encoded = self._tokenizer.encode_batch([texts[row] for row in rows])
            ids = np.array([one.ids for one in encoded], np.int64)
            mask = np.array([one.attention_mask for one in encoded], np.int64)
            hidden = self._session.run(
                None,
                {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)},
            )[0]
            pooled = (hidden * mask[..., None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
            out[rows] = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        return out


def _handler(model: Any) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            return

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            asked = body["input"]
            texts = asked if isinstance(asked, list) else [asked]
            found = model.embed(texts)
            packed = body.get("encoding_format") == "base64"
            tokens = sum(len(text) for text in texts) // 4
            payload = json.dumps(
                {
                    "object": "list",
                    "model": body.get("model"),
                    "data": [
                        {
                            "object": "embedding",
                            "index": number,
                            "embedding": base64.b64encode(row.tobytes()).decode()
                            if packed
                            else row.tolist(),
                        }
                        for number, row in enumerate(found)
                    ],
                    "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
                }
            ).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Handler


@contextmanager
def serving(model: Any) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(model))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
