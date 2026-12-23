"""Human checkpoints use authenticated reactions on an immutable challenge."""
import time
import re
import secrets

from mission import Ticket, checks
from ports import one, read
from projects import fingerprint
from storage import lock, require, save


class Flow(Ticket):
    def subject(self):
        base = self.pull()["base"]["sha"] if self.t.get("pr") else self.api("/commits/" + self.p["branch"])["sha"]
        return dict(repo=self.state["github_id"], issue=self.n, pr=self.t.get("pr"), base=base,
                    sha=self.t.get("sha"), topic=fingerprint([self.issue_data[k] for k in ("title", "body")]),
                    policy=fingerprint((self.home/"policy.yaml").read_text()))

    def request(self, rule, nxt, detail):
        subject = self.subject()
        nonce = self.t.get("challenge", secrets.token_hex(16))
        self.store(challenge=nonce)
        text = (f"### 🛡️ Décision humaine · {rule}\n{detail}\n\n"
                f"{self.p['repo']} #{self.n} · PR {subject['pr']} · {subject['sha']} · {nonce}\n"
                f"Réagissez ici 👍 pour {nxt}, 👎 pour refuser et fermer. Une seule décision.")
        path = self.issue + "/comments"
        comment = one([c for c in self.port.pages(path) if c["body"] == text])
        if not comment:
            comment = self.api(path, "POST", {"body": text})
        self.store(waiting=dict(subject=subject, rule=rule, next=nxt, id=comment["id"], text=text,
                                expires=time.time() + 7 * 86400,
                                created=comment["created_at"]))
        return self.transition("needs-human", "Décision attendue sur " + comment["html_url"])

    def proof(self, req):
        require(time.time() < req["expires"] and req["subject"] == self.subject(), "décision périmée")
        path = f"/issues/comments/{req['id']}"
        comment = self.api(path)
        require(comment["body"] == req["text"] and comment["updated_at"] == req["created"] and
                comment["issue_url"].endswith(f"/repos/{self.p['repo']}{self.issue}"), "demande altérée")
        votes = [r for r in self.port.pages(path + "/reactions") if r["content"] in ("+1", "-1")
                 and r["user"]["type"] == "User" and r["user"]["login"] in self.p["owners"]
                 and r["created_at"] >= req["created"]]
        return one(votes)

    def decide(self):
        require(self.stage() == self.t["stage"] == "needs-human", "aucune décision attendue")
        if self.t.get("pr"):
            self.pull()
        req = self.t["waiting"]
        vote = self.proof(req)
        if not vote:
            return "waiting"
        history = self.t.setdefault("history", [])
        require(not any(x["vote"]["id"] == vote["id"] for x in history), "décision rejouée")
        evidence = dict(request=req, vote=vote)
        history.append(evidence)
        self.t.pop("challenge")
        del self.t["waiting"]
        if vote["content"] == "-1":
            if self.t.get("pr"):
                self.api("/pulls/" + str(self.t["pr"]), "PATCH", dict(state="closed"))
            self.api(self.issue, "PATCH", dict(state="closed", state_reason="not_planned"))
            return self.transition("refused", "Refus de " + vote["user"]["login"])
        if req["rule"] == "product-go-no-go":
            self.t["product_go"] = evidence
        if req["rule"] == "release":
            self.t["release_go"] = evidence
        return self.transition(req["next"], "Go de " + vote["user"]["login"])

    def qualify(self, brief):
        require(self.stage() == "intake" and not self.t.get("product_go") and brief.strip(), "hors intake")
        self.store(brief=brief)
        return self.request("product-go-no-go", "ready-for-spec", brief)

    def gate(self, assessment):
        require(self.stage() == self.t["stage"] == "gate" and assessment.strip(), "checkpoint incorrect")
        pr = self.pull()
        detail = assessment + "\n" + ", ".join(self.t["rules"])
        if pr["additions"] + pr["deletions"] > self.project.get("large_diff_lines", 1000):
            detail += "\nlarge-diff"
        if self.t["gate"] == "spec":
            return self.request("spec", "ready-for-tests", detail)
        checks(self.port, self.p, self.t["sha"])
        return self.request("release", "ready-to-release", detail)

    def release(self, notes):
        require(self.p["publish"] and self.stage() == self.t["stage"] == "ready-to-release",
                "publication désactivée ou non autorisée")
        with lock(self.home.parent/"release.lock"):
            pending = self.home.parent/"publishing.json"
            require(read(pending, self.n) == self.n, "publication précédente à terminer")
            pr = self.pull()
            sha = self.t["sha"]
            evidence = self.t["release_go"]
            if not pr["merged"]:
                require(self.proof(evidence["request"]) == evidence["vote"], "Go révoqué")
                require(pr["mergeable"] and pr["state"] == "open" and (notes.strip() or self.t.get("notes")), "PR non publiable")
                if pr["draft"]:
                    self.port.gh("pr", "ready", str(pr["number"]), "-R", self.p["repo"])
                pr = self.pull()
                require(not pr["draft"] and pr["mergeable"], "PR non prête")
                checks(self.port, self.p, sha)
                if "version" not in self.t:
                    versions = [tuple(map(int, tag["name"][1:].split("."))) for tag in self.port.pages("/tags")
                                if re.fullmatch(r"v\d+\.\d+\.\d+", tag["name"])]
                    a, b, c = max(versions, default=(0, 0, 0))
                    commits = self.port.pages(f"/pulls/{pr['number']}/commits")
                    minor = any(re.match(r"feat(\(.*?\))?:", x["commit"]["message"]) for x in commits)
                    self.store(version=f"v{a}.{b+1}.0" if minor else f"v{a}.{b}.{c+1}", notes=notes)
                save(pending, self.n)
                require(self.proof(evidence["request"]) == evidence["vote"], "Go modifié")
                self.store(merging=sha)
                self.api(f"/pulls/{pr['number']}/merge", "PUT",
                         dict(sha=sha, merge_method=self.project["release"].get("merge", "rebase")))
                pr = self.pull()
            require(pr["merged"] and self.t.get("merging") == sha and pr["merge_commit_sha"], "fusion non confirmée")
            merged, tag = pr["merge_commit_sha"], self.t["version"]
            tags = {x["name"]: x["commit"]["sha"] for x in self.port.pages("/tags")}
            if tag not in tags:
                obj = self.api("/git/tags", "POST", dict(tag=tag, message=self.t["notes"],
                                                         object=merged, type="commit"))
                self.api("/git/refs", "POST", dict(ref="refs/tags/" + tag, sha=obj["sha"]))
                tags = {x["name"]: x["commit"]["sha"] for x in self.port.pages("/tags")}
            require(tags[tag] == merged, "tag divergent")
            url = "/releases/tags/" + tag
            if not self.api(url, missing=True):
                self.api("/releases", "POST", dict(tag_name=tag, name=tag, body=self.t["notes"]))
            release = self.api(url)
            require(release["tag_name"] == tag and not release["draft"], "release non confirmée")
            self.store(merged=merged, release=release["html_url"])
            result = self.transition("released", f"Publié {tag} · {release['html_url']}")
            return result

    def discover(self, data):
        import json
        item = json.loads(data)
        label = self.project.get("support_label", "support")
        require(label in self.labels and label + ":triaged" not in self.labels, "feedback déjà traité")
        marker = f"<!-- feedback-{self.n} -->"
        if item.get("reason"):
            text = item["reason"]
        else:
            require(item["title"].strip() and item["body"].strip(), "preuves requises")
            match = one([i for i in self.port.pages("/issues?state=all") if marker in (i["body"] or "")])
            topic = match or self.api("/issues", "POST", dict(title=item["title"],
                                     body=item["body"] + "\n" + marker, labels=["factory:intake"]))
            text = "Voir #" + str(topic["number"])
        if not any(marker in c["body"] for c in self.port.pages(self.issue + "/comments")):
            self.api(self.issue + "/comments", "POST", dict(body=text + "\n" + marker))
        self.api(self.issue + "/labels", "POST", dict(labels=[label + ":triaged"]))
        return text
