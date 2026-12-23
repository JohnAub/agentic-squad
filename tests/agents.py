"""Exercise the same renderer the installer and the foreman run, without an Orca account."""
from pathlib import Path
import subprocess
import sys

import yaml

kit = Path(__file__).resolve().parents[1]
project = Path(sys.argv[1]) / "agents"
out = project.with_name("agents-out")
profile = project / ".factory/project.yaml"
profile.parent.mkdir(parents=True)
template = (kit / "templates/.factory/project.yaml").read_text()


def render(text, error=None):
    profile.write_text(text)
    result = subprocess.run(
        [sys.executable, kit / "squad/render.py", "--project", project, "--out", out],
        capture_output=True, text=True, timeout=10,
    )
    if error:
        assert result.returncode and error in result.stderr, result
        return
    assert result.returncode == 0, result.stderr
    jobs = yaml.safe_load((out / "automations.yaml").read_text())["automations"]
    assert len(jobs) == 10
    for job in jobs:
        soul = (out / "bots" / job["bot"] / "SOUL.md").read_text()
        flags = "--agent " + job["agent"]
        if "model" in job:
            flags += " --model " + job["model"]
        assert f"always pass `{flags}`" in soul, job
    return result.stdout, jobs


summary, jobs = render(template)
assert "SQUAD_AGENTS=claude" in summary
default_model = yaml.safe_load(template)["model"]
assert all(j["agent"] == "claude" and j["model"] == default_model for j in jobs)

solo = yaml.safe_load(template)
solo["agent"] = "codex"
del solo["model"]
summary, jobs = render(yaml.safe_dump(solo))
assert "SQUAD_AGENTS=codex" in summary and "Create foreman with --agent codex." in summary
assert all(j["agent"] == "codex" and "model" not in j for j in jobs)

summary, jobs = render(yaml.safe_dump({**solo, "model": "gpt-test", "agents": {"foreman": "claude", "tests": "claude"}}))
assert "SQUAD_AGENTS=both" in summary and "Create foreman with --agent claude." in summary
assert "--agent claude --worktree" in (out / "bots/tests/SOUL.md").read_text()
assert "--agent codex --model gpt-test --worktree" in (out / "bots/dev/SOUL.md").read_text()

mixed = template.replace("# agents:", "agents:").replace('bot_prefix: ""', 'bot_prefix: shop')
mixed += "\nmodels: {gatekeeper: sonnet, discovery: gpt-test}\nfallback: {codex: claude}\n"
summary, jobs = render(mixed)
assert "SQUAD_AGENTS=both" in summary
assert {j["bot"] for j in jobs if j["agent"] == "codex"} == {
    "shop-discovery", "shop-dev", "shop-release", "shop-spec-review"
}
assert [j["model"] for j in jobs if j["bot"] == "shop-gatekeeper"] == ["sonnet", "sonnet"]
assert next(j["model"] for j in jobs if j["bot"] == "shop-discovery") == "gpt-test"
dev = out / "bots/shop-dev/SOUL.md"
assert "--agent codex --worktree" in dev.read_text() and "--model" not in dev.read_text()
assert "retry once with `--agent claude`" in dev.read_text()
assert "retry once" not in (out / "bots/shop-tests/SOUL.md").read_text()

for bad, error in [
    ("agents: {deev: codex}", "unknown name"),
    ("agents: {dev: unknown}", "expected claude or codex"),
    ("models: [a]", "mapping"),
    ("models: {tests: 'x --flag'}", "invalid model"),
    ("fallback: {codex: codex}", "other agent"),
    ("agents: {dev: codex}\nmodels: {dev: claude-test}", "another agent"),
]:
    render(template + "\n" + bad, error)
assert dev.exists(), "bad profiles must leave the previous render intact"
