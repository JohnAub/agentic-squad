#!/usr/bin/env python3
"""Render the squad for one project.

Reads the project's `.factory/project.yaml` (and `.factory/policy.yaml` if present),
fills the {{placeholders}} of the kit's bots, labels and automations, and writes
everything the foreman installs into an output directory:

    <out>/project.yaml   <out>/policy.yaml   <out>/FLOW.md
    <out>/labels.yaml    <out>/automations.yaml
    <out>/bots/<role>/SOUL.md     (role SOUL + COMMON.md, except for the foreman)

Usage: render.py --project <repo-clone> --out <dir> [--kit <kit-dir>] [--clone <path-on-server>]
Fails loudly on a missing field or an unknown placeholder: a half-rendered SOUL is
worse than no SOUL.
"""
import argparse
import pathlib
import re
import shutil
import sys
import tempfile
from storage import clean, require, exchange, lock, separate

import yaml

PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
REQUIRED = ["repo", "product", "owner", "language", "agent"]
AGENTS = ("claude", "codex")
PREFIX = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def fail(msg):
    sys.exit(f"render: {msg}")


def load_project(path):
    if not path.exists():
        fail(f"{path} not found. Copy templates/.factory/project.yaml into the repo and fill it in.")
    data = yaml.safe_load(path.read_text()) or {}
    missing = [k for k in REQUIRED if not str(data.get(k) or "").strip()]
    if missing:
        fail(f"{path}: missing {', '.join(missing)}")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", data["repo"]):
        fail(f"{path}: repo must look like owner/name, got {data['repo']!r}")
    prefix = str(data.get("bot_prefix") or "")
    if prefix and not PREFIX.fullmatch(prefix):
        fail(f"{path}: bot_prefix must be lowercase letters, digits and dashes, got {prefix!r}")
    lines = data.get("large_diff_lines", 1000)
    if isinstance(lines, bool) or not isinstance(lines, int) or lines < 1:
        fail(f"{path}: large_diff_lines must be a positive whole number, got {lines!r}")
    paths = data.get("paths", {})
    protected = paths.get("protected", [".github/", ".factory/"])
    require(isinstance(protected, list) and {".github/", ".factory/"} <= set(protected),
            "keep .github/ and .factory/ protected")
    lanes = [paths.get(k, k + "/") for k in ("tests", "specs")]
    for path in lanes + protected:
        require(re.fullmatch(r"[a-zA-Z0-9._/-]+", path) and
                not path.startswith("/") and not set(path.rstrip("/").split("/")) & {"", ".", "..", ".git"},
                "unsafe lane")
    require(all(x.endswith("/") for x in lanes), "lanes must end in /")
    separate(*(pathlib.Path(x) for x in lanes + protected))
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", data.get("support_label", "support")), "unsafe label")
    require(re.fullmatch(r"[a-zA-Z0-9_+/-]+", data.get("timezone", "UTC")), "unsafe timezone")
    require(data.get("release", {}).get("merge", "rebase") in ("merge","rebase","squash"), "unsupported merge")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", data.get("release", {}).get("branch", "main")),
            "unsafe branch")
    return data


def bot_name(p, role):
    """A role's bot name: `<bot_prefix>-<role>`, or just the role without a prefix."""
    prefix = p.get("bot_prefix") or ""
    return f"{prefix}-{role}" if prefix else role


def role_settings(p, roles):
    """Resolve once, before touching the installed squad. Models belong to one CLI."""
    for key in ("agents", "models", "fallback"):
        if not isinstance(p.get(key, {}), dict):
            fail(f"{key} must be a mapping")
        for name in p.get(key, {}):
            if name not in (AGENTS if key == "fallback" else roles):
                fail(f"{key}: unknown name {name!r}")
    agents = p.get("agents", {})
    models = p.get("models", {})
    for agent in [p["agent"], *agents.values()]:
        if agent not in AGENTS:
            fail(f"expected claude or codex, got {agent!r}")
    for source, target in p.get("fallback", {}).items():
        if target not in AGENTS or target == source:
            fail(f"fallback: {source} must point to the other agent")

    def validate_model(agent, model):
        if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*", model):
            fail(f"invalid model id {model!r}")
        if (agent == "codex" and model.startswith("claude-")) or (agent == "claude" and model.startswith("gpt-")):
            fail(f"{model!r} belongs to another agent; remove the model to use {agent}'s default")

    if "model" in p:
        validate_model(p["agent"], p["model"])
    settings = {}
    for role in roles:
        agent = agents.get(role, p["agent"])
        settings[role] = {"agent": agent}
        if role in models:
            validate_model(agent, models[role])
            settings[role]["model"] = models[role]
        elif agent == p["agent"] and "model" in p:
            settings[role]["model"] = p["model"]
    return settings


def launch_flags(settings):
    return " ".join(f"--{key} {value}" for key, value in settings.items())


def variables(p, clone, squad_home, kit):
    paths = p.get("paths") or {}
    cmds = p.get("commands") or {}
    release = p.get("release") or {}
    protected = paths.get("protected") or [".github/", ".factory/"]
    steps = [cmds.get(k) for k in ("install", "check", "test", "build") if (cmds.get(k) or "").strip()]
    return {
        "repo": p["repo"],
        "repo_name": p["repo"].split("/", 1)[1],
        "product": p["product"],
        "context": (p.get("context") or "").strip() or f"{p['product']} (no context given in .factory/project.yaml).",
        "owner": p["owner"],
        "language": p["language"],
        "timezone": p.get("timezone") or "UTC",
        "agent": p["agent"],
        "model": p.get("model", ""),
        "specs": paths.get("specs") or "specs/",
        "tests": paths.get("tests") or "tests/",
        "protected": ", ".join(f"`{x}`" for x in protected),
        "cmd_install": cmds.get("install") or "(none)",
        "cmd_check": cmds.get("check") or "(none)",
        "cmd_test": cmds.get("test") or fail("commands.test is required: the squad works test-first"),
        "cmd_build": cmds.get("build") or "(none)",
        "cmd_all": " && ".join(steps),
        "test_framework": p.get("test_framework") or "the project's test framework",
        "release_branch": release.get("branch") or "main",
        "merge": release.get("merge") or "rebase",
        "deploy": (release.get("deploy") or "").strip() or "Releases do not deploy anything.",
        "release_url": release.get("url") or "the product",
        "support_label": p.get("support_label") or "support",
        "clone": clone,
        "squad_home": squad_home,
        "kit": kit,
        "bot_prefix": p.get("bot_prefix") or "",
        "foreman": bot_name(p, "foreman"),
        "large_diff_lines": p.get("large_diff_lines", 1000),
    }


def fill(text, values, where):
    def sub(m):
        key = m.group(1)
        if key not in values:
            fail(f"{where}: unknown placeholder {{{{{key}}}}}")
        return str(values[key])

    return PLACEHOLDER.sub(sub, text)


def main():
    here = pathlib.Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", required=True, type=pathlib.Path, help="clone of the target repo")
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("--home", help="final state path during preview")
    ap.add_argument("--kit", default=str(here.parent), help="kit path, as the bots will see it")
    ap.add_argument("--clone", help="clone path, as the bots will see it (default: --project)")
    a = ap.parse_args()

    a.out = clean(a.out)
    project = clean(a.project)
    separate(a.out, project, here.parent)
    if a.clone:
        separate(clean(a.clone), clean(a.kit), clean(a.home or a.out))
    for name in ("policy.yaml", "project.yaml"):
        clean(project / ".factory" / name)
    with lock(a.out.with_name("." + a.out.name + ".lock")):
        with tempfile.TemporaryDirectory(dir=a.out.parent) as tmp:
            stage = pathlib.Path(tmp) / "render"
            if a.out.exists():
                require(not any(x.is_symlink() for x in a.out.rglob("*")), "symlink in state")
                require(not any(a.out.iterdir()) or (a.out / "project.yaml").is_file()
                        or {x.name for x in a.out.iterdir()} == {"clone"}, "unmanaged output")
                if (a.out / "project.yaml").exists():
                    require(load_project(a.out / "project.yaml")["repo"] ==
                            load_project(project / ".factory/project.yaml")["repo"], "state collision")
                shutil.copytree(a.out, stage)
            render(a, here, stage)
            exchange(stage, a.out)


def render(a, here, out):
    project_file = a.project / ".factory" / "project.yaml"
    p = load_project(project_file)
    clone = a.clone or str(a.project.resolve())
    v = variables(p, clone, a.home or str(a.out), a.kit)

    roles = sorted(d.name for d in (here / "bots").iterdir() if d.is_dir())
    settings = role_settings(p, roles)
    out.mkdir(parents=True, exist_ok=True)
    (out / "clone").write_text(clone + "\n")
    if (out / "bots").exists():
        shutil.rmtree(out / "bots")
    (out / "bots").mkdir(parents=True, exist_ok=True)

    common = (here / "bots" / "COMMON.md").read_text()
    for role, setup in settings.items():
        values = {**v, "model": "", **setup, "launch": launch_flags(setup)}
        soul = (here / "bots" / role / "SOUL.md").read_text()
        if role != "foreman":
            soul = soul.rstrip() + "\n\n" + common
        if role in ("spec", "tests", "dev"):
            backup = p.get("fallback", {}).get(setup["agent"])
            if backup:
                soul += (
                    f"\n**Worker quota**: only if Orca explicitly refuses to start the worker due to quota "
                    f"and no worker started, retry once with `--agent {backup}` and no model flag. "
                    "Keep the same task and restrictions. Never retry a running or partially completed "
                    "task. If unsure or the retry fails, escalate to a human.\n"
                )
        soul = fill(soul, values, f"bots/{role}/SOUL.md")
        (out / "bots" / bot_name(p, role)).mkdir()
        (out / "bots" / bot_name(p, role) / "SOUL.md").write_text(soul)

    for name in ("labels.yaml", "automations.yaml", "FLOW.md"):
        text = fill((here / name).read_text(), v, name)
        if name.endswith(".yaml"):
            data = yaml.safe_load(text)  # must still parse once filled
            if name == "automations.yaml":
                for auto in data["automations"]:
                    if auto["bot"] not in roles:
                        fail(f"automations.yaml: unknown bot {auto['bot']!r}")
                    auto.update(settings[auto["bot"]])
                    auto["bot"] = bot_name(p, auto["bot"])
                header = "# Rendered by squad/render.py for " + p["repo"] + ". Edit the kit, not this file.\n"
                text = header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=200)
        (out / name).write_text(text)

    policy = a.project / ".factory" / "policy.yaml"
    if not policy.exists():
        policy = here.parent / "templates" / ".factory" / "policy.yaml"
    policy_text = fill(policy.read_text(), v, "policy.yaml")
    require(isinstance(yaml.safe_load(policy_text), dict), "invalid policy")
    (out / "policy.yaml").write_text(policy_text)
    shutil.copyfile(project_file, out / "project.yaml")

    required = {s["agent"] for s in settings.values()} | set(p.get("fallback", {}).values())
    mode = "both" if len(required) == 2 else next(iter(required))
    print(f"Server: SQUAD_AGENTS={mode}. Create {v['foreman']} with {launch_flags(settings['foreman'])}.")
    print(f"Rendered {len(roles)} bots for {p['repo']} into {a.out} (bots write in {p['language']}, foreman: {v['foreman']}).")


if __name__ == "__main__":
    main()
