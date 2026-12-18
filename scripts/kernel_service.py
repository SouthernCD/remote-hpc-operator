"""Run inside a single authorized allocation or dedicated node. No external listener."""
import ast
import asyncio
import datetime
import errno
import hashlib
import json
import os
import platform
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from tornado.httpclient import HTTPRequest
from tornado.websocket import websocket_connect

os.umask(0o077)
root = Path.cwd()
cfg = json.loads(Path("settings").read_text())
host = socket.gethostname().split(".")[0]
run = root.name
credential = secrets.token_hex(32)
headers = {"Authorization": "token " + credential}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
deadline = time.monotonic() + cfg["seconds"]
server = None


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def publish(path, data):
    temp = Path(str(path) + ".tmp")
    temp.write_text(json.dumps(data))
    temp.replace(path)


def owns_listener():
    """Check Linux socket ownership before sending credentials to a local port."""
    if server.poll() is not None:
        return False
    files = Path("/proc") / str(server.pid) / "fd"
    try:
        sockets = set()
        for fd in files.iterdir():
            try:
                sockets.add(os.readlink(fd))
            except FileNotFoundError:
                continue
    except FileNotFoundError:
        return False
    expected = f"0100007F:{port:04X}"
    with open("/proc/net/tcp") as lines:
        next(lines)
        for line in lines:
            fields = line.split()
            if fields[1] == expected and fields[3] == "0A" and "socket:["+fields[9]+"]" in sockets:
                return True
    return False


def api(route, data=None, auth=True):
    require(owns_listener(), "listener ownership changed")
    request = urllib.request.Request(url + "/api/" + route,
                                     headers=headers if auth else {},
                                     data=None if data is None else json.dumps(data).encode())
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with opener.open(request, timeout=12) as response:
        return json.load(response)


def start():
    global url, server, port
    require(platform.system()=="Linux", "Linux required")
    require(host in cfg["nodes"], "unapproved host")
    require(os.path.samefile(sys.prefix, cfg["prefix"]), "wrong interpreter")
    env = dict(os.environ, JUPYTER_RUNTIME_DIR=str(root / "runtime"))
    env["JUPYTER_TOKEN"] = credential
    for offset in range(cfg["span"]):
        port = cfg["port"] + offset
        url = "http://127.0.0.1:" + str(port)
        # Serialize cooperating starters in the same network namespace until
        # the actual authenticated listener is ready. No stale files on crash.
        lease = socket.socket(socket.AF_UNIX)
        try:
            lease.bind(f"\0managed-jupyter-{os.getuid()}-{port}")
        except OSError as exc:
            lease.close()
            if exc.errno == errno.EADDRINUSE:
                continue
            raise
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                lease.close()
                continue
        server = subprocess.Popen([
            sys.executable, "-m", "jupyter_server", "--no-browser",
            "--ServerApp.ip=127.0.0.1", "--ServerApp.port=" + str(port),
            "--ServerApp.port_retries=0", "--ServerApp.open_browser=False",
            "--ServerApp.root_dir=" + cfg["cwd"], "--ServerApp.log_level=ERROR",
            "--MappingKernelManager.cull_idle_timeout=0"
        ], cwd=cfg["cwd"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(720):
            time.sleep(.25)
            require(server.poll() is None, "server startup failed")
            if not owns_listener():
                continue
            try:
                specs = api("kernelspecs")["kernelspecs"]
            except urllib.error.URLError:
                continue
            require(cfg["spec"] in specs, "missing kernelspec")
            try:
                api("kernels", auth=False)
            except urllib.error.HTTPError as exc:
                require(exc.code in (401, 403), "unexpected auth response")
            else:
                raise RuntimeError("anonymous access")
            lease.close()
            return dict(host=host, pid=server.pid, port=port, run=run,
                        prefix=sys.prefix, cwd=cfg["cwd"], spec=cfg["spec"],
                        job=os.getenv("SLURM_JOB_ID") or os.getenv("JOB_ID"),
                        anonymous="denied", expires=int(time.time()+deadline-time.monotonic()))
        raise RuntimeError("startup timeout")
    raise RuntimeError("ports unavailable")


async def exchange(ws, code, silent=False):
    mid = uuid.uuid4().hex
    message = dict(header=dict(msg_id=mid, username="client", session=run,
                               msg_type="execute_request", version="5.3",
                               date=datetime.datetime.now(datetime.timezone.utc).isoformat()),
                   parent_header={}, metadata={}, channel="shell",
                   content=dict(code=code, silent=silent, store_history=not silent,
                                allow_stdin=False, stop_on_error=True,
                                user_expressions={"identity": "(__import__('sys').prefix,__import__('os').getcwd(),__import__('socket').gethostname(),__import__('os').getpid(),open('/proc/self/stat').read().rsplit(')',1)[1].split()[19],open('/proc/sys/kernel/random/boot_id').read().strip())"} if silent else {}))
    await ws.write_message(json.dumps(message))
    idle = False
    reply = None
    outputs = []
    size = 0
    while not idle or reply is None:
        raw = await ws.read_message()
        require(isinstance(raw, str), "channel closed or binary output")
        msg = json.loads(raw)
        if msg["parent_header"].get("msg_id") != mid:
            continue
        kind, data = msg["header"]["msg_type"], msg["content"]
        if kind == "status" and data["execution_state"] == "idle":
            idle = True
        elif kind == "execute_reply":
            reply = data
        elif kind in ("stream", "error", "execute_result", "display_data"):
            size += len(raw)
            require(size <= 262144, "output limit; inspect remote results")
            data.pop("transient", None)
            outputs.append(dict(output_type=kind, **data))
        elif kind == "clear_output":
            outputs.clear()
        elif kind in ("update_display_data", "comm_open"):
            raise RuntimeError("interactive output unsupported")
    return reply, outputs


async def process(req):
    key = hashlib.sha256(req["notebook"].encode()).hexdigest()
    path = Path("binding-" + key)
    binding = json.loads(path.read_text()) if path.exists() else {"kernel_id": "new"}
    kid = binding["kernel_id"]
    require(server.poll() is None, "server lost")
    if kid != "new":
        model = api("kernels/" + kid)
        require(model["name"] == cfg["spec"] and model["execution_state"] == "idle", "busy or changed")
    if req["action"] == "check":
        require(cfg["spec"] in api("kernelspecs")["kernelspecs"], "missing kernelspec")
        return dict(info, **binding, remaining=int(deadline-time.monotonic()))
    require(req["action"] == "execute" and req["kernel_id"] == kid, "stale kernel")
    require(time.monotonic()+cfg["wait"]+10 < deadline, "insufficient lifetime")
    if kid == "new":
        kid = api("kernels", {"name": cfg["spec"]})["id"]
        publish(path, {"kernel_id": kid})
    require(owns_listener(), "listener not owned")
    ws = await websocket_connect(HTTPRequest(
        url.replace("http:", "ws:") + "/api/kernels/" + kid + "/channels?session_id=" + uuid.uuid4().hex,
        headers=headers, connect_timeout=10))
    try:
        check, _ = await exchange(ws, "", True)
        identity = check["user_expressions"]["identity"]["data"]["text/plain"]
        prefix, cwd, node, process_id, start_ticks, boot_id = ast.literal_eval(identity)
        require(os.path.samefile(prefix, cfg["prefix"]) and os.path.samefile(cwd, cfg["cwd"])
                and node.split(".")[0] == host, "kernel identity mismatch")
        # A Jupyter kernel ID can survive an automatic process restart.
        identity_key = hashlib.sha256(repr((process_id, start_ticks, boot_id)).encode()).hexdigest()
        require(binding.get("process", identity_key) == identity_key, "kernel process changed")
        require(time.monotonic()+10 < deadline, "expired before execution")
        req["sent"] = True
        reply, outputs = await exchange(ws, req["code"])
        result = dict(kernel_id=kid, process=identity_key, count=reply["execution_count"], status=reply["status"],
                      cell=req["cell"], source=req["source"], host=host, cwd=cwd, prefix=prefix)
        publish(path, result)
        return dict(result, outputs=outputs)
    finally:
        ws.close()


def terminate(*args):
    raise SystemExit(1)


signal.signal(signal.SIGTERM, terminate)
try:
    info = start()
    publish("heartbeat", int(time.time()))
    publish("ready", info)
    next_beat = time.monotonic() + 5
    while time.monotonic() < deadline and not Path("stop").exists():
        require(server.poll() is None, "server exited")
        if time.monotonic() >= next_beat:
            publish("heartbeat", int(time.time()))
            next_beat = time.monotonic() + 5
        for request in root.glob("*.request"):
            active = request.with_suffix(".active")
            req = {}
            request.rename(active)
            try:
                req = json.loads(active.read_text())
                req["sent"] = False
                require(req["run"] == run and abs(time.time()-req["created"]) < 30, "stale request")
                response = asyncio.run(asyncio.wait_for(process(req), cfg["wait"]))
            except Exception as exc:
                response = {"failure": type(exc).__name__, "detail": str(exc) if type(exc) is RuntimeError else "inspect run"}
                if req.get("sent"):
                    publish("uncertain", request.name)
            # Persist completion before releasing ownership, even on SSH loss.
            publish(request.with_suffix(".reply"), response)
            if Path("claim").is_dir() and Path("claim/id").read_text().strip() == request.stem:
                Path("claim/id").unlink()
                Path("claim").rmdir()
            active.unlink()
        time.sleep(1)
finally:
    if server and server.poll() is None:
        server.terminate()
        try:
            server.wait(12)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
