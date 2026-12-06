"""A local model server for CI (docs/CI.md): Ollama's HTTP API, and the
OpenAI-compatible chat and embedding routes, answered offline and
deterministically (``tests/ci/scripted.py``). Standard library only.

Every backend's real code reaches it unchanged: the pinned embedder
(``memory.embedding``, Ollama at localhost:11434), the kernel's
assistant (LiteLLM ``ollama/...``), and ``memory.backend_llm`` with the
``ollama`` provider (Mem0's, Graphiti's and A-MEM's LLM). On a runner
with no Ollama it listens on Ollama's own port:

    python -m tests.ci.stub_server --port 11434 --log stub.jsonl &

``--log`` appends one JSON line per request (route, model, and the kind
of reply: embed, graphiti:<model>, amem, mem0, assistant), so a job can
show its backend's calls reached the stub. ``serve()`` starts one in a
thread, for tests.

Routes: GET /, /api/version, /api/tags, /v1/models; POST /api/show,
/api/embed, /api/embeddings, /api/generate, /api/chat, /api/pull,
/v1/chat/completions, /v1/embeddings. ``/api/tags`` lists
``nomic-embed-text:latest`` and ``qwen2.5:7b`` (``--model`` adds more),
each with a digest derived from its name.
"""
import argparse
import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

from tests.ci import scripted

VERSION = "0.0.0-stub"
DEFAULT_MODELS = ("nomic-embed-text:latest", "qwen2.5:7b")
_SECTION = re.compile(r"^### (User|System|Assistant):\n", re.MULTILINE)


def digest(name: str) -> str:
    return hashlib.sha256(f"stub:{name}".encode()).hexdigest()


def _tokens(text: str) -> int:
    return max(1, len(str(text).split()))


def generate_messages(body: Dict[str, Any]) -> List[Dict[str, str]]:
    """The messages LiteLLM flattened into ``/api/generate``'s prompt
    (``### User:`` / ``### System:`` / ``### Assistant:`` sections), with
    a separate ``system`` field first."""
    messages = []
    if body.get("system"):
        messages.append({"role": "system", "content": body["system"]})
    prompt = str(body.get("prompt") or "")
    parts = _SECTION.split(prompt)
    if len(parts) == 1:
        messages.append({"role": "user", "content": prompt})
        return messages
    for role, content in zip(parts[1::2], parts[2::2]):
        messages.append({"role": role.lower(),
                         "content": content.rstrip("\n")})
    return messages


def kind_of(messages: List[Dict[str, Any]], fmt: Any) -> str:
    prompt = "\n".join(str(m.get("content") or "") for m in messages)
    title = fmt.get("title") if isinstance(fmt, dict) else None
    if title in scripted.GRAPHITI_MODELS:
        return f"graphiti:{title}"
    if scripted.AMEM_ANALYSIS in prompt or scripted.AMEM_EVOLUTION in prompt:
        return "amem"
    if scripted.MEM0_EXTRACTION in prompt:
        return "mem0"
    return "assistant"


class StubServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, models=DEFAULT_MODELS, log=None):
        super().__init__(address, Handler)
        self.models = list(models)
        self.log_path = log
        self.lock = threading.Lock()
        self.requests: List[Dict[str, Any]] = []

    def record(self, entry: Dict[str, Any]) -> None:
        with self.lock:
            self.requests.append(entry)
            if self.log_path:
                with open(self.log_path, "a") as handle:
                    handle.write(json.dumps(entry) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: StubServer

    def log_message(self, *args):  # quiet: the request log is --log
        pass

    # ---- plumbing ----
    def _send(self, status: int, payload: Any,
              content_type: str = "application/json") -> None:
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
        elif isinstance(payload, str):
            data = payload.encode()
        else:
            data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> Optional[Dict[str, Any]]:
        """The JSON body, or None for one the stub cannot read (no
        Content-Length, as with chunked encoding; or not JSON)."""
        if self.headers.get("Content-Length") is None:
            return None
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    def _known(self, model: str) -> bool:
        """Whether /api/tags lists ``model`` (``:latest`` implied)."""
        names = set(self.server.models)
        return model in names or f"{model}:latest" in names

    def _model_entry(self, name: str) -> Dict[str, Any]:
        family = name.split(":")[0]
        return {"name": name, "model": name, "digest": digest(name),
                "size": 1, "modified_at": "2026-12-06T00:00:00Z",
                "details": {"family": family, "format": "stub",
                            "parameter_size": "0B",
                            "quantization_level": "none"}}

    # ---- routes ----
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        self.server.record({"route": f"GET {path or '/'}"})
        if path == "":
            return self._send(200, "Ollama is running", "text/plain")
        if path == "/api/version":
            return self._send(200, {"version": VERSION})
        if path == "/api/tags":
            return self._send(200, {"models": [
                self._model_entry(m) for m in self.server.models]})
        if path == "/v1/models":
            return self._send(200, {"object": "list", "data": [
                {"id": m, "object": "model", "owned_by": "stub"}
                for m in self.server.models]})
        return self._send(404, {"error": f"no route GET {path}"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        body = self._body()
        if body is None:
            self.server.record({"route": f"POST {path}",
                                "error": "unreadable body"})
            self.close_connection = True
            return self._send(400, {"error": "a JSON object body with "
                                             "Content-Length is required"})
        # LiteLLM asks for a model's details at <api_base>/api/show with
        # the route it called appended to its base: /api/generate/api/show.
        for prefix in ("/api/", "/v1/"):
            if prefix in path:
                path = path[path.rindex(prefix):]
                break
        model = body.get("model", "")
        routes = {
            "/api/show": self._show, "/api/pull": self._pull,
            "/api/embed": self._embed, "/api/embeddings": self._embeddings,
            "/api/generate": self._generate, "/api/chat": self._chat,
            "/v1/chat/completions": self._openai_chat,
            "/v1/embeddings": self._openai_embeddings,
        }
        handler = routes.get(path)
        if handler is None:
            self.server.record({"route": f"POST {path}", "model": model})
            return self._send(404, {"error": f"no route POST {path}"})
        # A model Ollama has not pulled is a 404 there too: a misrouted
        # model name fails here instead of being answered.
        if (path in ("/api/embed", "/api/embeddings", "/api/generate",
                     "/api/chat") and not self._known(model)):
            self.server.record({"route": path, "model": model,
                                "error": "unknown model"})
            return self._send(404, {"error": f"model '{model}' not found"})
        try:
            return handler(path, body, model)
        except Exception as error:  # a bug in the stub: answer it
            self.server.record({"route": path, "model": model,
                                "error": repr(error)[:200]})
            return self._send(500, {"error": repr(error)[:200]})

    def _show(self, path, body, model):
        name = body.get("model") or body.get("name") or ""
        self.server.record({"route": path, "model": name})
        # A chat model's template names its tools, as Qwen 2.5's does:
        # LiteLLM reads it for supports_function_calling, which Mem0's
        # LiteLLM LLM requires (mem0/llms/litellm.py).
        template = ("{{ .Prompt }}" if name.startswith("nomic-embed")
                    else "{{- if .Tools }}tools{{ end }}{{ .Prompt }}")
        return self._send(200, {
            "modelfile": "", "parameters": "", "template": template,
            "details": self._model_entry(name)["details"],
            "model_info": {"general.architecture": "stub",
                           "stub.context_length": 32768,
                           "stub.embedding_length": scripted.DIMENSION},
            "capabilities": ["completion", "embedding"]})

    def _pull(self, path, body, model):
        self.server.record({"route": path, "model": model})
        return self._send(200, {"status": "success"})

    def _embed(self, path, body, model):
        inputs = body.get("input", "")
        texts = [inputs] if isinstance(inputs, str) else list(inputs)
        self.server.record({"route": path, "model": model,
                            "kind": "embed", "n": len(texts)})
        return self._send(200, {
            "model": model,
            "embeddings": [scripted.embed(t) for t in texts],
            "prompt_eval_count": sum(_tokens(t) for t in texts)})

    def _embeddings(self, path, body, model):
        self.server.record({"route": path, "model": model, "kind": "embed",
                            "n": 1})
        return self._send(200, {
            "embedding": scripted.embed(body.get("prompt", ""))})

    def _answer(self, path, model, messages, fmt) -> Tuple[str, int, int]:
        text = scripted.reply(messages, fmt)
        self.server.record({"route": path, "model": model,
                            "kind": kind_of(messages, fmt)})
        prompt_tokens = sum(_tokens(m.get("content") or "")
                            for m in messages)
        return text, prompt_tokens, _tokens(text)

    def _ollama_reply(self, body, final: Dict[str, Any], chunk: Dict):
        if body.get("stream", True):  # Ollama streams unless told not to
            lines = [json.dumps(chunk), json.dumps(final)]
            return self._send(200, "\n".join(lines) + "\n",
                              "application/x-ndjson")
        return self._send(200, final)

    def _generate(self, path, body, model):
        messages = generate_messages(body)
        text, n_in, n_out = self._answer(path, model, messages,
                                         body.get("format"))
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        common = {"model": model, "created_at": stamp}
        final = {**common, "response": text, "done": True,
                 "done_reason": "stop", "context": [],
                 "prompt_eval_count": n_in, "eval_count": n_out,
                 "total_duration": 1, "load_duration": 1,
                 "prompt_eval_duration": 1, "eval_duration": 1}
        chunk = {**common, "response": text, "done": False}
        final_streamed = {**final, "response": ""}
        if body.get("stream", True):
            return self._ollama_reply(body, final_streamed, chunk)
        return self._send(200, final)

    def _chat(self, path, body, model):
        messages = [m for m in body.get("messages") or []
                    if isinstance(m, dict)]
        text, n_in, n_out = self._answer(path, model, messages,
                                         body.get("format"))
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        common = {"model": model, "created_at": stamp}
        message = {"role": "assistant", "content": text}
        final = {**common, "message": message, "done": True,
                 "done_reason": "stop", "prompt_eval_count": n_in,
                 "eval_count": n_out, "total_duration": 1,
                 "load_duration": 1, "prompt_eval_duration": 1,
                 "eval_duration": 1}
        if body.get("stream", True):
            chunk = {**common, "message": message, "done": False}
            streamed = {**final,
                        "message": {"role": "assistant", "content": ""}}
            return self._ollama_reply(body, streamed, chunk)
        return self._send(200, final)

    def _openai_chat(self, path, body, model):
        messages = [m for m in body.get("messages") or []
                    if isinstance(m, dict)]
        response_format = body.get("response_format") or {}
        fmt: Optional[Any] = None
        if response_format.get("type") == "json_schema":
            schema = (response_format.get("json_schema") or {})
            fmt = dict(schema.get("schema") or {})
            fmt.setdefault("title", schema.get("name"))
        elif response_format.get("type") == "json_object":
            fmt = "json"
        text, n_in, n_out = self._answer(path, model, messages, fmt)
        return self._send(200, {
            "id": "chatcmpl-stub", "object": "chat.completion",
            "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": text}}],
            "usage": {"prompt_tokens": n_in, "completion_tokens": n_out,
                      "total_tokens": n_in + n_out}})

    def _openai_embeddings(self, path, body, model):
        inputs = body.get("input", "")
        texts = [inputs] if isinstance(inputs, str) else list(inputs)
        self.server.record({"route": path, "model": model,
                            "kind": "embed", "n": len(texts)})
        n = sum(_tokens(t) for t in texts)
        return self._send(200, {
            "object": "list", "model": model,
            "data": [{"object": "embedding", "index": i,
                      "embedding": scripted.embed(t)}
                     for i, t in enumerate(texts)],
            "usage": {"prompt_tokens": n, "total_tokens": n}})


def serve(port: int = 0, host: str = "127.0.0.1", models=DEFAULT_MODELS,
          log: Optional[str] = None) -> StubServer:
    """A stub server in a daemon thread; ``server.server_address[1]``
    is its port. Stop it with ``server.shutdown()``."""
    server = StubServer((host, port), models=models, log=log)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--model", action="append", default=[],
                        help="another model name for /api/tags")
    parser.add_argument("--log", help="append one JSON line per request")
    args = parser.parse_args(argv)
    server = StubServer((args.host, args.port),
                        models=list(DEFAULT_MODELS) + args.model,
                        log=args.log)
    print(f"stub model server on {args.host}:{server.server_address[1]}",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
