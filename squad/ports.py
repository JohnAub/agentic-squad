"""Adapters scoped to the local Orca server and an explicit repository grant."""
import json
import os
from pathlib import Path
import subprocess

from storage import clean, require


def read(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def one(rows):
    require(len(rows) <= 1, "cible ambiguë")
    return rows[0] if rows else None


class OfferRefused(RuntimeError):
    """Orca rejected the request before a card could be sent."""


def check_offer_response(raw):
    try:
        data = json.loads(raw)
    except ValueError:
        return
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict) and data.get("ok") is False and error.get("code") in (
            "invalid_argument", "permission_denied", "runtime_access_denied"):
        raise OfferRefused("Offre refusée par Orca, vérifier les paramètres et reprendre depuis un chat de bot autorisé")


class Ports:
    def __init__(self, p, actor):
        self.repo = p["repo"]
        grant = clean(os.environ["SQUAD_GRANT"])
        require(not grant.is_relative_to(Path(p["clone"])) and
                not grant.is_relative_to(Path(p["home"]).parents[1]) and
                not any((d/".git").exists() for d in grant.parents), "secret dans un dépôt ou le registre")
        require(grant.is_file() and not grant.stat().st_mode & 0o077, "droits du grant")
        auth = read(grant)
        if actor != "foreman":
            expected = Path("/run/squad")/p["product_id"]/(actor+".json")
            require(grant == expected, "mauvaise référence du grant")
            for sibling in grant.parent.glob("*.json"):
                require(sibling == grant or not os.access(sibling, os.R_OK), "plusieurs rôles accessibles")
        for key in ("repo", "server", "scope", "product_id"):
            require(auth[key] == p[key], f"grant hors périmètre {key}")
        require(auth["actor"] == actor and auth["token"] and auth["isolated"] is True,
                "isolation ou rôle absent")
        require(Path("/etc/machine-id").read_text().strip() == p["server"], "serveur incorrect")
        self.actor = actor
        self.token = auth["token"]

    def command(self, *args, data=None, github=False, missing=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_", "GIT_", "SQUAD_"))}
        if github:
            env.update(GH_TOKEN=self.token, GH_HOST="github.com", GH_PROMPT_DISABLED="1",
                       GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        r = subprocess.run(args, text=True, capture_output=True, timeout=120, env=env, input=data)
        if args[1:4] == ("bot", "create", "--offer"):
            check_offer_response(r.stdout or r.stderr)
        if r.returncode:
            if missing and "(HTTP 404)" in r.stderr:
                return None
            raise RuntimeError(f"{args[0]} {args[1]} échec {r.returncode}, vérifier les droits et la cible")
        return r.stdout.strip()

    def api(self, path="", method="GET", body=None, missing=False):
        args = ["gh", "api", f"repos/{self.repo}{path}", "-X", method]
        if body is not None:
            args += ["--input", "-"]
        raw = self.command(*args, github=True, data=json.dumps(body) if body is not None else None,
                           missing=missing)
        return json.loads(raw) if raw else None

    def pages(self, path):
        raw = self.command("gh", "api", f"repos/{self.repo}{path}", "--paginate", "--slurp", github=True)
        return [row for page in json.loads(raw) for row in page]

    def gh(self, *args):
        return self.command("gh", *args, github=True)

    def git(self, cwd, *args):
        return self.command("git", "-c", "core.hooksPath=/dev/null", "-c",
                            "credential.helper=!gh auth git-credential", "-C", str(cwd), *args, github=True)

    def orca(self, *args, stdin=None):
        data = json.loads(self.command(os.getenv("ORCA_CLI_COMMAND", "orca-ide"), *args,
                                      "--environment", "local", "--json", data=stdin))
        if args[:3] == ("bot", "create", "--offer"):
            require(data.get("ok") is True, "réponse d’offre incertaine")
        require(data.get("ok", True), "Orca refuse la commande")
        return data.get("result", data)

    def rows(self, kind):
        result = self.orca(kind, "list")
        if isinstance(result, dict):
            require(not result.get("truncated"), "inventaire incomplet")
            result = result[{"repo": "repos", "bot": "bots", "automations": "automations"}[kind]]
        require(isinstance(result, list), "format Orca inconnu")
        return result
