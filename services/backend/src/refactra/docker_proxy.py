"""A Docker API proxy that lets the worker run only Refactra's sandbox containers.

Membership of the docker group is root on the host: any client can start a privileged container
that mounts /. The worker therefore talks to this proxy instead (DOCKER_HOST), which root runs
as its own service (deploy/refactra-docker-proxy.service). It reads every request, bodies
included, and forwards only what the worker's sandboxes need, written anew from the values it
checked, so that Docker never reads a request differently than this proxy did:

- reads: ping, version, info, inspecting images;
- inspecting, listing, starting, attaching to, waiting for, killing and removing containers that
  carry the labels of Refactra's sandboxes;
- creating containers shaped like the sandbox: read-only root, every capability dropped,
  no-new-privileges, a non-root user (over a Unix socket only 10001 or the caller itself),
  network none or the default bridge, the configured runtime (gVisor), memory, CPU and process
  caps, and no setting beyond those the sandboxes use; bind mounts only under the allowed roots;
- tagging the validation image as refactra-python-base:<hash>;
- the locked-wheels image build, with its exact Dockerfile, through the classic builder.

Everything else, such as exec, copying files, pulling images or BuildKit sessions, gets 403.

    python -m refactra.docker_proxy --listen unix:///run/refactra-docker/docker.sock \\
        --upstream unix:///var/run/docker.sock --group refactra \\
        --allow-root /var/lib/refactra --runtime runsc
"""

import argparse
import asyncio
import io
import json
import os
import re
import socket
import struct
import tarfile
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode

from refactra.python_dependency_cache import pinned_python_requirements

MAX_HEAD = 64 * 1024
MAX_BODY = 1024 * 1024
MAX_BUILD_BODY = 8 * 1024 * 1024
MAX_MEMORY = 2 * 1024**3
MAX_NANO_CPUS = 2_000_000_000
MAX_PIDS = 256
MAX_ULIMIT = 16 * 1024**3
CLIENT_CHECK_SECONDS = 0.5

_TARGET = re.compile(r"(/v[0-9]+\.[0-9]+)?(/[^?]*)(?:\?(.*))?")
_HEX = r"[0-9a-f]{64}"
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"
_IMAGES = re.compile(rf"refactra-backend:local|sha256:{_HEX}|refactra-python-validation:{_HEX}")
_BUILD_TAG = re.compile(rf"refactra-python-validation:{_HEX}")
_DOCKERFILE = re.compile(
    rf"FROM refactra-python-base:{_HEX}\n"
    rf"LABEL org\.refactra\.python-lock-cache={_HEX}\n"
    r"USER root\n"
    r"COPY requirements\.lock /tmp/refactra-requirements\.lock\n"
    r"RUN timeout 110 uv --no-config --no-cache pip install "
    r"--python /app/\.venv/bin/python --target /locked-deps --no-deps --only-binary :all: "
    r"--require-hashes --default-index https://pypi\.org/simple "
    r"-r /tmp/refactra-requirements\.lock & "
    # The limits on what an install may write (repository_validation._locked_python_dockerfile).
    r"while kill -0 \$! 2>/dev/null; do sleep 0\.2; "
    r'\[ "\$\(df -k --output=avail / \| tail -n 1\)" -gt 4194304 \] \|\| exit 91; '
    r'\[ "\$\(du -sck /locked-deps /tmp 2>/dev/null \| tail -n 1 \| cut -f 1\)" '
    r"-lt 1572864 \] \|\| exit 90; "
    r'\[ "\$\(du -sc --inodes /locked-deps /tmp 2>/dev/null \| tail -n 1 \| cut -f 1\)" '
    r"-lt 60000 \] \|\| exit 90; done; wait \$!\n"
    r"USER 10001:10001\n"
)
_SECURITY_OPTIONS = re.compile(r"no-new-privileges(?::true)?|seccomp=builtin")
_CONTAINER = re.compile(rf"/containers/({_NAME})(/[a-z]+)?")
_ID = r"[1-9][0-9]{0,9}"
_USER = re.compile(rf"{_ID}(?::{_ID})?")
_SANDBOX_USER = "10001:10001"
_TMPFS_OPTION = r"(?:rw|noexec|nosuid|nodev|size=[1-9][0-9]{0,9}[kmg]?)"
_TMPFS = re.compile(rf"{_TMPFS_OPTION}(?:,{_TMPFS_OPTION})*")
_FLAG = "0|1|true|false"
# What the worker does with one container, and the query parameters the docker command sends.
_CONTAINER_ACTIONS = {
    ("GET", "/json"): {},
    ("POST", "/start"): {},
    ("POST", "/attach"): dict.fromkeys(("stream", "stdin", "stdout", "stderr"), _FLAG),
    ("POST", "/wait"): {"condition": "not-running|next-exit|removed"},
    ("POST", "/kill"): {"signal": "[A-Z0-9]{1,16}"},
    ("POST", "/resize"): {"h": "[0-9]{1,5}", "w": "[0-9]{1,5}"},
    ("DELETE", None): {"force": _FLAG, "v": _FLAG},
}
_BUILD_QUERY = {
    "t": _BUILD_TAG.pattern,
    "version": "1",
    "dockerfile": "Dockerfile",
    "networkmode": "default",
    "rm": "1|true",
    "forcerm": "1|true",
}
# The only container settings that may carry a value, with the JSON type of each.
_CONFIG = {
    "Image": str, "User": str, "Labels": dict, "HostConfig": dict, "NetworkingConfig": dict,
    "Env": list, "Cmd": list, "Entrypoint": list, "WorkingDir": str,
    "AttachStdin": bool, "AttachStdout": bool, "AttachStderr": bool,
    "OpenStdin": bool, "StdinOnce": bool, "Tty": bool,
}  # fmt: skip
_HOST_CONFIG = {
    "CapDrop": list, "ReadonlyRootfs": bool, "SecurityOpt": list, "Runtime": str,
    "NetworkMode": str, "IpcMode": str, "CgroupnsMode": str,
    "Memory": int, "MemorySwap": int, "MemorySwappiness": int, "NanoCpus": int, "PidsLimit": int,
    "Mounts": list, "Tmpfs": dict, "Ulimits": list, "LogConfig": dict, "RestartPolicy": dict,
    "AutoRemove": bool, "Init": bool, "ConsoleSize": list,
}  # fmt: skip


class Denied(Exception):
    """The request is outside what the worker's sandboxes need."""


class ProtocolError(Exception):
    """The client sent HTTP this proxy does not accept."""


class ClientGone(Exception):
    """The client hung up before Docker had answered."""


@dataclass(frozen=True)
class Policy:
    allowed_roots: tuple[Path, ...]
    runtime: str | None = None


@dataclass
class Request:
    method: str
    target: str
    version: str
    headers: list[tuple[str, str]]
    body: bytes = b""
    # The calling process's user and group ID, known on a Unix socket.
    caller: tuple[int, int] | None = None
    prefix: str = field(init=False)
    path: str = field(init=False)
    query: dict[str, list[str]] = field(init=False)

    def __post_init__(self):
        match = _TARGET.fullmatch(self.target)
        if match is None:
            raise ProtocolError("The request target is malformed.")
        self.prefix = match[1] or ""
        self.path = unquote(match[2])
        self.query = parse_qs(match[3] or "", keep_blank_values=True)

    def checked_target(self) -> str:
        """The target for Docker, from the checked path and query."""
        query = urlencode(self.query, doseq=True)
        return f"{self.prefix}{self.path}{'?' + query if query else ''}"

    def header(self, name: str) -> str | None:
        name = name.lower()
        return next((value for key, value in self.headers if key.lower() == name), None)


def decide(request: Request, policy: Policy) -> None:
    """Raise Denied unless the worker's sandboxes need this request.

    Afterwards the request holds only checked values, which _forward writes out for Docker.
    """
    method, path = request.method, request.path
    body, request.body = request.body, b""
    if method in {"GET", "HEAD"} and path == "/_ping":
        return _keep_query(request, {})
    if method == "GET" and path in {"/version", "/info"}:
        return _keep_query(request, {})
    if method == "GET" and path == "/containers/json":
        return _keep_query(request, {"all": _FLAG, "filters": ".{1,4096}"})
    if method == "GET" and re.fullmatch(r"/images/[A-Za-z0-9/._:@-]{1,256}/json", path):
        if {"", ".", ".."} & set(path[1:].split("/")):
            raise Denied("The image name is malformed.")
        return _keep_query(request, {})
    if method == "POST" and path == "/containers/create":
        _keep_query(request, {"name": _NAME})
        request.body = check_create(body, request.caller, policy)
        return
    if (match := _CONTAINER.fullmatch(path)) and (method, match[2]) in _CONTAINER_ACTIONS:
        return _keep_query(request, _CONTAINER_ACTIONS[method, match[2]])
    if method == "POST" and re.fullmatch(rf"/images/sha256:{_HEX}/tag", path):
        # Newer docker commands send the repository's full name.
        repo = r"(?:docker\.io/library/)?refactra-python-base"
        return _keep_query(request, {"repo": repo, "tag": _HEX}, required={"repo", "tag"})
    if method == "POST" and path == "/build":
        _keep_query(request, _BUILD_QUERY, required={"t"})
        request.body = check_build(request, body)
        return
    raise Denied(f"{method} {path} is not needed by the worker.")


def _keep_query(request: Request, allowed: dict[str, str], required: set[str] = frozenset()):
    """Keep each query parameter that matches its pattern, once. Any other may only be empty."""
    kept = {}
    for name, values in request.query.items():
        if name in allowed and len(values) == 1 and re.fullmatch(allowed[name], values[0]):
            kept[name] = values
        elif not set(values) <= {"", "0", "false", "null", "[]", "{}"}:
            raise Denied(f"Query parameter {name} has a value the worker does not need.")
    if missing := required - kept.keys():
        raise Denied(f"Query parameter {min(missing)} is missing.")
    request.query = kept


def _unique(pairs: list[tuple[str, object]]) -> dict:
    """Refuse repeated names: Docker matches them in any letter case and uses the last one."""
    if len({name.casefold() for name, _ in pairs}) != len(pairs):
        raise ValueError
    return dict(pairs)


def _settings(value, known: dict[str, type], where: str) -> dict:
    """The settings of a JSON object that carry a value. Newer docker commands also send names
    this proxy does not know; those are left out while empty and refused otherwise."""
    if not isinstance(value, dict):
        raise Denied(f"{where} must be an object.")
    kept = {key: item for key, item in value.items() if item not in (None, "", 0, False, [], {})}
    for key, item in kept.items():
        if type(item) is not known.get(key):
            raise Denied(f"{where} {key!r} is not allowed for sandbox containers.")
    return kept


def check_create(body: bytes, caller: tuple[int, int] | None, policy: Policy) -> bytes:
    """Check the settings of a new container and return them as Docker should get them."""
    try:
        config = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise Denied("The container settings are not valid JSON.") from None
    config = _settings(config, _CONFIG, "Container setting")
    host = _settings(config.get("HostConfig", {}), _HOST_CONFIG, "HostConfig")
    config["HostConfig"] = host
    options = host.get("SecurityOpt", [])
    lists = [config.get(key, []) for key in ("Env", "Cmd", "Entrypoint")]
    if not all(isinstance(item, str) for items in [*lists, options] for item in items):
        raise Denied("Environment, command and security options must be lists of text.")
    if not _IMAGES.fullmatch(config.get("Image", "")):
        raise Denied("Only Refactra's sandbox images may run.")
    labels = config.get("Labels", {})
    if not is_sandbox(labels) or not all(
        key.startswith("org.refactra.") and isinstance(value, str) for key, value in labels.items()
    ):
        raise Denied("Sandbox containers must carry Refactra's sandbox labels and no others.")
    user = config.get("User", "")
    if not _USER.fullmatch(user) or any(int(number) >= 2**31 for number in user.split(":")):
        raise Denied("Sandbox containers must run as a non-root user, given by its number.")
    # Any other user could read or write that user's files in a mounted folder.
    if caller is not None and user not in {_SANDBOX_USER, f"{caller[0]}:{caller[1]}"}:
        raise Denied("Sandbox containers run as the sandbox user or as the worker itself.")
    if host.get("CapDrop") != ["ALL"]:
        raise Denied("Sandbox containers must drop every capability.")
    if "ReadonlyRootfs" not in host:
        raise Denied("Sandbox containers must have a read-only root filesystem.")
    if not all(_SECURITY_OPTIONS.fullmatch(item) for item in options) or not any(
        item.startswith("no-new-privileges") for item in options
    ):
        raise Denied("Sandbox containers need no-new-privileges and the default seccomp profile.")
    if host.get("NetworkMode", "none") not in {"default", "none", "bridge"}:
        raise Denied("Sandbox containers use no network or the default bridge.")
    if host.get("Runtime") != policy.runtime:
        raise Denied(f"Sandbox containers must use the {policy.runtime or 'default'} runtime.")
    for key in ("IpcMode", "CgroupnsMode"):
        if host.get(key, "private") != "private":
            raise Denied(f"{key} must stay private.")
    memory, cpus, pids = (host.get(key, 0) for key in ("Memory", "NanoCpus", "PidsLimit"))
    if not (0 < memory <= MAX_MEMORY and 0 < cpus <= MAX_NANO_CPUS and 0 < pids <= MAX_PIDS):
        raise Denied("Sandbox containers need memory, CPU and process limits within the caps.")
    if not memory <= host.get("MemorySwap", memory) <= 2 * memory:
        raise Denied("Sandbox containers need a swap limit close to their memory limit.")
    if host.pop("MemorySwappiness", -1) != -1:  # What the docker command sends when it is unset.
        raise Denied("MemorySwappiness is not allowed for sandbox containers.")
    host["LogConfig"] = _settings(host.get("LogConfig", {}), {"Type": str}, "LogConfig")
    if host["LogConfig"].get("Type", "none") != "none":
        raise Denied("Sandbox containers keep no log of their own.")
    restart = _settings(host.pop("RestartPolicy", {}), {"Name": str}, "RestartPolicy")
    if restart.get("Name", "no") != "no":
        raise Denied("Sandbox containers never restart.")
    if any(type(size) is not int for size in host.pop("ConsoleSize", [])):
        raise Denied("ConsoleSize must hold numbers.")
    networks = config.pop("NetworkingConfig", {})
    networks = _settings(networks, {"EndpointsConfig": dict}, "NetworkingConfig")
    for name, endpoint in networks.get("EndpointsConfig", {}).items():
        if name not in {"default", "none", "bridge"} or _settings(endpoint or {}, {}, "Endpoint"):
            raise Denied("Sandbox containers join no other network.")
    for path, options in host.get("Tmpfs", {}).items():
        if path != "/tmp" or not isinstance(options, str) or not _TMPFS.fullmatch(options):
            raise Denied("Sandbox containers have one temporary folder, /tmp.")
    host["Ulimits"] = [_checked_ulimit(limit) for limit in host.get("Ulimits", [])]
    host["Mounts"] = [_checked_mount(mount, policy) for mount in host.get("Mounts", [])]
    return json.dumps(config).encode()


def is_sandbox(labels) -> bool:
    """Whether these are the labels the worker gives its check, Git and archive containers."""
    return isinstance(labels, dict) and (
        labels.get("org.refactra.validation") == "1"
        or labels.get("org.refactra.role") in ("git", "archive-reader")
    )


def _checked_ulimit(limit) -> dict:
    limit = _settings(limit, {"Name": str, "Soft": int, "Hard": int}, "Ulimit")
    soft, hard = limit.get("Soft", 0), limit.get("Hard", 0)
    lowest = 0 if limit.get("Name") == "core" else 1  # No core files at all is a usual choice.
    if (
        limit.get("Name") not in {"core", "fsize", "nofile", "nproc"}
        or not lowest <= soft <= hard <= MAX_ULIMIT
    ):
        raise Denied("This ulimit is not allowed for sandbox containers.")
    return limit


def _checked_mount(mount, policy: Policy) -> dict:
    kinds = {"Type": str, "Source": str, "Target": str, "ReadOnly": bool}
    mount = _settings(mount, kinds, "Mount setting")
    source = _under_allowed_root(mount.get("Source"), policy)
    if mount.get("Type") != "bind" or source is None:
        raise Denied("Only bind mounts under the worker's own folders are allowed.")
    return {**mount, "Source": source}


def _under_allowed_root(source, policy: Policy) -> str | None:
    """The real path of a folder the worker may mount, or None."""
    if not isinstance(source, str) or not source.isprintable() or not os.path.isabs(source):
        return None
    real = Path(os.path.realpath(source))
    allowed = any(real == root or root in real.parents for root in policy.allowed_roots)
    return str(real) if allowed else None


def check_build(request: Request, body: bytes) -> bytes:
    """Check the build's two files and return a new archive of just them."""
    if request.header("content-encoding"):
        raise Denied("The build context must not be compressed.")
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:") as archive:
            members = {member.name.removeprefix("./"): member for member in archive.getmembers()}
            if (
                set(members) != {"Dockerfile", "requirements.lock"}
                or len(archive.getmembers()) != len(members)
                or not all(item.isfile() and item.size <= len(body) for item in members.values())
            ):
                raise Denied("The build context must hold only its Dockerfile and lock.")
            files = {name: archive.extractfile(member).read() for name, member in members.items()}
        dockerfile, lock = files["Dockerfile"].decode("ascii"), files["requirements.lock"]
        # uv would also take options from this file, such as building packages from source.
        pinned = pinned_python_requirements(lock) == lock
    except (tarfile.TarError, ValueError):
        raise Denied("The build context is not a plain tar archive with a pinned lock.") from None
    if not _DOCKERFILE.fullmatch(dockerfile) or not pinned:
        raise Denied("Only the locked-wheels Dockerfile may be built.")
    context = b""
    for name, data in files.items():
        member = tarfile.TarInfo(name)
        member.size = len(data)
        context += member.tobuf() + data + bytes(-len(data) % tarfile.BLOCKSIZE)
    # Just the two empty blocks that end an archive, without tarfile's padding: Docker reads no
    # further, and only once it has read the whole body does it notice that a client hung up.
    return context + bytes(2 * tarfile.BLOCKSIZE)


async def read_request(reader: asyncio.StreamReader) -> Request | None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as error:
        if error.partial:
            raise ProtocolError("The request ended early.") from None
        return None
    except asyncio.LimitOverrunError:
        raise ProtocolError("The request head is too large.") from None
    lines = head[:-4].decode("latin-1").split("\r\n")
    if not all(re.fullmatch(r"[\x20-\x7e]*", line) for line in lines):
        raise ProtocolError("The request head must be plain text.")
    try:
        method, target, version = lines[0].split(" ")
    except ValueError:
        raise ProtocolError("The request line is malformed.") from None
    if version != "HTTP/1.1":
        raise ProtocolError("Only HTTP/1.1 is accepted.")
    headers = []
    for line in lines[1:]:
        name, separator, value = line.partition(":")
        if not separator or not name or name != name.strip():
            raise ProtocolError("A request header is malformed.")
        headers.append((name, value.strip()))
    request = Request(method, target, version, headers)
    if sum(name.lower() in {"content-length", "transfer-encoding"} for name, _ in headers) > 1:
        raise ProtocolError("The length of the request body is given more than once.")
    limit = MAX_BUILD_BODY if request.path == "/build" else MAX_BODY
    if (encoding := request.header("transfer-encoding")) is not None:
        if encoding.lower() != "chunked":
            raise ProtocolError("Only the chunked transfer encoding is accepted.")
        request.body = await _read_chunked(reader, limit)
    elif (length := request.header("content-length")) is not None:
        if not re.fullmatch("[0-9]{1,10}", length) or int(length) > limit:
            raise ProtocolError("The request body is too large.")
        request.body = await reader.readexactly(int(length))
    return request


async def _read_chunked(reader: asyncio.StreamReader, limit: int) -> bytes:
    body = bytearray()
    while True:
        size_line = await reader.readuntil(b"\r\n")
        digits = size_line.split(b";")[0].strip()
        if not re.fullmatch(rb"[0-9A-Fa-f]{1,8}", digits):
            raise ProtocolError("A chunk size is malformed.")
        size = int(digits, 16)
        if size == 0:
            while await reader.readuntil(b"\r\n") != b"\r\n":  # Trailers, ignored.
                pass
            return bytes(body)
        if len(body) + size > limit:
            raise ProtocolError("The request body is too large.")
        body.extend(await reader.readexactly(size))
        if await reader.readexactly(2) != b"\r\n":
            raise ProtocolError("A chunk is malformed.")


async def _open(address: str):
    if address.startswith("unix://"):
        return await asyncio.open_unix_connection(address.removeprefix("unix://"), limit=MAX_HEAD)
    host, _, port = address.removeprefix("tcp://").rpartition(":")
    return await asyncio.open_connection(host, int(port), limit=MAX_HEAD)


async def _send(writer: asyncio.StreamWriter, status: int, body: bytes) -> None:
    writer.write(
        f"HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )
    await writer.drain()


async def _send_error(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    await _send(
        writer, status, json.dumps({"message": f"Refactra Docker proxy: {message}"}).encode()
    )


async def _ask(upstream: str, target: str) -> tuple[int, bytes]:
    """The proxy's own question to Docker. An HTTP/1.0 answer ends with the connection."""
    reader, writer = await _open(upstream)
    try:
        writer.write(f"GET {target} HTTP/1.0\r\nHost: docker\r\n\r\n".encode())
        await writer.drain()
        head, separator, body = (await reader.read()).partition(b"\r\n\r\n")
        if not separator:
            raise ConnectionError("Docker closed the connection early.")
        return int(head.split(b" ", 2)[1]), body
    finally:
        writer.close()


async def check_containers(
    request: Request, policy: Policy, upstream: str
) -> tuple[int, bytes] | None:
    """Keep the request to Refactra's sandbox containers, which Docker tells by their labels.

    Returns the answer when the request ends here: a list with only those containers, or Docker's
    own answer about one it does not find. Otherwise the request goes on with the full ID, so
    that its name cannot pass to another container in between.
    """
    if (request.method, request.path) == ("GET", "/containers/json"):
        status, body = await _ask(upstream, request.checked_target())
        if status == HTTPStatus.OK:
            found = [item for item in json.loads(body) if is_sandbox(item.get("Labels"))]
            body = json.dumps(found).encode()
        return status, body
    match = _CONTAINER.fullmatch(request.path)
    if match is None or (request.method, match[2]) not in _CONTAINER_ACTIONS:
        return None
    status, body = await _ask(upstream, f"/containers/{match[1]}/json")
    if status != HTTPStatus.OK:
        return status, body
    info = json.loads(body)
    if not is_sandbox(info["Config"].get("Labels")):
        raise Denied("Only Refactra's own sandbox containers may be used.")
    if match[2] == "/start":
        # Docker follows links in a mount's path only now, not when it creates the container.
        for mount in info["HostConfig"].get("Mounts") or []:
            if _under_allowed_root(mount["Source"], policy) != mount["Source"]:
                raise Denied("A mounted folder was replaced after the container was created.")
    request.path = f"/containers/{info['Id']}{match[2] or ''}"
    return None


DEBUG = os.getenv("REFACTRA_DOCKER_PROXY_DEBUG") == "1"


def _debug(message: str) -> None:
    """Request lines and byte counts only, never bodies, when REFACTRA_DOCKER_PROXY_DEBUG=1."""
    if DEBUG:
        print(f"docker-proxy: {message}", flush=True)


async def _pipe(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, label: str = ""
) -> None:
    """Copy until end of stream, then half-close, so the other direction can still finish."""
    copied = 0
    try:
        while chunk := await reader.read(64 * 1024):
            copied += len(chunk)
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
        _debug(f"{label} ended after {copied} bytes")
    except (ConnectionError, OSError) as error:
        _debug(f"{label} stopped after {copied} bytes: {type(error).__name__}")


async def _copy_response_body(head: bytes, method: str, upstream, client) -> bool:
    """Relay a response body; return False when the connection must close afterwards."""
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ")[1])
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    closing = headers.get("connection", "").lower() == "close"
    if method == "HEAD" or status in {204, 304} or 100 <= status < 200:
        return not closing
    if headers.get("transfer-encoding", "").lower() == "chunked":
        while True:
            size_line = await upstream.readuntil(b"\r\n")
            client.write(size_line)
            size = int(size_line.split(b";")[0].strip(), 16)
            if size == 0:
                while (line := await upstream.readuntil(b"\r\n")) != b"\r\n":
                    client.write(line)
                client.write(b"\r\n")
                await client.drain()
                return not closing
            client.write(await upstream.readexactly(size + 2))
            await client.drain()
    if "content-length" in headers:
        remaining = int(headers["content-length"])
        while remaining:
            chunk = await upstream.read(min(remaining, 64 * 1024))
            if not chunk:
                raise ConnectionError("Docker closed the response early.")
            client.write(chunk)
            remaining -= len(chunk)
        await client.drain()
        return not closing
    while chunk := await upstream.read(64 * 1024):
        client.write(chunk)
        await client.drain()
    return False


async def _relay_answer(request: Request, client_reader, client_writer, upstream) -> bool:
    upstream_reader, upstream_writer = upstream
    await upstream_writer.drain()
    head = await upstream_reader.readuntil(b"\r\n\r\n")
    client_writer.write(head)
    await client_writer.drain()
    if head.split(b" ", 2)[1] == b"101":
        # The attached container's streams: relay raw in both directions.
        await asyncio.gather(
            _pipe(client_reader, upstream_writer, f"{request.path} client->docker"),
            _pipe(upstream_reader, client_writer, f"{request.path} docker->client"),
        )
        return False
    return await _copy_response_body(head, request.method, upstream_reader, client_writer)


async def _unless_client_leaves(answer, client_reader) -> bool:
    """Relay Docker's answer, but stop when the client hangs up, for example a build that the
    worker killed. Requests the client has already sent stay in its reader for later."""
    relay = asyncio.ensure_future(answer)
    try:
        while not relay.done():
            await asyncio.wait({relay}, timeout=CLIENT_CHECK_SECONDS)
            if not relay.done() and (client_reader.at_eof() or client_reader.exception()):
                raise ClientGone
        return relay.result()
    finally:
        relay.cancel()


async def _forward(request: Request, client_reader, client_writer, upstream_address) -> bool:
    attach = request.path.endswith("/attach") and request.header("upgrade") == "tcp"
    upstream = await _open(upstream_address)
    try:
        lines = [f"{request.method} {request.checked_target()} HTTP/1.1", "Host: docker"]
        lines += ["Connection: Upgrade", "Upgrade: tcp"] if attach else ["Connection: close"]
        if request.body:
            kind = "x-tar" if request.path == "/build" else "json"
            lines.append(f"Content-Type: application/{kind}")
        if request.method == "POST":
            lines.append(f"Content-Length: {len(request.body)}")
        upstream[1].write(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + request.body)
        answer = _relay_answer(request, client_reader, client_writer, upstream)
        # An attached client half-closes the connection when it has no more input; that is no
        # hang-up, and the container runs on by itself either way.
        return await (answer if attach else _unless_client_leaves(answer, client_reader))
    finally:
        # Docker notices the closed connection and stops working on the request.
        upstream[1].close()


def _caller(writer: asyncio.StreamWriter) -> tuple[int, int] | None:
    """The user and group ID of the process on the other end of a Unix socket."""
    client = writer.get_extra_info("socket")
    if not hasattr(socket, "SO_PEERCRED") or client.family != socket.AF_UNIX:
        return None
    credentials = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
    return struct.unpack("iII", credentials)[1:]


async def handle(client_reader, client_writer, policy: Policy, upstream: str) -> None:
    try:
        caller = _caller(client_writer)
        while (request := await read_request(client_reader)) is not None:
            request.caller = caller
            try:
                decide(request, policy)
                answer = await check_containers(request, policy, upstream)
                _debug(f"allowed {request.method} {request.path}")
                if answer is not None:
                    await _send(client_writer, *answer)
                    break
                keep_open = await _forward(request, client_reader, client_writer, upstream)
            except Denied as error:
                _debug(f"refused {request.method} {request.path}: {error}")
                await _send_error(client_writer, 403, str(error))
                break
            except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                await _send_error(client_writer, 502, "Docker did not answer.")
                break
            # The client may ask for the connection to close after this response.
            if not keep_open or (request.header("connection") or "").lower() == "close":
                break
    except ProtocolError as error:
        await _send_error(client_writer, 400, str(error))
    except (ClientGone, ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        client_writer.close()


async def serve(listen: str, upstream: str, policy: Policy, group: str | None = None):
    connections = set()

    def connected(reader, writer):
        # asyncio itself only keeps weak references: once a client has half-closed, its connection
        # could be garbage collected and the attached container's last output lost.
        connection = asyncio.ensure_future(handle(reader, writer, policy, upstream))
        connections.add(connection)
        connection.add_done_callback(connections.discard)

    if listen.startswith("unix://"):
        path = listen.removeprefix("unix://")
        if os.path.exists(path):
            os.unlink(path)
        server = await asyncio.start_unix_server(connected, path, limit=MAX_HEAD)
        if group is not None:
            import grp  # Unix only; the proxy serves a Unix socket in production.

            os.chown(path, 0, grp.getgrnam(group).gr_gid)
        os.chmod(path, 0o660)
    else:
        host, _, port = listen.removeprefix("tcp://").rpartition(":")
        server = await asyncio.start_server(connected, host, int(port), limit=MAX_HEAD)
    return server


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m refactra.docker_proxy", description=__doc__)
    parser.add_argument("--listen", required=True)
    parser.add_argument("--upstream", default="unix:///var/run/docker.sock")
    parser.add_argument("--group", help="Group allowed to use the listening socket.")
    parser.add_argument("--allow-root", action="append", required=True, type=Path)
    parser.add_argument("--runtime", help="The runtime every container must use, e.g. runsc.")
    args = parser.parse_args()
    roots = tuple(Path(os.path.realpath(root)) for root in args.allow_root)
    policy = Policy(roots, args.runtime or None)

    async def run():
        server = await serve(args.listen, args.upstream, policy, args.group)
        async with server:
            await server.serve_forever()

    asyncio.run(run())


if __name__ == "__main__":
    main()
