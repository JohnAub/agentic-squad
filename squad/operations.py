"""Non-destructive diagnostics and reversible changes of scheduler ownership."""
import base64
from copy import deepcopy
import os
from pathlib import Path
import time
import tempfile

from ports import Ports, read
from projects import checkpoint, fingerprint, render, roots, show, target, version
from storage import clean, lock, require, save
from team import install, layout, registry, render_digest


def inventory(port, state):
    target(port, state)
    p = state["plan"]
    rows = registry(port)
    jobs = {}
    for name, uid in state.get("jobs", {}).items():
        row = rows[name]
        require(row["id"] == uid, "automatisation réaffectée")
        jobs[name] = dict(id=uid, enabled=row["enabled"], digest=fingerprint([row["prompt"], row["precheck"]]))
    topics = {}
    for issue in port.pages("/issues?state=open"):
        labels = sorted(x["name"] for x in issue["labels"] if x["name"].startswith(("factory:", "human:")))
        if labels:
            topics[str(issue["number"])] = labels
    home = Path(p["home"])
    return dict(product=p["product_id"], repo=p["repo"], profile=p["profile"], phase=state["phase"],
                github_id=state["github_id"], repoId=state["repoId"], jobs=jobs, topics=topics,
                tickets={path.stem: read(path).get("active") for path in (home.parent/"tickets").glob("*.json")},
                kit=version(), go=state["go"])


def doctor(port, state):
    p = state["plan"]
    require(fingerprint(p) == state["go"] and p["kit"] == version(), "plan ou kit modifié")
    if not state.get("repoId"):
        return dict(phase=state["phase"], setup_pr=state.get("setup_pr"), github_id=state.get("github_id"))
    report = inventory(port, state)
    home = Path(p["home"])
    for name, text in p["config"].items():
        if name.startswith(".factory/") or "factory-guard" in name:
            require(clean(Path(p["clone"])/name).read_text() == text, "dérive locale " + name)
            blob = port.api("/contents/" + name + "?ref=" + p["branch"])
            require(base64.b64decode(blob["content"]).decode() == text, "dérive distante " + name)
    if state["phase"] == "active":
        require(state.get("render_digest") == render_digest(home), "dérive rendu")
        souls, jobs = layout(p, home)
        for job in jobs:
            row = report["jobs"][job["name"]]
            require(row["enabled"] == job["enabled"] and
                    row["digest"] == fingerprint([job["prompt"], job["precheck"]]), "dérive planning")
        for name, (text, _) in souls.items():
            dest = clean(Path(os.getenv("ORCA_BOTS_DIR", Path.home()/".orca/bots"))/name/"SOUL.md")
            require(dest.read_text() == text, "dérive bot " + name)
    return report


def switch(directory, state, port, action, go):
    backup = directory/"classic.json"
    previous = read(backup)
    rollback = action == "rollback"
    require(state["plan"]["profile"] == ("hybrid" if rollback else "classic"), "profil incompatible")
    if rollback:
        require(previous and previous["github_id"] == state["github_id"], "sauvegarde absente")
    else:
        require(state["phase"] == "active", "Classic incomplet")
    plan = dict(action=action, current=doctor(port, state), backup=str(backup),
                desired="classic" if rollback else "hybrid", publication=False)
    if not go:
        show(plan)
        return
    require(fingerprint(plan) == go, "inventaire modifié")
    report = plan["current"]
    require(not report["topics"] and not any(report["tickets"].values()) and
            not (directory/"publishing.json").exists(), "attentes ou travaux à terminer avant bascule")
    if not rollback:
        save(backup, state)
    save(directory/f"snapshot-{time.time_ns()}.json", state)
    checkpoint(state, "switching", change=plan)
    finish_switch(directory, state, port)


def finish_switch(directory, state, port):
    plan = state["change"]
    target(port, state)
    rows = registry(port)
    for name, row in plan["current"]["jobs"].items():
        require(rows[name]["id"] == row["id"], "mauvais planning")
        if rows[name]["enabled"]:
            port.orca("automations", "edit", row["id"], "--disabled")
    current = inventory(port, state)
    require(not current["topics"] and not any(row["enabled"] for row in current["jobs"].values()),
            "bascule suspendue")
    if plan["action"] == "rollback":
        previous = read(directory/"classic.json")
        save(directory/"hybrid.json", state)
        state = previous
    else:
        state = deepcopy(state)
        state["plan"].update(profile="hybrid", publish=False)
        souls, state["plan"]["jobs"] = layout(state["plan"], directory/"render")
        state["plan"]["bots"] = {name: settings for name, (_, settings) in souls.items()}
        state["go"] = fingerprint(state["plan"])
        state["jobs"] = (read(directory/"hybrid.json") or {}).get("jobs", {})
    save(directory/"plan.json", state["plan"])
    checkpoint(state, "registered")
    install(port, state)


def replan(directory, state, port, args):
    """Re-pin a compatible kit or change the pilot switch without provisioning a second team."""
    old = state["plan"]
    require(state["phase"] == "active" and state["go"] == fingerprint(old), "état non approuvé")
    current = inventory(port, state)
    p = deepcopy(old)
    p["kit"] = version()
    if args.publication:
        require(p["profile"] == "hybrid", "option Hybrid")
        p["publish"] = args.publication == "on"
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)/"preview"
        render(p, home)
        souls, p["jobs"] = layout(p, home)
        require(all((Path(old["home"])/"bots"/name/"SOUL.md").read_text() == text
                    for name, (text, _) in souls.items()) if p["profile"] == "classic" else True,
                "SOUL Classic incompatible, revenir au kit précédent")
    require([{**j, "enabled": False} for j in p["jobs"]] ==
            [{**j, "enabled": False} for j in old["jobs"]], "planning incompatible")
    plan = dict(previous=current, desired=p)
    if not args.go:
        show(plan)
        return
    require(args.go == fingerprint(plan) and not any(current["tickets"].values()) and
            not (directory/"publishing.json").exists(), "plan périmé ou mission en cours")
    save(directory/f"snapshot-{time.time_ns()}.json", state)
    save(directory/"plan.json", p)
    checkpoint(state, "registered", plan=p, go=fingerprint(p))
    print("Plan enregistré, lancer squad resume", p["product_id"])


def operate(args):
    root, _ = roots()
    directory = clean(root/args.id)
    with lock(root/".install"):
        state = read(directory/"state.json")
        port = Ports(state["plan"], "foreman")
        if args.action == "sync":
            return replan(directory, state, port, args)
        if args.action == "doctor":
            return doctor(port, state)
        if args.action == "resume":
            require(state["phase"] == "switching", "aucune bascule")
            return finish_switch(directory, state, port)
        return switch(directory, state, port, args.action, args.go)
