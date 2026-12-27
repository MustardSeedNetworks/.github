"""What <product>_program.py have in common: how one has its product save its files, and says what is in them.

They run on the computer the product runs on, where only Python's own library is. Each reads one JSON
request on standard input, so the password reaches no command line, and prints one JSON answer.
"""

from __future__ import annotations

import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.cookiejar import CookieJar
from pathlib import Path


class Program:
    """An administrator signed in to the product."""

    api = ""
    step_up = ""  # the header that a confirmation goes in

    def __init__(self, request: dict[str, object]):
        # linux: the program runs as root there, and may read the product's files.
        self.origin, self.linux, self.password = str(request["origin"]), bool(request["linux"]), str(request["password"])
        self.headers = {"Content-Type": "application/json"}
        # The certificate is the browser checks' subject.
        self.browser = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
                                                   urllib.request.HTTPCookieProcessor(CookieJar()))
        self.wait("the product does not answer", self.answers, 60)
        self.sign_in(str(request["username"]))

    def sign_in(self, username: str) -> None:
        raise NotImplementedError

    def save(self) -> None:
        raise NotImplementedError

    def files(self) -> dict[str, object]:
        """What the product has in its files, by the names that a failure shows."""
        raise NotImplementedError

    def formats(self) -> dict[str, int]:
        """The number of the format of each kind of file."""
        raise NotImplementedError

    def resumed(self) -> bool:
        """Whether what an update stopped runs again."""
        raise NotImplementedError

    def rest(self) -> None:
        """Ends what was resumed, where it would keep the next check from its work."""

    def confirmed(self, method: str, path: str, body: object) -> dict:
        """A call that the product asks the password for. Each confirmation is good for one."""
        token = self.call("POST", "auth/step-up", {"password": self.password})["token"]
        return self.call(method, path, body, **{self.step_up: token})

    def answers(self) -> bool:
        try:
            self.version()
        except OSError:
            return False
        return True

    def version(self) -> str:
        with self.browser.open(f"{self.origin}/__version", timeout=30) as answer:
            return json.load(answer)["version"]

    def call(self, method: str, path: str, body: object = None, **headers: str) -> dict:
        request = urllib.request.Request(f"{self.origin}/{self.api}{path}", method=method, headers=self.headers | headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with self.browser.open(request, timeout=30) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            said = error.read().decode()
            if error.code == 429:  # Sign-ins are limited, and the other checks sign in too.
                time.sleep(json.loads(said)["retryAfter"] + 1)
                return self.call(method, path, body, **headers)
            raise RuntimeError(f"{method} {path}: {error.code} {said[:400]}") from None

    def wait(self, what: str, done: Callable[[], bool], seconds: int = 120) -> None:
        for _ in range(seconds):
            if done():
                return
            time.sleep(1)
        raise RuntimeError(f"{what} within {seconds} seconds")


def number(path: Path, field: str = "format") -> int | None:
    """The number of the format of a JSON file, if it has one."""
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = content.get(field) if isinstance(content, dict) else None
    return found if isinstance(found, int) else None


def run(program: type[Program], *also: str) -> None:
    """also: what the program does besides saving and looking."""
    request = json.load(sys.stdin)
    answer: dict[str, object] = {}
    try:
        product = program(request)
        if request["do"] in ("save", *also):
            getattr(product, str(request["do"]))()
        answer["files"] = product.files()
        if what := request.get("resumes"):
            product.wait(f"{what} does not start", product.resumed, 60)
            answer["files"][what] = "runs"
        if product.linux:
            answer["formats"] = product.formats()
        if what:
            product.rest()
    except Exception as error:  # the caller shows it as the reason
        answer["error"] = f"{type(error).__name__}: {error}"
    print(json.dumps(answer))
