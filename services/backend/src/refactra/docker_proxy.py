"""A Docker API proxy that lets the worker run only Refactra's sandbox containers.

Membership of the docker group is root on the host: any client can start a privileged container
that mounts /. The worker therefore talks to this proxy instead (DOCKER_HOST), which root runs
as its own service (deploy/refactra-docker-proxy.service). It reads every request, bodies
included, and forwards only what the worker's sandboxes need:

- reads: ping, version, info, inspecting images and containers, listing containers;
- starting, attaching to, waiting for, killing and removing containers;
- creating containers shaped like the sandbox: read-only root, every capability dropped,
  no-new-privileges, a non-root user, network none or the default bridge, the configured
  runtime (gVisor), memory, CPU and process caps, and no privileged mode, host namespaces,
  devices, published ports or named volumes; bind mounts only under the allowed roots;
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
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

MAX_HEAD = 64 * 1024
MAX_BODY = 1024 * 1024
MAX_BUILD_BODY = 8 * 1024 * 1024
MAX_MEMORY = 2 * 1024**3
MAX_NANO_CPUS = 2_000_000_000
MAX_PIDS = 256

_VERSION = re.compile(r"^/v\d+(?:\.\d+)*(?=/)")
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
_HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "content-length", "upgrade"}


class Denied(Exception):
    """The request is outside what the worker's sandboxes need."""


class ProtocolError(Exception):
    """The client sent HTTP this proxy does not accept."""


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
    path: str = field(init=False)
    query: dict[str, list[str]] = field(init=False)

    def __post_init__(self):
        parts = urlsplit(self.target)
        self.path = _VERSION.sub("", unquote(parts.path))
        self.query = parse_qs(parts.query, keep_blank_values=True)

    def header(self, name: str) -> str | None:
        name = name.lower()
        return next((value for key, value in self.headers if key.lower() == name), None)


def decide(request: Request, policy: Policy) -> None:
    """Raise Denied unless the worker's sandboxes need this request."""
    method, path = request.method, request.path
    if method in {"GET", "HEAD"} and path == "/_ping":
        return
    if method == "GET" and path in {"/version", "/info", "/containers/json"}:
        return
    if method == "GET" and re.fullmatch(rf"/containers/{_NAME}/json", path):
        return
    if method == "GET" and re.fullmatch(r"/images/[A-Za-z0-9/._:@-]{1,256}/json", path):
        return
    if method == "POST" and path == "/containers/create":
        return check_create(request, policy)
    if method == "POST" and re.fullmatch(
        rf"/containers/{_NAME}/(?:start|attach|wait|kill|resize)", path
    ):
        return
    if method == "DELETE" and re.fullmatch(rf"/containers/{_NAME}", path):
        return
    if method == "POST" and (match := re.fullmatch(rf"/images/(sha256:{_HEX})/tag", path)):
        repo, tag = _single(request, "repo"), _single(request, "tag")
        if repo == "refactra-python-base" and re.fullmatch(_HEX, tag or "") and match:
            return
        raise Denied("Only the validation image's refactra-python-base tag is allowed.")
    if method == "POST" and path == "/build":
        return check_build(request)
    raise Denied(f"{method} {path} is not needed by the worker.")


def _single(request: Request, name: str) -> str | None:
    values = request.query.get(name)
    if values is None:
        return None
    if len(values) != 1:
        raise Denied(f"Query parameter {name} must appear once.")
    return values[0]


def check_create(request: Request, policy: Policy) -> None:
    try:
        config = json.loads(request.body)
    except ValueError:
        raise Denied("The container settings are not valid JSON.") from None
    if not isinstance(config, dict):
        raise Denied("The container settings are not an object.")
    host = config.get("HostConfig") or {}
    if not isinstance(host, dict):
        raise Denied("HostConfig must be an object.")
    if not isinstance(config.get("Image"), str) or not _IMAGES.fullmatch(config["Image"]):
        raise Denied("Only Refactra's sandbox images may run.")
    user = config.get("User") or ""
    if not isinstance(user, str) or user.split(":")[0] in {"", "0", "root"}:
        raise Denied("Sandbox containers must run as a non-root user.")
    if host.get("Privileged") or host.get("CapAdd"):
        raise Denied("Privileged containers and added capabilities are refused.")
    if {str(item).upper() for item in host.get("CapDrop") or []} != {"ALL"}:
        raise Denied("Sandbox containers must drop every capability.")
    if host.get("ReadonlyRootfs") is not True:
        raise Denied("Sandbox containers must have a read-only root filesystem.")
    options = host.get("SecurityOpt") or []
    if (
        not isinstance(options, list)
        or not all(isinstance(item, str) and _SECURITY_OPTIONS.fullmatch(item) for item in options)
        or not any(item.startswith("no-new-privileges") for item in options)
    ):
        raise Denied("Sandbox containers need no-new-privileges and the default seccomp profile.")
    if host.get("NetworkMode", "") not in {"", "default", "none", "bridge"}:
        raise Denied("Sandbox containers use no network or the default bridge.")
    if policy.runtime is not None and host.get("Runtime") != policy.runtime:
        raise Denied(f"Sandbox containers must use the {policy.runtime} runtime.")
    for key in ("PidMode", "UTSMode", "UsernsMode"):
        if host.get(key, "") not in {"", "private"}:
            raise Denied(f"{key} must stay private.")
    if host.get("IpcMode", "") not in {"", "private", "none"}:
        raise Denied("IpcMode must stay private.")
    if host.get("CgroupnsMode", "") not in {"", "private"}:
        raise Denied("CgroupnsMode must stay private.")
    for key in (
        "Devices", "DeviceRequests", "DeviceCgroupRules", "VolumesFrom", "Links",
        "PortBindings", "PublishAllPorts", "Sysctls", "Binds", "OomKillDisable",
        "VolumeDriver", "GroupAdd",
    ):  # fmt: skip
        if host.get(key):
            raise Denied(f"{key} is not allowed for sandbox containers.")
    memory, cpus, pids = host.get("Memory"), host.get("NanoCpus"), host.get("PidsLimit")
    if not (
        isinstance(memory, int) and 0 < memory <= MAX_MEMORY
        and isinstance(cpus, int) and 0 < cpus <= MAX_NANO_CPUS
        and isinstance(pids, int) and 0 < pids <= MAX_PIDS
    ):  # fmt: skip
        raise Denied("Sandbox containers need memory, CPU and process limits within the caps.")
    for mount in host.get("Mounts") or []:
        if not isinstance(mount, dict):
            raise Denied("Mounts must be objects.")
        if mount.get("Type") == "tmpfs":
            continue
        if mount.get("Type") != "bind" or not _under_allowed_root(mount.get("Source"), policy):
            raise Denied("Only bind mounts under the worker's own folders are allowed.")


def _under_allowed_root(source, policy: Policy) -> bool:
    if not isinstance(source, str) or not os.path.isabs(source):
        return False
    real = Path(os.path.realpath(source))
    return any(real == root or root in real.parents for root in policy.allowed_roots)


def check_build(request: Request) -> None:
    for name in ("remote", "target", "buildargs", "platform", "outputs"):
        if request.query.get(name) not in (None, [""], ["{}"]):
            raise Denied(f"Build option {name} is not allowed.")
    if _single(request, "version") not in (None, "1"):
        raise Denied("Only the classic builder is allowed.")
    if _single(request, "dockerfile") not in (None, "Dockerfile"):
        raise Denied("The build must use its own Dockerfile.")
    if _single(request, "networkmode") not in (None, "", "default"):
        raise Denied("The build uses the default network.")
    if not _BUILD_TAG.fullmatch(_single(request, "t") or ""):
        raise Denied("Only the locked-wheels validation image may be built.")
    try:
        with tarfile.open(fileobj=io.BytesIO(request.body), mode="r:") as archive:
            members = {member.name.removeprefix("./"): member for member in archive.getmembers()}
            if set(members) != {"Dockerfile", "requirements.lock"} or not all(
                member.isfile() for member in members.values()
            ):
                raise Denied("The build context must hold only its Dockerfile and lock.")
            dockerfile = archive.extractfile(members["Dockerfile"]).read().decode("ascii")
    except (tarfile.TarError, UnicodeDecodeError, KeyError):
        raise Denied("The build context is not a plain tar archive.") from None
    if not _DOCKERFILE.fullmatch(dockerfile):
        raise Denied("Only the locked-wheels Dockerfile may be built.")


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
    try:
        method, target, version = lines[0].split(" ")
    except ValueError:
        raise ProtocolError("The request line is malformed.") from None
    headers = []
    for line in lines[1:]:
        name, separator, value = line.partition(":")
        if not separator or not name or name != name.strip():
            raise ProtocolError("A request header is malformed.")
        headers.append((name, value.strip()))
    request = Request(method, target, version, headers)
    limit = MAX_BUILD_BODY if request.path == "/build" else MAX_BODY
    if (request.header("transfer-encoding") or "").lower() == "chunked":
        request.body = await _read_chunked(reader, limit)
    elif (length := request.header("content-length")) is not None:
        if not length.isdigit() or int(length) > limit:
            raise ProtocolError("The request body is too large.")
        request.body = await reader.readexactly(int(length))
    return request


async def _read_chunked(reader: asyncio.StreamReader, limit: int) -> bytes:
    body = bytearray()
    while True:
        size_line = await reader.readuntil(b"\r\n")
        try:
            size = int(size_line.split(b";")[0].strip(), 16)
        except ValueError:
            raise ProtocolError("A chunk size is malformed.") from None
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


async def _send_error(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    body = json.dumps({"message": f"Refactra Docker proxy: {message}"}).encode()
    reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}[status]
    writer.write(
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )
    await writer.drain()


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


async def _forward(request: Request, client_reader, client_writer, upstream_address) -> bool:
    upgrade = request.header("upgrade")
    upstream_reader, upstream_writer = await _open(upstream_address)
    try:
        lines = [f"{request.method} {request.target} {request.version}"]
        lines += [f"{name}: {value}" for name, value in request.headers
                  if name.lower() not in _HOP_HEADERS]  # fmt: skip
        if upgrade:
            lines += ["Connection: Upgrade", f"Upgrade: {upgrade}"]
        else:
            lines.append("Connection: close")
        if request.body or request.method in {"POST", "PUT"}:
            lines.append(f"Content-Length: {len(request.body)}")
        upstream_writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + request.body)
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
    finally:
        upstream_writer.close()


async def handle(client_reader, client_writer, policy: Policy, upstream: str) -> None:
    try:
        while (request := await read_request(client_reader)) is not None:
            try:
                decide(request, policy)
            except Denied as error:
                _debug(f"refused {request.method} {request.path}: {error}")
                await _send_error(client_writer, 403, str(error))
                break
            _debug(f"allowed {request.method} {request.path}")
            try:
                keep_open = await _forward(request, client_reader, client_writer, upstream)
            except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                await _send_error(client_writer, 502, "Docker did not answer.")
                break
            # The client may ask for the connection to close after this response.
            if not keep_open or (request.header("connection") or "").lower() == "close":
                break
    except ProtocolError as error:
        await _send_error(client_writer, 400, str(error))
    except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        client_writer.close()


async def serve(listen: str, upstream: str, policy: Policy, group: str | None = None):
    def connected(reader, writer):
        return handle(reader, writer, policy, upstream)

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
