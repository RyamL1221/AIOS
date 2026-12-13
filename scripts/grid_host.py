"""The machine and the local model server under the full grid's driver
(docs/FULL_GRID.md, "Build order", items 7 and 8; part 5; known issues 62
and 63). Standard library only.

``Host`` answers whether a cell may start and whether it may go on; what
it finds is recorded with the cell. The battery, the lid and the app's
own model server are the laptop's, looked at in local mode only.
``parse_log`` reads the part of Ollama's own log a cell wrote: which
models were loaded and with what batch, the requests served, and how many
prompts were restored whole from the prompt cache.
"""
import importlib.util
import json
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
CEREBRUM = ROOT.parent / "Cerebrum"
# The laptop's shared server. A cell has one of its own; this one is only
# looked at: a model loaded there is another program's on the same GPU.
SHARED = "http://localhost:11434"
LIBRARY = Path("manifests") / "registry.ollama.ai" / "library"
MIN_FREE_GB = 20.0
CHAT_CONTEXT = 16384  # llms.context_window
# Ollama picks the batch from the memory free at the load: 512 or 1,024
# for one model within minutes. Asked for at the load, it stays, and the
# kernel's calls, which name none, do not reload the runner.
CHAT_BATCH = 512

_START = re.compile(r'msg="starting llama-server" cmd="(.*?)"\s*$')
_REQUEST = re.compile(r'^\[GIN\] .*?\| (\d{3}) \|.*(GET|POST)\s+"([^"]+)"')
_PROMPT = re.compile(r"new prompt, n_ctx_slot = (\d+),.*"
                     r"task\.n_tokens = (\d+)")
_CACHED = re.compile(r"cached n_tokens = (\d+), memory_seq_rm")
# A prompt restored whole leaves its last token to evaluate again (3,506
# of the 17,917 chat prompts in this laptop's log to 2026-12-12).
RESTORE_SLACK = 1


def load_machine(path: Optional[Path] = None):
    """Cerebrum's ``machine`` module by path: the trial's record and the
    driver read the power source, the lid and the clocks alike."""
    path = path or (CEREBRUM / "benchmarks" / "shared_memory"
                    / "machine.py")
    spec = importlib.util.spec_from_file_location("grid_machine", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _flag(command: str, name: str) -> Optional[str]:
    words = command.split()
    return words[words.index(name) + 1] if name in words else None


def parse_log(text: str, models: Dict[str, str]) -> Dict[str, Any]:
    """What the server did over ``text``: ``loads`` (model, batch,
    context, load mode of each runner started), ``requests`` by route,
    ``evictions``, and of the chat prompts (``CHAT_CONTEXT``) how many
    were evaluated and how many of those ``restored`` whole. ``models``
    names a model by the first 12 hex digits of its blob."""
    loads, requests = [], {}
    evictions = prompts = restored = 0
    waiting: Optional[int] = None
    for line in text.splitlines():
        start = _START.search(line)
        if start:
            command = start.group(1)
            blob = re.search(r"sha256-([0-9a-f]{12})", command)
            key = blob.group(1) if blob else "?"
            loads.append({
                "model": models.get(key, f"unknown {key}"),
                "batch": _flag(command, "-b"),
                "context": _flag(command, "-c"),
                "load_mode": _flag(command, "--load-mode")})
            continue
        request = _REQUEST.match(line)
        if request:
            route = request.group(3).split("?")[0]
            requests[route] = requests.get(route, 0) + 1
            continue
        if "evicting" in line and "level=" in line:
            evictions += 1
        prompt = _PROMPT.search(line)
        if prompt:
            waiting = (int(prompt.group(2))
                       if int(prompt.group(1)) == CHAT_CONTEXT else None)
            prompts += waiting is not None
            continue
        cached = _CACHED.search(line)
        if cached and waiting is not None:
            restored += int(cached.group(1)) >= max(
                1, waiting - RESTORE_SLACK)
            waiting = None
    return {"loads": loads, "requests": requests, "evictions": evictions,
            "prompts": prompts, "restored": restored}


class Ollama:
    """A model server: its address, the file it logs to, and the
    directory of its models."""

    def __init__(self, url: str, log: Optional[Path] = None,
                 models: Path = Path("~/.ollama/models")):
        self.url, self.log = url, Path(log) if log else None
        self.manifests = Path(models).expanduser() / LIBRARY

    def _call(self, route: str, body: Optional[dict] = None,
              timeout: float = 300.0) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.url + route, data=data,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.loads(reply.read() or b"{}")

    def _ask(self, route: str, times: int = 6, pause: float = 5.0) -> dict:
        """``_call`` for a question worth repeating: a finished cell is
        not lost to one slow answer."""
        for turn in range(times):
            try:
                return self._call(route, timeout=10)
            except (OSError, ValueError):
                if turn == times - 1:
                    raise
                time.sleep(pause)

    def version(self) -> str:
        return self._ask("/api/version")["version"]

    def digests(self) -> Dict[str, str]:
        return {m["name"]: m["digest"] for m in
                self._ask("/api/tags")["models"]}

    def loaded(self) -> List[str]:
        return sorted(m["name"] for m in
                      self._call("/api/ps", timeout=10)["models"])

    def partly(self) -> List[str]:
        """The loaded models that are not wholly on the GPU."""
        return sorted(
            f"{m['name']} ({m.get('size_vram', 0)} of {m['size']} bytes)"
            for m in self._call("/api/ps", timeout=10)["models"]
            if m.get("size_vram", 0) < m["size"])

    def unload(self, name: str) -> None:
        """Stop the model's runner: its prompt cache goes with it."""
        route = "/api/embed" if "embed" in name else "/api/generate"
        self._call(route, {"model": name, "keep_alive": 0,
                           **({"input": ""} if "embed" in name else {})})

    def load(self, name: str) -> None:
        """Start the model's runner as the kernel's own calls do."""
        if "embed" in name:
            self._call("/api/embed", {"model": name, "input": "load",
                                      "options": {"num_ctx": 2048}})
        else:
            self._call("/api/generate", {
                "model": name, "stream": False,
                "options": {"num_ctx": CHAT_CONTEXT,
                            "num_batch": CHAT_BATCH}})

    def blobs(self) -> Dict[str, str]:
        """``{first 12 hex digits of the model's blob: its name}``."""
        out = {}
        for path in sorted(self.manifests.glob("*/*")):
            try:
                layers = json.loads(path.read_text())["layers"]
            except (OSError, ValueError, KeyError):
                continue
            for layer in layers:
                if layer.get("mediaType", "").endswith("image.model"):
                    out[layer["digest"].split(":")[1][:12]] = (
                        f"{path.parent.name}:{path.name}")
        return out

    def mark(self) -> int:
        """Where the log ends now."""
        return (self.log.stat().st_size if self.log and self.log.exists()
                else 0)

    def since(self, mark: int) -> Dict[str, Any]:
        """``parse_log`` of what was written after ``mark``. A log that
        is now shorter was rotated (the server restarted): said so."""
        size = self.mark()
        if size < mark:
            return {"rotated": True, **parse_log("", {})}
        with open(self.log, "rb") as handle:
            handle.seek(mark)
            text = handle.read(size - mark).decode(errors="replace")
        return {"rotated": False, **parse_log(text, self.blobs())}


class Host:
    """The machine a grid cell runs on. ``local`` is this laptop: its
    battery, its lid, and the app's model server beside the cell's own.
    ``where``: the directories that must not fill up."""

    def __init__(self, ollama: Ollama, local: bool, where: List[Path],
                 machine=None, shared: Optional[Ollama] = None,
                 disk=shutil.disk_usage):
        self.ollama, self.local, self.where = ollama, local, where
        self.machine = machine or load_machine()
        self.shared = shared or Ollama(SHARED)
        self._disk = disk

    def free_gb(self) -> float:
        return min(self._disk(path).free for path in self.where) / 1e9

    def look(self, allowed: List[str]) -> Tuple[List[str], List[str]]:
        """Why no cell may run now, or go on, as ``(known, unread)``: a
        disk nearly full, a model loaded that is not in ``allowed``
        (another client's), and on the laptop battery power, a closed lid
        or a model loaded in the shared server; and what could not be
        read this time. One slow answer is no reason to end a cell: the
        job asks again."""
        known, unread = [], []
        if self.local:
            power = self.machine.power_source()
            lid = self.machine.lid_closed()
            if power == "battery":
                known.append("on battery")
            elif power != "ac":
                unread.append("the power source cannot be read")
            if lid:
                known.append("the lid is closed")
            elif lid is None:
                unread.append("the lid cannot be read")
            try:
                theirs = self.shared.loaded()
            except (OSError, ValueError, KeyError) as e:
                theirs = []
                if not isinstance(getattr(e, "reason", e),
                                  ConnectionRefusedError):
                    unread.append("this machine's model server does not "
                                  f"answer ({e})")
            if theirs:
                known.append("another client uses this machine's model "
                             f"server: {', '.join(theirs)} loaded")
        if self.free_gb() < MIN_FREE_GB:
            known.append(f"{self.free_gb():.1f} GB free, under "
                         f"{MIN_FREE_GB:.0f}")
        try:
            other = [m for m in self.ollama.loaded() if m not in allowed]
        except (OSError, ValueError, KeyError) as e:
            unread.append(f"the model server does not answer ({e})")
        else:
            if other:
                known.append("another client uses the cell's model server: "
                             f"{', '.join(other)} loaded")
        return known, unread

    def server(self, models: List[str]) -> Dict[str, Any]:
        """The server's version and the models' digests."""
        digests = self.ollama.digests()
        return {"version": self.ollama.version(),
                "digests": {m: digests.get(m) for m in models}}

    def prepare(self, models: List[str]) -> Dict[str, Any]:
        """Empty the prompt cache and load the cell's models: every one
        loaded is stopped, then the cell's are started, the chat model
        last so that it is the one in memory. Returns the runners'
        settings."""
        for name in self.ollama.loaded():
            self.ollama.unload(name)
        mark = self.ollama.mark()
        for name in sorted(models, key=lambda m: "embed" not in m):
            self.ollama.load(name)
        loads = self.ollama.since(mark)["loads"]
        runners = {load["model"]: {k: load[k] for k in (
            "batch", "context", "load_mode")} for load in loads}
        missing = [m for m in models if m not in runners]
        if missing:
            raise RuntimeError(f"the model server's log shows no start of "
                               f"{', '.join(missing)}")
        partly = self.ollama.partly()
        if partly:
            raise RuntimeError("not wholly on the GPU: " + ", ".join(partly))
        return runners

    def after(self, mark: int, models: List[str],
              generations: Optional[int],
              runners: Dict[str, dict]) -> Dict[str, Any]:
        """What the server did during the cell, with ``problems``: a
        model the cell does not name, a restart, an eviction, a chat
        model that came back with another batch, or other than the
        kernel's number of chat requests (another client on the same
        model)."""
        seen = self.ollama.since(mark)
        found = []
        if seen["rotated"]:
            found.append("the model server restarted")
        other = sorted({load["model"] for load in seen["loads"]}
                       - set(models))
        if other:
            found.append(f"another client loaded {', '.join(other)}")
        for load in seen["loads"]:
            wanted = runners.get(load["model"], {}).get("batch")
            if load["model"] in models and load["batch"] != wanted:
                found.append(f"{load['model']} came back with batch "
                             f"{load['batch']}, not {wanted}")
        if seen["evictions"]:
            found.append(f"{seen['evictions']} evictions")
        chats = sum(seen["requests"].get(route, 0) for route in (
            "/api/generate", "/api/chat", "/v1/chat/completions"))
        if generations is not None and chats != generations:
            found.append(f"{chats} chat requests served, {generations} made "
                         "by the cell's kernel")
        return {**seen, "reloads": len(seen["loads"]), "problems": found}


class DryHost(Host):
    """CI's container: no battery, lid, GPU or Ollama log. The stub
    server's version and models are read; the rest is not checked, and
    says so."""

    def look(self, allowed: List[str]) -> Tuple[List[str], List[str]]:
        return [], []

    def prepare(self, models: List[str]) -> Dict[str, Any]:
        return {"not checked": "dry run"}

    def after(self, mark, models, generations, runners) -> Dict[str, Any]:
        return {"not checked": "dry run", "problems": []}
