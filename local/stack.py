"""Bring up the six thesis services without connecting to any provider account."""
import http.client
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time
import tempfile
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
STATE = HERE/".state"
CACHE = Path(os.environ.get("REVIEW_MODEL_CACHE", Path.home()/".cache/it-assistant/thesis-v2"))
SERVICES = ("api", "bert", "fe", "history", "llm", "mappers")
PROJECT = "thesis-review-" + hashlib.sha256(os.fsencode(HERE)).hexdigest()[:10]
COMPOSE = ["docker", "compose", "-p", PROJECT, "-f", str(HERE/"compose.yaml")]


def call(*cmd, **kwargs):
    subprocess.run(cmd, check=True, **kwargs)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sources():
    for name in SERVICES:
        repo = "thesis-"+name
        folder = BASE/repo
        if not folder.exists():
            call("git", "clone", "--depth", "1", "--branch", "thesis-v2",
                 "https://github.com/CoetBoet68/"+repo+".git", folder)
        expected = json.loads((HERE/"revisions.json").read_text())[repo]
        actual = subprocess.check_output(["git", "-C", folder, "rev-parse", "HEAD"], text=True).strip()
        changed = subprocess.check_output(["git", "-C", folder, "status", "--porcelain", "--untracked-files=no"])
        if actual != expected or changed:
            sys.exit(f"Use a new parent folder. {folder} contains a different revision or local changes.")
        # Pass only files tracked by the checked-out revision to the build.
        tree = "HEAD:api" if name in ("bert", "mappers") else "HEAD"
        with tempfile.TemporaryFile() as tracked:
            call("git", "-C", folder, "archive", "--format=tar", tree, stdout=tracked)
            tracked.seek(0)
            call("docker", "build", "-t", f"thesis-review-{name}:v2", "-", stdin=tracked)


def models():
    target = STATE/"models"
    for repo in ("thesis-bert", "thesis-mappers"):
        call(sys.executable, "-B", BASE/repo/"evaluation/inference.py", "--download-only",
             "--cache", CACHE)
    for service, key, dest in (("bert", "deployed", "bert"), ("mappers", "mapper", "mapper")):
        shutil.copytree(CACHE/("thesis-"+service)/key, target/dest, dirs_exist_ok=True)
    adapter = CACHE/"thesis-mappers/adapter/adapter.safetensors"
    (target/"meeting").mkdir(exist_ok=True)
    shutil.copyfile(adapter, target/"meeting"/(sha(adapter)+".safetensors"))
    weights = runpy.run_path(str(BASE/"thesis-llm/evaluation/answers/weights.py"))
    repo, rev, filename, expected = weights["MODELS"]["released"]
    path = CACHE/"thesis-llm/weights/released"/filename
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".partial")
        with urlopen(f"https://huggingface.co/{repo}/resolve/{rev}/{filename}", timeout=180) as src:
            with tmp.open("wb") as out:
                shutil.copyfileobj(src, out, length=1024**2)
        if sha(tmp) != expected:
            sys.exit("Qwen download failed its checksum.")
        tmp.replace(path)
    if sha(path) != expected:
        sys.exit("Cached Qwen checkpoint failed its checksum.")
    hf = target/"hf"/repo.replace("/", "__")/("models--"+repo.replace("/", "--"))
    (hf/"refs").mkdir(parents=True, exist_ok=True)
    (hf/"refs/main").write_text(rev)
    snapshot = hf/"snapshots"/rev
    snapshot.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, snapshot/filename)


def start():
    STATE.mkdir(exist_ok=True, mode=0o700)
    models()
    uid = os.environ["REVIEW_UID"]+":"+os.environ["REVIEW_GID"]
    call("docker", "run", "--rm", "--network", "none", "--user", uid,
         "-v", f"{STATE}:/data", "-v", f"{HERE/'init.py'}:/setup.py:ro",
         "thesis-review-fe:v2", "python", "/setup.py")
    call(*COMPOSE, "up", "-d", "--pull", "missing", "--force-recreate")
    for _ in range(90):
        try:
            check(quiet=True)
            break
        except (OSError, subprocess.CalledProcessError):
            time.sleep(3)
    else:
        call(*COMPOSE, "ps", "-a")
        sys.exit("Services did not become ready. See local/README.md.")
    check()
    print("Open http://localhost:8501 as reviewer@example.org.")
    print("The generated local password is in", STATE/"password")


def check(quiet=False):
    with urlopen("http://127.0.0.1:8501/_stcore/health",timeout=8) as r:
        if r.read().strip() != b"ok":
            raise OSError("Workspace not ready")
    with (HERE/"check.py").open("rb") as f:
        call(*COMPOSE, "exec", "-T", "fe", "python", "-", "health" if quiet else "check",
             stdin=f, stdout=subprocess.DEVNULL if quiet else None,
             stderr=subprocess.DEVNULL if quiet else None)

    if not quiet:
        authenticated_check()


def authenticated_check():
    # Keep the generated credentials and cookie on the loopback connection.
    def request(method, route, payload=None, cookie=None):
        client = http.client.HTTPConnection("127.0.0.1", 8501, timeout=180)
        headers = {"Host": "localhost:8501", "Origin": "http://localhost:8501",
                   "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            client.request(method, "/api/"+route, body=json.dumps(payload) if payload else None,
                           headers=headers)
            response = client.getresponse()
            raw = response.read()
            if response.status >= 300:
                raise RuntimeError(f"Local {method} {route}: HTTP {response.status}")
            return raw, response.getheader("Set-Cookie", "").split(";",1)[0]
        finally:
            client.close()

    _, cookie = request("POST", "auth/login", {"email":"reviewer@example.org",
                         "password":(STATE/"password").read_text().strip()})
    if not cookie:
        sys.exit("Local sign-in failed")
    try:
        response, _ = request("POST", "chats", {"name":"Local service verification"}, cookie)
        path = "chats/"+str(int(json.loads(response)["id"]))
        try:
            body, _ = request("POST", path+"/ask", {"prompt":"Hello, how can you help me?"}, cookie)
            if not all(name in body for name in (b'"bert"', b'"mapper"', b'"llm"')):
                sys.exit("The local reply did not complete all three inference stages")
            messages, _ = request("GET", path+"/messages", cookie=cookie)
            if not json.loads(messages):
                sys.exit("No saved turns")
        finally:
            request("DELETE", path, cookie=cookie)
    finally:
        request("POST", "auth/logout", cookie=cookie)
    print("Local sign-in, reply and saved history verified. The test chat was removed.")


def main():
    if sys.version_info[:2] != (3,12) or not __debug__:
        sys.exit("Run python3.12 without -O.")
    os.environ.update(REVIEW_UID=str(os.getuid()), REVIEW_GID=str(os.getgid()))
    if sys.argv[1:] == ["up"]:
        sources()
        start()
    elif sys.argv[1:] == ["check"]:
        check()
    elif sys.argv[1:] == ["down"]:
        call(*COMPOSE, "down")
    else:
        sys.exit("Use stack.py up, check or down.")


if __name__ == "__main__":
    main()
