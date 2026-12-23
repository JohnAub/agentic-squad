"""Freeze a reviewed candidate outside the installation. Never pull during apply."""
import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

from storage import clean, exchange, lock, require, save, separate

kit = Path(__file__).resolve().parents[1]
source = os.getenv("KIT_SOURCE", "JohnAub/agentic-squad")
local = os.getenv("KIT_FROM", "")


def manifest(root):
    files = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if name.split("/")[0] in (".git", ".kit-version") or "__pycache__" in path.parts:
            continue
        if path.is_symlink():
            require(path.resolve().is_relative_to(root), "link outside kit")
            files[name] = os.readlink(path)
        elif path.is_file():
            files[name] = [path.stat().st_mode, hashlib.sha256(path.read_bytes()).hexdigest()]
    return files


def digest(root):
    return hashlib.sha256(json.dumps(manifest(root)).encode()).hexdigest()


def download(tmp):
    url = f"https://api.github.com/repos/{source}/releases/latest"

    def curl(url):
        return subprocess.check_output(["curl", "-fsSL", "--max-time", "90", url])

    try:
        version = json.loads(curl(url))["tag_name"]
    except subprocess.CalledProcessError:
        version = "main"
    archive = tmp / "kit.tar.gz"
    archive.write_bytes(curl(f"https://codeload.github.com/{source}/tar.gz/{version}"))
    with tarfile.open(archive) as tar:
        tar.extractall(tmp / "src", filter="data")
    root, = (tmp / "src").iterdir()
    return root


def validate(candidate, tmp):
    if (state / "clone").exists():
        clone = clean((state / "clone").read_text().strip())
        separate(kit, state, clone)
        subprocess.run([sys.executable, "-B", candidate / "squad/render.py", "--project",
                        clone, "--out", tmp / "preview", "--kit", kit], check=True, timeout=30)


def update(args, tmp):
    if args.mode == "rollback":
        backup = clean(args.digest)
        require(backup.parent == kit.parent and backup.name.startswith(kit.name + ".bak-")
                and (backup / "squad/render.py").is_file(), "wrong backup")
        exchange(backup, kit)
        print("Restored. Superseded kit retained in", backup)
        return
    if args.mode == "check":
        receipt.unlink(missing_ok=True)
        new = clean(local) if local else download(tmp)
        old, nxt = manifest(kit), manifest(new)
        if old == nxt:
            print("UP TO DATE")
            return
        for name in sorted(set(old) | set(nxt)):
            if old.get(name) != nxt.get(name):
                if name.startswith("templates/.github/"):
                    print("Your repo (manual)")
                print("added" if name not in old else "removed" if name not in nxt else "changed", name)
                if name == "CHANGELOG.md" and name in old and name in nxt:
                    print(*difflib.unified_diff((kit/name).read_text().splitlines(),
                                                (new/name).read_text().splitlines()), sep="\n")
        stage = tmp / "stage"
        shutil.copytree(new, stage, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        token = digest(stage)
        if local:
            validate(stage, tmp)
        frozen = kit.with_name(kit.name + ".candidate-" + token)
        if frozen.exists():
            require(frozen.is_dir() and digest(frozen) == token, "candidate collision")
        else:
            exchange(stage, frozen)
        save(receipt, dict(old=digest(kit), new=token, source=local or source))
        print("UPDATE AVAILABLE. Go: update.sh apply", token)
        return

    plan = json.loads(receipt.read_text())
    token = plan["new"]
    require((args.digest == token or (local and not args.digest)) and digest(kit) == plan["old"]
            and plan["source"] == (local or source), "stale or absent Go")
    if local and digest(clean(local)) != token:
        raise ValueError("changed local source")
    frozen = clean(kit.with_name(kit.name + ".candidate-" + token))
    require(digest(frozen) == token, "candidate changed")
    validate(frozen, tmp)
    require(digest(frozen) == token, "candidate changed during validation")
    (frozen / ".kit-version").unlink(missing_ok=True)
    (frozen / ".kit-version").write_text(token)
    backup = kit.with_name(kit.name + ".bak-" + str(time.time_ns()))
    frozen.rename(backup)
    exchange(backup, kit)
    receipt.unlink()
    print("UPDATED", token, "backup", backup)


if __name__ == "__main__":
    state = clean(os.environ["SQUAD_HOME"])
    receipt = state / "update.json"
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["check", "apply", "rollback"], nargs="?", default="check")
    parser.add_argument("digest", nargs="?")
    try:
        separate(kit, state)
        require(not (kit / ".git").exists(), "update only an installed archive")
        with lock(kit.with_name("." + kit.name + ".update.lock")), tempfile.TemporaryDirectory(dir=kit.parent) as tmp:
            update(parser.parse_args(), Path(tmp))
    except Exception as error:
        sys.exit(f"BLOCKED: {error}")
