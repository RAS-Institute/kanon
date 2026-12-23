"""The stand-in for the embedding container in the stack test: the two routes Kanon and the health
check use, on the port of the real one. Vectors depend only on the words of a text, so texts that
share words are similar, as with `kanon.ai.testing.HashEmbedder`. Standard library only."""

import hashlib
import json
import math
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

DIMENSIONS: Final = 384


def vector(text: str) -> list[float]:
    values = [0.0] * DIMENSIONS
    # The empty word stands in every text, so that no vector is zero.
    for word in ["", *re.findall(r"\w+", text.lower())]:
        digest = hashlib.sha256(word.encode()).digest()
        values[int.from_bytes(digest[:4], "big") % DIMENSIONS] += 1.0
    norm = math.hypot(*values)
    return [value / norm for value in values]


class FakeModel(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._answer({} if self.path == "/health" else None)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        data = [
            {"object": "embedding", "index": index, "embedding": vector(text)}
            for index, text in enumerate(body["input"])
        ]
        reply = {"object": "list", "model": body["model"], "data": data}
        self._answer(reply if self.path == "/v1/embeddings" else None)

    def _answer(self, reply: object) -> None:
        content = json.dumps(reply).encode()
        self.send_response(HTTPStatus.NOT_FOUND if reply is None else HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), FakeModel).serve_forever()  # noqa: S104 -- reached from its container network only
