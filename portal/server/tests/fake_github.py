"""A GitHub for the tests: the part of its API that the portal uses, on a real Git repository in a folder.

It answers with the fields and the codes of https://docs.github.com/rest, checks the key, and refuses what
GitHub refuses. So a mistake in the order or the form of a request fails here too.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

NAME = "shop/data"
KEY = "a-secret-key"
NOTHING = 204


class RefusedError(Exception):
    def __init__(self, code: int, message: str = "Not Found") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class FakeGitHub:
    folder: Path
    """A repository with the branch main."""
    address: str = ""
    pulls: list[dict] = field(default_factory=list)
    asked: list[tuple[str, str]] = field(default_factory=list)
    runs: list[dict] = field(default_factory=list)
    broken: dict[tuple[str, str], int] = field(default_factory=dict)
    """(method, end of the path) -> the code to answer with. 0: do the work, and then hang up."""

    def git(self, *arguments: str, text: str = "") -> str:
        who = ("-c", "user.name=The owner", "-c", "user.email=owner@localhost")
        command = ["git", "-C", str(self.folder), *who, *arguments]
        done = subprocess.run(command, input=text, capture_output=True, text=True, check=False)
        if done.returncode:
            raise RefusedError(404)
        return done.stdout.strip()

    # ---------------------------------------------------------------- the questions
    def answer(self, method: str, path: str, query: dict, body: dict, broken: int | None = None):
        if broken:
            raise RefusedError(broken, "Broken")
        for (verb, form), work in ROUTES.items():
            if verb == method and (found := re.fullmatch(form, path)):
                return work(self, *map(unquote, found.groups()), **({"body": body} if body else {}), **query)
        raise RefusedError(404)

    def ref(self, name):
        commit = self.git("rev-parse", "--verify", f"refs/heads/{name}")
        return {"ref": f"refs/heads/{name}", "object": {"sha": commit, "type": "commit"}}

    def contents(self, path, ref):
        return {"path": path, "sha": self.git("rev-parse", "--verify", f"{ref}:{path}")}

    def commit(self, sha):
        return {"sha": sha, "tree": {"sha": self.git("rev-parse", "--verify", f"{sha}^{{tree}}")}}

    def new_tree(self, body):
        lines = self.git("ls-tree", "-r", body["base_tree"]).splitlines()
        for item in body["tree"]:
            if set(item) != {"path", "mode", "type", "content"}:
                raise RefusedError(422, "Invalid tree info")
            blob = self.git("hash-object", "-w", "--stdin", text=item["content"])
            lines.append(f"{item['mode']} {item['type']} {blob}\t{item['path']}")
        index = self.folder / "new-index"
        command = ["git", "-C", str(self.folder), "update-index", "--add", "--index-info"]
        environment = {"GIT_INDEX_FILE": str(index), "PATH": "/usr/bin:/bin:/usr/local/bin"}
        subprocess.run(command, input="\n".join(lines) + "\n", text=True, check=True, env=environment)
        command[3:] = ["write-tree"]
        made = subprocess.run(command, capture_output=True, text=True, check=True, env=environment)
        index.unlink()
        return {"sha": made.stdout.strip()}

    def new_commit(self, body):
        parents = [part for parent in body["parents"] for part in ("-p", parent)]
        return {"sha": self.git("commit-tree", body["tree"], *parents, text=body["message"])}

    def new_ref(self, body):
        if not body["ref"].startswith("refs/heads/"):
            raise RefusedError(422, "Reference name is not valid")
        try:
            self.git("update-ref", body["ref"], body["sha"], "0" * 40)
        except RefusedError:
            raise RefusedError(422, "Reference already exists") from None
        return self.ref(body["ref"].removeprefix("refs/heads/"))

    def remove_ref(self, name):
        self.git("update-ref", "-d", f"refs/heads/{name}")
        for pull in self.pulls:
            if pull["head"]["ref"] == name:
                pull["state"] = "closed"

    def new_pull(self, body):
        head = self.ref(body["head"])["object"]["sha"]
        self.ref(body["base"])
        if any(pull["head"]["ref"] == body["head"] and pull["state"] == "open" for pull in self.pulls):
            raise RefusedError(422, "A pull request already exists")
        return self.add_pull(body["head"], head, body["title"], body["body"])

    def add_pull(self, ref, sha, title="A change", body=None, repo=NAME):
        number = len(self.pulls) + 1
        self.pulls.append(
            {
                "number": number,
                "state": "open",
                "title": title,
                "body": body,
                "html_url": f"https://github.example/{NAME}/pull/{number}",
                "created_at": f"2026-12-23T10:{number:02}:00Z",
                "merged_at": None,
                # None: the copy that it came from was deleted.
                "head": {"ref": ref, "sha": sha, "repo": repo and {"full_name": repo}},
            }
        )
        return self.pulls[-1]

    def listed(self, state, sort, direction, per_page):
        assert (state, sort, direction) == ("all", "created", "desc")
        return self.pulls[::-1][: int(per_page)]

    def files(self, number, per_page):
        head = self.pulls[int(number) - 1]["head"]["sha"]
        names = self.git("diff", "--name-only", f"main...{head}").splitlines()
        return [{"filename": name} for name in names[: int(per_page)]]

    def runs_of(self, event, per_page, head_sha):
        found = [run for run in self.runs if (run["event"], run["head_sha"]) == (event, head_sha)]
        return {"total_count": len(found), "workflow_runs": found[::-1][: int(per_page)]}

    def add_run(self, number, status, conclusion=None, workflow=1):
        self.runs.append(
            {
                "workflow_id": workflow,
                "run_number": len(self.runs) + 1,
                "event": "pull_request",
                "head_sha": self.pulls[number - 1]["head"]["sha"],
                "status": status,
                "conclusion": conclusion,
            }
        )

    def merge(self, number):
        """As one new commit, and without the branch, as GitHub can do it."""
        pull = self.pulls[number - 1]
        tree = self.commit(pull["head"]["sha"])["tree"]["sha"]
        made = self.new_commit(
            {"message": pull["title"], "tree": tree, "parents": [self.git("rev-parse", "main")]}
        )
        self.git("update-ref", "refs/heads/main", made["sha"])
        self.remove_ref(pull["head"]["ref"])
        pull["merged_at"] = "2026-12-23T12:00:00Z"


ROUTES = {
    ("GET", r"/git/ref/heads/(.+)"): FakeGitHub.ref,
    ("GET", r"/contents/(.+)"): FakeGitHub.contents,
    ("GET", r"/git/commits/(\w+)"): FakeGitHub.commit,
    ("POST", r"/git/trees"): FakeGitHub.new_tree,
    ("POST", r"/git/commits"): FakeGitHub.new_commit,
    ("POST", r"/git/refs"): FakeGitHub.new_ref,
    ("DELETE", r"/git/refs/heads/(.+)"): FakeGitHub.remove_ref,
    ("POST", r"/pulls"): FakeGitHub.new_pull,
    ("GET", r"/pulls"): FakeGitHub.listed,
    ("GET", r"/pulls/(\d+)/files"): FakeGitHub.files,
    ("GET", r"/actions/runs"): FakeGitHub.runs_of,
}


class Handler(BaseHTTPRequestHandler):
    fake: FakeGitHub
    lock = threading.Lock()

    def answer(self):
        address = urlsplit(self.path)
        key = self.headers.get("Authorization")
        self.fake.asked.append((self.command, address.path))
        if address.path.startswith("/packed/"):
            self.packed(address.path.rpartition("/")[2], key)
        elif key != f"Bearer {KEY}":
            self.send(401, {"message": "Bad credentials"})
        else:
            self.api(address)

    do_GET = do_POST = do_DELETE = answer  # noqa: N815

    def api(self, address):
        path = address.path.removeprefix(f"/repos/{NAME}")
        query = {key: values[0] for key, values in parse_qs(address.query).items()}
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
        ends = [end for verb, end in self.fake.broken if verb == self.command and path.endswith(end)]
        broken = self.fake.broken[(self.command, ends[0])] if ends else None
        if path.startswith("/tarball/"):
            version = path.rpartition("/")[2]
            self.send(302, {}, Location=f"{self.fake.address}/packed/{version}")
            return
        try:
            with self.lock:
                content = self.fake.answer(self.command, path, query, body, broken)
        except RefusedError as error:
            self.send(error.code, {"message": str(error)})
            return
        if broken is None:
            self.send({"POST": 201, "DELETE": 204}.get(self.command, 200), content)

    def packed(self, version, key):
        """Another server: it must never see the key."""
        if key is not None:
            self.send(400, {"message": "The key went to another address"})
            return
        command = ["git", "-C", str(self.fake.folder), "archive", "--format=tar.gz", "--prefix=shop-data-1/"]
        self.send(200, subprocess.run([*command, version], capture_output=True, check=True).stdout)

    def send(self, code, content, **headers):
        data = b"" if code == NOTHING else content
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        for name, value in {**headers, "Content-Length": len(data)}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def serve(fake: FakeGitHub) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (Handler,), {"fake": fake}))
    fake.address = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    return server
