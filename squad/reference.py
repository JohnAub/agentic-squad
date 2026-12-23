import os
import subprocess
import sys
from pathlib import Path

from render import load_project
from storage import clean, require, separate

kit = Path(__file__).resolve().parents[1]
out = clean(os.environ["SQUAD_HOME"])
clone = clean(sys.argv[1])
separate(kit, out, clone)


def git(*args):
    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-C", clone, *args],
                                   text=True, timeout=90).strip()


require(git("rev-parse", "--show-toplevel") == str(clone), "wrong root")
require(not git("status", "--porcelain"), "dirty clone")
profile = clone / ".factory/project.yaml"
for file in (profile, out / "project.yaml"):
    if file.exists():
        p = load_project(clean(file))
        branch = p.get("release", {}).get("branch", "main")
        require(git("branch", "--show-current") == branch, "wrong branch")
        require(git("remote", "get-url", "origin").removesuffix(".git") in
                ("https://github.com/" + p["repo"], "git@github.com:" + p["repo"]), "wrong origin")
        expected = p["repo"], branch
if sys.argv[2] == "refresh":
    git("pull", "--ff-only", "origin", branch)
    p = load_project(clean(profile))
    require((p["repo"], p.get("release", {}).get("branch", "main")) == expected, "profile drift")
else:
    require(profile.read_bytes() == (out / "project.yaml").read_bytes(), "stale render")
