"""Read-only discovery and consent-bound installation."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import yaml

from ports import Ports, one, read
from storage import clean, lock, require, save, separate
from update import manifest

KIT = Path(__file__).resolve().parents[1]
START = {
    "app.py": "def greet(name):\n    return f'Bonjour {name}'\n",
    "tests/test_app.py": """import unittest
from app import greet


class Greeting(unittest.TestCase):
    def test_name(self):
        self.assertEqual(greet("Ada"), "Bonjour Ada")
""",
    ".github/workflows/test.yml": """name: tests
on: [pull_request]
permissions: {contents: read}
jobs:
  tests:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - run: python3 -m unittest discover -s tests -v
""",
}


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def version():
    return fingerprint([manifest(KIT / name) for name in ("squad", "templates")])


def slug(value):
    require(re.fullmatch("[a-z][a-z0-9-]{0,30}", value), "identifiant invalide")
    return value


def roots():
    root, clones = [clean(os.environ[k]) for k in ("SQUAD_REGISTRY", "SQUAD_CLONES")]
    separate(root, clones, KIT)
    for path in (root, clones):
        require(not any((p / ".git").exists() for p in (path, *path.parents)), "racine dans un dépôt")
        require(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077, "racine non privée")
    return root, clones


def installation(directory):
    pid = directory.name
    path = directory/"state.json"
    installed = path.exists()
    if not installed:
        path = directory/"plan.json"
        require(path.exists(), f"Produit inconnu {pid}, préparer avec squad init ou squad adopt")
    error = f"Registre corrompu pour {pid}, vérifier {path.name} et restaurer la sauvegarde"
    try:
        data = read(path)
    except ValueError as exc:
        raise ValueError(error) from exc
    require(isinstance(data, dict), error)
    p = data.get("plan") if installed else data
    require(isinstance(p, dict) and p.get("product_id") == pid and p.get("profile") in ("classic", "hybrid")
            and p.get("home") == str(directory/"render") and all(p.get(k) for k in ("kit", "repo", "clone", "jobs")),
            error)
    require(installed, f"Produit {pid} non installé. Examiner squad plan {pid} puis, après accord humain, "
                       f"lancer squad apply {pid} --go <empreinte approuvée>")
    require(data.get("phase") and data.get("go") == fingerprint(p), error)
    return data


def prepare(args):
    root, clones = roots()
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", args.repo),
            "owner/repo requis")
    pid = slug(args.id)
    require(all(re.fullmatch("[A-Za-z0-9-]+", x) for x in args.owner), "responsables GitHub")
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", args.branch), "branche invalide")
    return dict(product_id=pid, repo=args.repo, scope=slug(args.scope), owners=args.owner,
                server=Path("/etc/machine-id").read_text().strip(), clone=str(clean(clones / args.repo)),
                home=str(clean(root / pid / "render")), profile=args.profile, visibility=args.visibility,
                publish=args.publish, test=args.test, kit=version(), mode=args.action,
                branch=args.branch, ci=args.ci)


def inspect(port, p):
    repo = port.api()
    require(repo["full_name"] == p["repo"] and repo["default_branch"] == p["branch"], "dépôt ou branche")
    require(repo["permissions"]["push"], "accès GitHub insuffisant")
    head = port.api("/commits/" + p["branch"])["sha"]
    tree = port.api(f"/git/trees/{head}?recursive=1")
    require(not tree["truncated"], "inventaire GitHub tronqué")
    return repo, head, {f["path"]: f for f in tree["tree"]}


def render(p, out):
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in p["config"].items():
            f = Path(tmp) / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        subprocess.run([sys.executable, "-B", KIT/"squad/render.py", "--project", tmp, "--out", out,
                        "--clone", p["clone"], "--home", p["home"]], timeout=30, check=True,
                       env={**os.environ, "SQUAD_HOME": p["home"]}, stdout=subprocess.DEVNULL)


def plan(p, port=None):
    root, _ = roots()
    directory = root / p["product_id"]
    require(not (directory/"state.json").exists(), "produit déjà enregistré")
    require(not Path(p["clone"]).exists(), "clone occupé")
    existing = {}
    if p["mode"] == "adopt":
        port = port or Ports(p, "foreman")
        repo, head, existing = inspect(port, p)
        p.update(github_id=repo["id"], base=head, visibility=repo["visibility"])
        p["inventory"] = sorted(x for x in existing if "/" not in x or x.startswith(".github/workflows/"))
    files = {str(f.relative_to(KIT/"templates")): f.read_text()
             for f in (KIT/"templates").rglob("*") if f.is_file()}
    if p["mode"] == "init":
        require(p["ci"] == "tests", "CI initiale tests")
        files.update(START)
        p["test"] = "python3 -m unittest discover -s tests -v"
    profile = ".factory/project.yaml"
    if profile not in existing:
        project = yaml.safe_load(files[profile])
        require(p["test"], "indiquer --test pour un dépôt sans profil")
        project.update(repo=p["repo"], product=p["product_id"], owner=p["owners"][0], language="French",
                       bot_prefix=p["product_id"], commands={"test": p["test"]}, context="",
                       test_framework="unittest" if p["mode"] == "init" else "project tests",
                       release={"branch": p["branch"], "merge": "squash"})
        project.pop("toolchain")
        files[profile] = yaml.safe_dump(project, sort_keys=False)
    additions = sorted(set(files) - existing.keys())
    guard = ".github/workflows/factory-guard.yml"
    for name in list(files):
        require(all(existing.get(str(d), {}).get("type", "tree") == "tree" for d in Path(name).parents),
                "parent non répertoire")
        if name in existing:
            if name.startswith(".github/ISSUE_TEMPLATE/"):
                del files[name]
                continue
            blob = existing[name]
            require(blob["mode"] == "100644" and blob["size"] < 100000, "configuration non sûre")
            files[name] = base64.b64decode(port.api("/git/blobs/" + blob["sha"])["content"]).decode()
    require(files[guard] == (KIT/"templates"/guard).read_text(), "guard différent, réconcilier par PR")
    project = yaml.safe_load(files[profile])
    require(project["repo"] == p["repo"] and project["release"]["branch"] == p["branch"], "profil incompatible")
    p.update(config=files, additions=additions, permissions=[
        "GitHub contents, issues, workflows, pull requests, actions read",
        "Orca repo add, cartes de bots, SOUL, automatisations",
        "Création dépôt avec README" if p["mode"] == "init" else "PR de configuration si ajouts"])
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)/"preview"
        render(p, out)
        from team import layout
        souls, p["jobs"] = layout(p, out)
        p["bots"] = {name: settings for name, (_, settings) in souls.items()}
        p["labels"] = yaml.safe_load((out/"labels.yaml").read_text())["labels"]
    save(directory/"plan.json", p)
    return p


def show(p):
    print(json.dumps(p, ensure_ascii=False, indent=2))
    print("Go", fingerprint(p))


def checkpoint(state, phase, **values):
    state.update(phase=phase, **values)
    directory = Path(state["plan"]["home"]).parent
    save(directory/"state.json", state)
    with (directory/"journal.jsonl").open("a") as f:
        print(json.dumps([time.time(), phase, state.get("github_id"), state.get("repoId")]), file=f)


def target(port, state):
    p = state["plan"]
    repo = port.api()
    require(repo["id"] == state["github_id"] and repo["full_name"] == p["repo"]
            and repo["default_branch"] == p["branch"] and repo["visibility"] == p["visibility"],
            "identité distante modifiée")
    clone = clean(p["clone"])
    require(port.git(clone, "remote", "get-url", "origin") == f"https://github.com/{p['repo']}.git"
            and port.git(clone, "branch", "--show-current") == p["branch"]
            and port.git(clone, "rev-parse", "--show-toplevel") == str(clone), "clone incorrect")
    rows = [r for r in port.rows("repo") if r["path"] == str(clone) or r["id"] == state["repoId"]]
    require(len(rows) == 1 and rows[0]["id"] == state["repoId"] and rows[0]["path"] == str(clone),
            "repoId Orca incorrect")


def configure(port, state):
    p = state["plan"]
    clone = clean(p["clone"])
    branch = p["branch"]
    adopt = p["mode"] == "adopt"
    topic = "squad/setup-" + p["product_id"] if adopt else branch
    if not adopt and not state.get("github_id"):
        require(state["phase"] == "approved" and port.api(missing=True) is None, "création ambiguë")
        checkpoint(state, "creating")
        port.gh("repo", "create", p["repo"], "--add-readme", "--" + p["visibility"])
        checkpoint(state, "created", github_id=port.api()["id"])
    repo, head, tree = inspect(port, p)
    require(repo["id"] == state["github_id"] and repo["visibility"] == p["visibility"], "identité")
    if p["additions"]:
        if "commit" not in state:
            require((head == p["base"] if adopt else set(tree) == {"README.md"}), "plan périmé")
            entries = [dict(path=n, mode="100644", type="blob", content=p["config"][n]) for n in p["additions"]]
            base = port.api("/git/commits/" + head)["tree"]["sha"]
            new = port.api("/git/trees", "POST", dict(base_tree=base, tree=entries))
            commit = port.api("/git/commits", "POST", dict(message="chore: configure squad",
                                                          parents=[head], tree=new["sha"]))
            checkpoint(state, "prepared", commit=commit["sha"], base=head)
        ref = "/git/ref/heads/" + topic
        remote = port.api(ref, missing=True)
        if "setup_pr" not in state and (not remote or remote["object"]["sha"] != state["commit"]):
            require(head == state["base"], "base modifiée")
            if adopt:
                require(not remote, "collision de branche")
                port.api("/git/refs", "POST", dict(ref="refs/heads/" + topic, sha=state["commit"]))
            else:
                port.api("/git/refs/heads/" + branch, "PATCH", dict(sha=state["commit"], force=False))
        if adopt:
            if "setup_pr" not in state:
                prs = port.pages(f"/pulls?state=all&head={p['repo'].split('/')[0]}:{topic}")
                pr = one(prs) or port.api("/pulls", "POST", dict(title="Configure squad", head=topic, base=branch))
                checkpoint(state, "waiting-pr", setup_pr=pr["number"])
            pr = port.api("/pulls/" + str(state["setup_pr"]))
            require(pr["head"]["sha"] == state["commit"] and pr["base"]["ref"] == branch, "PR modifiée")
            if not pr["merged"]:
                require(pr["state"] == "open", "PR refusée")
                return False
    url = f"https://github.com/{p['repo']}.git"
    if not clone.exists():
        clone.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        port.git(clone.parent, "clone", "--branch", branch, url, str(clone))
    for name, content in p["config"].items():
        require(clean(clone/name).read_text() == content, "configuration modifiée")

    def find():
        return one([r for r in port.rows("repo") if r["path"] == str(clone)])
    if not find():
        port.orca("repo", "add", "--path", str(clone))
    checkpoint(state, "registered", repoId=find()["id"])
    return True


def apply(pid, go, port=None):
    root, clones = roots()
    directory = clean(root/slug(pid))
    with lock(root/".install"):
        state = read(directory/"state.json")
        p = state["plan"] if state else read(directory/"plan.json")
        require(p["product_id"] == pid and p["kit"] == version() and
                Path(p["home"]) == directory/"render" and clean(p["clone"]) == clones/p["repo"], "plan invalide")
        require(go == fingerprint(p) or (state and go is None), "Go absent ou périmé")
        require(not state or (state["phase"] != "switching" and state["go"] == fingerprint(p)), "état non approuvé")
        port = port or Ports(p, "foreman")
        if not state:
            require(not Path(p["clone"]).exists(), "clone occupé")
            for path in root.glob("*/state.json"):
                other = read(path)["plan"]
                require(other["repo"].lower() != p["repo"].lower(), "dépôt déjà géré")
            if p["mode"] == "adopt":
                repo, sha, _ = inspect(port, p)
                require((repo["id"], sha) == (p["github_id"], p["base"]), "plan périmé")
            state = dict(plan=p, github_id=p.get("github_id"), go=go)
            checkpoint(state, "approved")
        if not state.get("repoId") and not configure(port, state):
            return state["phase"]
        target(port, state)
        for name in (".factory/project.yaml", ".factory/policy.yaml", ".github/workflows/factory-guard.yml"):
            blob = port.api("/contents/" + name + "?ref=" + p["branch"])
            require(base64.b64decode(blob["content"]).decode() == p["config"][name],
                    "configuration distante modifiée")
        render(p, Path(p["home"]))
        labels = {x["name"] for x in port.pages("/labels")}
        for label in p["labels"]:
            if label["name"] not in labels:
                port.api("/labels", "POST", label)
        from team import install
        install(port, state)
        return state["phase"]
