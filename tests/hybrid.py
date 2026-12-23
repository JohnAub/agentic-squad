"""Synthetic server only. No account, git remote, Orca session or token needed."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"squad"))
from flow import Flow
from mission import lane
from operations import doctor, switch, replan
from ports import Ports, read
from projects import KIT, apply, fingerprint, plan, prepare
from storage import lock
from team import routed, schedule_digest


class Server:
    def __init__(self):
        self.bots = []
        self.offers = []
        self.purposes = {}
        self.jobs = []
        self.repos = []

    def accept(self):
        for name in self.offers:
            self.bots.append({"name": name, "id": str(uuid4())})
            dest = Path(os.environ["ORCA_BOTS_DIR"])/name
            dest.mkdir(parents=True)
            (dest/"SOUL.md").write_text(self.purposes[name] + "\n")
        self.offers.clear()


class Fake:
    actor = "foreman"

    def __init__(self, p, server):
        self.p = p
        self.server = server
        self.repo = p["repo"]
        self.id = int(fingerprint(self.repo)[:6], 16)
        self.exists = p["mode"] == "adopt"
        self.labels = []
        self.comments = []
        self.votes = []
        self.refs = {}
        self.tags = []
        self.pr = self.release = None
        self.head = "a"*40
        self.issue = dict(number=2, title="Saluer", body="test", labels=[dict(name="factory:intake")])
        self.logs = "AssertionError: Hello != Bonjour AC1"
        self.work = {}
        self.merges = 0

    def rows(self, kind):
        return {"bot": self.server.bots, "automations": self.server.jobs, "repo": self.server.repos}[kind]

    def orca(self, *args, stdin=None):
        def opt(key):
            return args[args.index("--" + key)+1]
        if args[:2] == ("repo", "add"):
            self.server.repos.append(dict(path=opt("path"), id=str(self.id)))
        elif args[:2] == ("bot", "create"):
            assert "--offer" in args
            self.server.offers.append(opt("name"))
            self.server.purposes[opt("name")] = opt("purpose")
        elif args[:2] == ("automations", "create"):
            assert "--disabled" in args
            self.server.jobs.append(dict(name=opt("name"), id=opt("name"), bot=opt("bot"),
                                         prompt=opt("prompt"), precheck=opt("precheck"), enabled=False,
                                         trigger=opt("trigger"), timezone=opt("timezone"), agent=opt("agent"),
                                         **({"model": opt("model")} if "--model" in args else {})))
        elif args[:2] == ("automations", "edit"):
            next(x for x in self.server.jobs if x["id"] == args[2])["enabled"] = "--enabled" in args
        elif args[:2] == ("worktree", "create"):
            assert opt("repo") == "id:" + str(self.id) and opt("setup") == "skip"
            self.work = dict(branch=opt("branch"), base=opt("base-branch"), sha=opt("base-branch"))
            return dict(id=str(self.id) + "::" + self.p["clone"] + "-scratch")
        elif args[:2] == ("orchestration", "worker-start"):
            assert opt("worktree").startswith("id:" + str(self.id) + "::")
            assert "No other worker" in stdin and "worker-start" not in stdin
            return dict(dispatchId=self.work["branch"])
        else:
            raise AssertionError(args)

    def git(self, path, *args):
        if args[0] == "clone":
            for name, text in self.p["config"].items():
                f = Path(self.p["clone"])/name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
        elif args[0] == "remote":
            return f"https://github.com/{self.repo}.git"
        elif args[0] == "branch":
            return "main" if str(path) == self.p["clone"] else self.work["branch"]
        elif args[0] == "rev-parse":
            return str(path) if args[1] == "--show-toplevel" else self.work["sha"]
        elif args[0] == "rev-list":
            return self.work["sha"] + " " + self.work["base"]
        elif args[0] == "log":
            return self.role
        elif args[0] == "diff":
            return {"spec": "specs/2.md", "dev": "app.py", "tests": "tests/test_greet.py"}[self.role]
        elif args[0] == "push":
            branch = args[-1].split("refs/heads/")[1]
            self.refs[branch] = self.work["sha"]
            if self.pr:
                self.pr["head"]["sha"] = self.work["sha"]
        elif args[0] not in ("status", "ls-tree", "fetch"):
            raise AssertionError(args)
        return ""

    def gh(self, *args):
        if args[:2] == ("repo", "create"):
            assert not self.exists
            self.exists = True
        elif args[:2] == ("pr", "ready"):
            self.pr["draft"] = False
        elif args[0] == "api":
            return self.logs
        else:
            raise AssertionError(args)

    def pages(self, path):
        if path.startswith("/pulls?"):
            return [self.pr] if self.pr else []
        if path.endswith("/reactions"):
            return self.votes
        return {"/labels": self.labels, "/issues/2/comments": self.comments, "/tags": self.tags,
                "/issues?state=open": [self.issue], "/pulls/7/commits": [dict(commit=dict(message="feat: hi"))]}[path]

    def api(self, path="", method="GET", body=None, missing=False):
        if not path:
            if not self.exists:
                assert missing
                return None
            return dict(id=self.id, full_name=self.repo, default_branch="main", visibility="private",
                        permissions=dict(push=True))
        if path == "/commits/main":
            return dict(sha=self.head)
        if path.startswith("/contents/"):
            name = path.split("?")[0][10:]
            return dict(content=base64.b64encode(self.p["config"][name].encode()))
        if path.startswith("/git/trees/"):
            return dict(tree=[dict(path="README.md")], truncated=False)
        if path.startswith("/git/commits/"):
            return dict(tree=dict(sha=self.head))
        if path in ("/git/trees", "/git/commits"):
            return dict(sha="b"*40)
        if path.startswith("/git/ref/heads/"):
            sha = self.refs.get(path[15:])
            return dict(object=dict(sha=sha)) if sha else None
        if path == "/git/refs/heads/main":
            self.head = body["sha"]
        elif path == "/git/refs":
            if body["ref"].startswith("refs/tags/"):
                self.tags.append(dict(name=body["ref"][10:], commit=dict(sha=self.tagged)))
            else:
                self.refs[body["ref"][11:]] = body["sha"]
        elif path == "/labels":
            self.labels.append(body)
        elif path == "/issues/2":
            if body:
                self.issue.update(body)
                if "labels" in body:
                    self.issue["labels"] = [dict(name=n) for n in body["labels"]]
            return self.issue
        elif path == "/issues/2/labels":
            self.issue["labels"].extend(dict(name=n) for n in body["labels"])
        elif path == "/issues/2/comments":
            row = dict(body=body["body"], id=len(self.comments)+1, html_url="example",
                       created_at="2026", updated_at="2026", issue_url=f"/repos/{self.repo}/issues/2")
            self.comments.append(row)
            return row
        elif path.startswith("/issues/comments/"):
            return self.comments[int(path.split("/")[-1])-1]
        elif path == "/pulls":
            self.pr = dict(number=7, state="open", merged=False, mergeable=True, draft=body.get("draft", False),
                           base=dict(ref=body["base"], sha=self.head), head=dict(ref=body["head"], sha=self.refs[body["head"]],
                           repo=dict(id=self.id)), additions=5, deletions=0)
            return self.pr
        elif path == "/pulls/7":
            return self.pr
        elif path.endswith("/check-runs?per_page=100"):
            self.checked_sha = path.split("/")[2]
            runs = [dict(app=dict(slug="github-actions"), status="completed", id=9, head_sha=self.checked_sha,
                         details_url=f"https://github.com/{self.repo}/actions/runs/1/job/9",
                         name=name, conclusion="failure" if self.role == "tests" and name == "tests"
                         else "success") for name in ("tests", "guard")]
            return dict(total_count=2, check_runs=runs)
        elif path == "/actions/runs/1":
            return dict(head_sha=self.checked_sha, event="pull_request", path=".github/workflows/factory-guard.yml")
        elif path.endswith("/status"):
            return dict(total_count=0)
        elif path == "/pulls/7/merge":
            assert body["sha"] == self.pr["head"]["sha"]
            self.pr.update(merged=True, merge_commit_sha="f"*40)
            self.merges += 1
        elif path == "/git/tags":
            if getattr(self, "crash", False):
                self.crash = False
                raise InterruptedError("after merge")
            self.tagged = body["object"]
            return dict(sha="e"*40)
        elif path.startswith("/releases/tags/"):
            return self.release
        elif path == "/releases":
            self.release = dict(tag_name=body["tag_name"], draft=False, html_url="example")
        else:
            raise AssertionError(path)


class Scenario(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key in ("SQUAD_REGISTRY", "SQUAD_CLONES", "ORCA_BOTS_DIR"):
            path = Path(tmp.name)/key
            path.mkdir(mode=0o700)
            os.environ[key] = str(path)
        self.server = Server()

    def setup_product(self, pid="alpha", profile="hybrid", action="init"):
        p = prepare(SimpleNamespace(id=pid, action=action, repo=pid+"/api", server="local", scope="lab",
                                    owner=["ada"], branch="main", test="pytest", ci="tests",
                                    profile=profile, publish=True, visibility="private"))
        port = Fake(p, self.server)
        plan(p, port)
        self.assertFalse(self.server.offers)
        with self.assertRaises(ValueError):
            apply(pid, "no", port)
        result = apply(pid, fingerprint(p), port)
        if action == "adopt":
            self.assertEqual(result, "waiting-pr")
            port.pr["merged"] = True
            result = apply(pid, None, port)
        self.assertEqual(result, "waiting-cards")
        self.server.accept()
        self.assertEqual(apply(pid, None, port), "active")
        self.assertEqual(apply(pid, None, port), "active")
        state = read(Path(p["home"]).parent/"state.json")
        doctor(port, state)
        return port, state

    def vote(self, flow, content="+1"):
        port = flow.port
        port.votes = [dict(user=dict(login="ada", type="User"), id=len(port.comments),
                           content=content, created_at="2027")]
        return flow.locked(flow.decide)

    def test_cli_preview(self):
        env = dict(os.environ, PATH="/usr/bin:/bin")
        env.pop("SQUAD_GRANT", None)
        def cli(*args):
            return subprocess.run([sys.executable, KIT/"squad/squad", *args], env=env, text=True,
                                  capture_output=True, timeout=10)
        result = cli("init", "cafe", "exemple/api", "--scope", "test", "--owner", "ada")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"profile": "classic"', result.stdout)
        self.assertEqual(result.stdout.split()[-1], cli("plan", "cafe").stdout.split()[-1])
        self.assertNotEqual(cli("resume", "cafe").returncode, 0)
        self.assertFalse(cli("list").stdout)
        self.assertFalse(list(Path(os.environ["SQUAD_CLONES"]).iterdir()))

    def test_before_activation(self):
        env = os.environ.copy()
        env.pop("SQUAD_GRANT", None)

        def cli(*args):
            return subprocess.run([sys.executable, KIT/"squad/squad", *args], env=env, text=True,
                                  capture_output=True, timeout=10)

        def refused(message):
            for args in [("doctor", "alpha"), ("run", "alpha", "qualification", "--check")]:
                result = cli(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotRegex(result.stderr, "Traceback|NoneType|SQUAD_GRANT")

        refused("inconnu")
        self.assertEqual(cli("init", "alpha", "alpha/api", "--scope", "lab", "--owner", "ada",
                             "--profile", "hybrid").returncode, 0)
        state = Path(env["SQUAD_REGISTRY"])/"alpha/state.json"
        refused("squad plan alpha")
        self.assertFalse(state.exists())
        self.assertFalse(list(Path(env["SQUAD_CLONES"]).iterdir()))
        for broken in ("null", "{}", "{"):
            state.write_text(broken)
            refused("corrompu")

    def start_cards(self):
        p = prepare(SimpleNamespace(id="alpha", action="init", repo="alpha/api", scope="lab",
                                    owner=["ada"], branch="main", test=None, ci="tests",
                                    profile="hybrid", publish=False, visibility="private"))
        plan(p)
        return Fake(p, self.server), Path(p["home"]).parents[1]/"cards.json"

    def test_refused_offer(self):
        port, cards = self.start_cards()
        # Real CLI envelope, no server or chat involved.
        error = dict(ok=False, error=dict(code="invalid_argument", message="Run this from a bot's chat."))
        refusal = subprocess.CompletedProcess([], 1, json.dumps(error), "")
        original = port.orca
        names = []

        def send(*args):
            if args[:2] == ("bot", "create"):
                names.append(args[args.index("--name")+1])
                with patch("ports.subprocess.run", return_value=refusal):
                    return Ports.orca(Ports.__new__(Ports), *args)
            return original(*args)

        port.orca = send
        for go in (fingerprint(port.p), None):
            with self.assertRaises(RuntimeError):
                apply("alpha", go, port)
        self.assertEqual(names, ["scope-lab-foreman"] * 2)
        self.assertFalse(read(cards, {}))

    def test_uncertain_offer(self):
        port, cards = self.start_cards()
        original = port.orca

        def lost(*args):
            result = original(*args)
            if args[:2] == ("bot", "create"):
                raise subprocess.TimeoutExpired("orca-ide", 120)
            return result

        port.orca = lost
        with self.assertRaises(subprocess.TimeoutExpired):
            apply("alpha", fingerprint(port.p), port)
        port.orca = original
        with self.assertRaisesRegex(ValueError, "incertain"):
            apply("alpha", None, port)
        self.assertEqual(self.server.offers, ["scope-lab-foreman"])
        self.server.accept()
        soul = Path(os.environ["ORCA_BOTS_DIR"])/"scope-lab-foreman/SOUL.md"
        purpose = soul.read_text()
        soul.write_text("unrelated")
        with self.assertRaisesRegex(ValueError, "incertain"):
            apply("alpha", None, port)
        self.assertEqual(soul.read_text(), "unrelated")
        soul.write_text(purpose)
        self.assertEqual(apply("alpha", None, port), "waiting-cards")
        self.assertEqual(apply("alpha", None, port), "waiting-cards")
        self.assertEqual(len(self.server.offers), 4)
        legacy = {name: {"key": entry["key"]} for name, entry in read(cards).items()}
        cards.write_text(json.dumps(legacy))
        with self.assertRaisesRegex(ValueError, "incertain"):
            apply("alpha", None, port)
        self.server.accept()
        self.assertEqual(apply("alpha", None, port), "active")
        self.assertFalse(self.server.offers)

    def test_schedule_recovery(self):
        port, _ = self.start_cards()
        self.assertEqual(apply("alpha", fingerprint(port.p), port), "waiting-cards")
        check = subprocess.run([sys.executable, KIT/"squad/squad", "run", "alpha", "qualification", "--check"],
                               text=True, capture_output=True, timeout=10)
        self.assertEqual(check.returncode, 1)
        self.assertIn("inactif (waiting-cards)", check.stderr)
        self.server.accept()
        original = port.orca

        def lost(*args):
            result = original(*args)
            if args[:2] == ("automations", "create"):
                row = self.server.jobs[-1]
                row["precheck"] = dict(command=row["precheck"], timeoutSeconds=60)
                raise InterruptedError("lost receipt")
            return result

        port.orca = lost
        with self.assertRaises(InterruptedError):
            apply("alpha", None, port)
        port.orca = original
        self.assertEqual(len(self.server.jobs), 1)
        self.assertEqual(apply("alpha", None, port), "active")
        self.assertEqual(len(self.server.jobs), 6)
        self.assertEqual(sum(r["enabled"] for r in self.server.jobs), 5)

    def test_codex_fixture(self):
        port, _ = self.start_cards()
        cards = {name: dict(installed=True, botId=str(uuid4())) for name in port.p["bots"]}
        bots = [dict(name=name, id=card["botId"]) for name, card in cards.items()]
        for job in port.p["jobs"]:
            job.pop("model", None)
            job["agent"] = "codex"
            uid = cards[job["bot"]]["botId"]
            row = dict(id=str(uuid4()), name=job["name"], prompt=job["prompt"], enabled=job["enabled"],
                       bot=dict(botId=uid, runsIn="new", agentSetup=dict(agent="codex"), resultsTo="chat"),
                       precheck=dict(command=job["precheck"], timeoutSeconds=60),
                       timezone="Europe/Paris", rrule=job["trigger"])
            payload = dict(ok=True, result=dict(automations=[row]))
            client = Ports.__new__(Ports)
            with patch.object(client, "command", return_value=json.dumps(payload)):
                self.assertEqual(schedule_digest(client.rows("automations")[0], job, bots, cards),
                                 schedule_digest(job, job, bots, cards))

    def test_orca_automations(self):
        port, state = self.setup_product()
        before = doctor(port, state)
        for row in self.server.jobs:
            uid = next(bot["id"] for bot in self.server.bots if bot["name"] == row["bot"])
            setup = {key: row.pop(key) for key in ("agent", "model") if key in row}
            row.update(bot=dict(botId=uid, runsIn="new", agentSetup=setup, resultsTo="chat"),
                       precheck=dict(command=row["precheck"], timeoutSeconds=60), rrule=row.pop("trigger"))
        self.assertEqual(before, doctor(port, state))
        self.assertEqual(apply("alpha", None, port), "active")
        self.assertEqual(len(self.server.jobs), 6)
        row = self.server.jobs[1]
        directory = Path(port.p["home"]).parent
        for obj, key, value in [(row["precheck"], "command", "exit 0"), (row["precheck"], "timeoutSeconds", 61),
                                (row["bot"], "botId", str(uuid4())), (row["bot"], "runsIn", "chat"),
                                (row["bot"], "resultsTo", "none"), (row["bot"]["agentSetup"], "agent", "codex"),
                                (row["bot"]["agentSetup"], "model", "different"), (row, "enabled", False),
                                (row, "timezone", "UTC"), (row, "rrule", "* * * * *"), (row, "prompt", "bad"),
                                (row, "executionTargetId", "remote"), (row, "projectId", "elsewhere")]:
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                with self.assertRaises(ValueError):
                    doctor(port, state)
                with self.assertRaises(ValueError):
                    replan(directory, state, port, SimpleNamespace(publication=None, go=None))
                with self.assertRaises(ValueError):
                    apply("alpha", None, port)
        self.assertEqual(before, doctor(port, state))
        args = SimpleNamespace(publication="off", go=None)
        with redirect_stdout(StringIO()) as buf:
            replan(directory, state, port, args)
            args.go = buf.getvalue().split()[-1]
            replan(directory, state, port, args)
        self.assertEqual(apply("alpha", None, port), "active")
        self.assertEqual(sum(r["enabled"] for r in self.server.jobs), 5)

    def test_pilot(self):
        port, state = self.setup_product()
        directory = Path(port.p["home"]).parent
        args = SimpleNamespace(publication="off", go=None)
        buf = StringIO()
        with redirect_stdout(buf):
            replan(directory, state, port, args)
            args.go = buf.getvalue().split()[-1]
            replan(directory, state, port, args)
        apply("alpha", None, port)
        self.assertEqual(sum(row["enabled"] for row in self.server.jobs), 5)
        self.assertEqual(len(self.server.jobs), 6)

    def test_pipeline(self):
        port, state = self.setup_product()
        self.assertEqual(len(self.server.jobs), 6)
        root = Path(port.p["clone"])
        subprocess.run(["python3", "-m", "unittest", "discover", "-s", "tests"], cwd=root, check=True, timeout=10)
        flow = Flow(port, state, 2)
        flow.locked(flow.qualify, "critères")
        port.issue["labels"].append(dict(name="human:go"))
        self.assertEqual(flow.locked(flow.decide), "waiting")
        port.votes = [dict(user=dict(login="mallory", type="User"), content="+1")]
        self.assertEqual(flow.locked(flow.decide), "waiting")
        self.vote(flow)
        with self.assertRaises(ValueError):
            flow.locked(flow.decide)

        def work(role, verdict="pass"):
            flow.locked(flow.dispatch)
            with self.assertRaises(ValueError):
                flow.locked(flow.dispatch)
            port.role = role
            if role in ("dev", "spec", "tests"):
                port.work["sha"] = fingerprint(port.work)[:40]
            result = dict(flow.t["active"], verdict=verdict, evidence="manual review", rules=[],
                          sha=port.work["sha"], red=dict(actual="Hello", expected="Bonjour", criterion="AC1"))
            self.assertEqual(role, result["role"])
            if role == "tests":
                port.logs = "ImportError"
                with self.assertRaises(ValueError):
                    flow.locked(flow.result, result)
                port.logs = "AC1 AssertionError: Hello != Bonjour"
            if role == "tests":
                return flow.locked(flow.resume)
            return flow.locked(flow.result, result)

        work("spec")
        self.assertEqual(work("spec-review", "changes"), "spec-changes")
        work("spec")
        work("spec-review")
        flow.locked(flow.gate, "spec vérifiée")
        self.vote(flow)
        work("tests")
        work("dev")
        self.assertEqual(work("review", "changes"), "ready-for-dev")
        work("dev")
        work("review")
        flow.locked(flow.gate, "release vérifiée")
        old = port.pr["head"]["sha"]
        port.pr["head"]["sha"] = "0"*40
        with self.assertRaises(ValueError):
            self.vote(flow)
        port.pr["head"]["sha"] = old
        self.vote(flow)
        state["plan"]["publish"] = False
        with self.assertRaises(ValueError):
            flow.locked(flow.release, "notes")
        state["plan"]["publish"] = True
        port.votes.append(dict(port.votes[0], content="-1", id=9999))
        with self.assertRaises(ValueError):
            flow.locked(flow.release, "notes")
        port.votes.pop()
        port.crash = True
        with self.assertRaises(InterruptedError):
            flow.locked(flow.release, "notes")
        self.assertEqual(flow.locked(flow.release, "notes"), "released")
        self.assertEqual((port.merges, port.tagged, port.release["tag_name"]), (1, "f"*40, "v0.1.0"))

    def test_isolation(self):
        first = self.setup_product()
        second = self.setup_product("beta")
        self.assertEqual((len(self.server.jobs), len(self.server.bots)), (12, 6))

        def qualify(pair):
            flow = Flow(*pair, 2)
            with lock(flow.path.with_suffix(".lock")), self.assertRaises(BlockingIOError):
                flow.locked(flow.qualify, "collision")
            flow.locked(flow.qualify, pair[0].repo)
            return flow
        with ThreadPoolExecutor(2) as pool:
            a, b = list(pool.map(qualify, (first, second)))
        self.assertNotEqual(a.path, b.path)
        self.assertEqual(self.vote(a, "-1"), "refused")
        self.assertEqual(self.vote(b), "ready-for-spec")
        first[0].actor = "po"
        os.environ["SQUAD_HOME"] = second[0].p["home"]
        with self.assertRaises(ValueError):
            routed(*first, "qualification")

    def test_adopt_and_migrate(self):
        port, state = self.setup_product(profile="classic", action="adopt")
        self.assertEqual(len(self.server.jobs), 10)
        directory = Path(port.p["home"]).parent

        def change(action):
            state = read(directory/"state.json")
            buf = StringIO()
            with redirect_stdout(buf):
                switch(directory, state, port, action, None)
            switch(directory, state, port, action, buf.getvalue().split()[-1])
        with self.assertRaises(ValueError):
            change("migrate")
        port.issue["labels"] = []
        change("migrate")
        self.assertFalse(any(x["enabled"] for x in self.server.jobs))
        self.server.accept()
        apply("alpha", None, port)
        self.assertEqual(sum(x["enabled"] for x in self.server.jobs), 5)
        change("rollback")
        self.assertEqual(sum(x["enabled"] for x in self.server.jobs), 10)

    def test_invalid_plan_and_drift(self):
        port, state = self.setup_product()
        with self.assertRaises(ValueError):
            apply("alpha", "different", port)
        self.server.jobs[0]["enabled"] = False
        with self.assertRaises(ValueError):
            doctor(port, state)
        port.actor = "po"
        os.environ["SQUAD_HOME"] = port.p["home"]
        state["repoId"] = "elsewhere"
        with self.assertRaises(ValueError):
            routed(port, state, "qualification")

    def test_atomic(self):
        port, state = self.setup_product()
        home = Path(port.p["home"])
        old = (home/"policy.yaml").read_bytes()
        port.p["config"][".factory/policy.yaml"] = "{{unknown}}"
        from projects import render
        with self.assertRaises(subprocess.CalledProcessError):
            render(port.p, home)
        self.assertEqual((home/"policy.yaml").read_bytes(), old)

    def test_forbidden(self):
        def git(command, *args):
            return {"rev-list": "new old", "log": "dev", "diff": "tests/changed.py"}[command]
        with self.assertRaises(ValueError):
            lane(git, "old", "new", "dev", dict(protected=[".github/"], specs="specs/", tests="tests/"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
