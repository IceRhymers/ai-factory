"""Your browser, on the fake GitHub: it follows aif's pages for the App's
manifest flow, and clicks Create and Install as you would."""

import html
import http.client
import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from fakes.github import FakeGitHub


@dataclass
class Browser:
    """Your browser on the fake GitHub, as `login`. It follows aif's pages,
    and clicks Create on GitHub's page for the App, and Install on its
    install page, unless told not to."""

    github: FakeGitHub
    login: str = "alice"
    create: bool = True
    name: str | None = None
    """The App's name, if you change the manifest's on GitHub's page."""
    install: bool = True
    account: str | None = None
    """Where you install the App, if not where the page suggests."""
    selection: str = "selected"
    request: bool = False
    """Whether the organisation's owners must approve your installs."""
    later: float | None = None
    """Seconds after the install page opens that you click Install."""
    opened: list[str] = field(default_factory=list)
    """What aif opened."""
    pages: list[tuple[str, int]] = field(default_factory=list)
    """The flow's pages that loaded, by path, with their status."""
    clicks: list[threading.Timer] = field(default_factory=list)

    def __call__(self, url: str) -> None:
        self.opened.append(url)
        self._visit(url)

    def wait(self) -> None:
        for click in self.clicks:
            click.join()

    def _visit(self, url: str) -> None:
        if url.startswith("http://127.0.0.1:"):
            self._flow(url)
        elif url.startswith("https://github.com/apps/"):
            self._install_page(url)
        else:
            raise AssertionError(f"the browser can't show {url}")

    def _flow(self, url: str) -> None:
        body, location = self._get(url)
        if location is not None:
            self._visit(location)
            return
        form = re.search(r'<form method="post" action="([^"]*)">', body)
        value = re.search(r'name="manifest" value="([^"]*)"', body)
        if form is None or value is None:
            return
        action = urlsplit(html.unescape(form[1]))
        manifest = json.loads(html.unescape(value[1]))
        org = re.fullmatch(r"/organizations/([^/]+)/settings/apps/new", action.path)
        assert org is not None or action.path == "/settings/apps/new", action
        if not self.create:
            return
        code = secrets.token_hex(8)
        self.github.manifests[code] = (org[1] if org else self.login, self.name or manifest["name"])
        self.github.posted[code] = manifest
        state = parse_qs(action.query)["state"][0]
        self._flow(f"{manifest['redirect_url']}?{urlencode({'code': code, 'state': state})}")

    def _install_page(self, url: str) -> None:
        parts = urlsplit(url)
        slug = re.fullmatch(r"/apps/([^/]+)/installations/new/permissions", parts.path)
        assert slug is not None, url
        app = self.github.app_named(slug[1])
        assert app is not None
        query = parse_qs(parts.query)
        target = int(query["suggested_target_id"][0])
        suggested = next(a.login for a in self.github.accounts.values() if a.id == target)
        account = self.account or suggested
        ids = {int(i) for i in query.get("repository_ids[]", [])}
        repos = [r.data["full_name"] for r in self.github.repos.values() if r.data["id"] in ids]
        state = query.get("state", [""])[0]

        def click() -> None:
            params: dict[str, Any] = {"setup_action": "request", "state": state}
            if not self.request:
                installed = self.github.install(app.id, account, repos, selection=self.selection)
                params = {"installation_id": installed, "setup_action": "install", "state": state}
            if app.setup_url is not None:
                self._get(f"{app.setup_url}?{urlencode(params)}")

        if not self.install:
            return
        if self.later is None:
            click()
            return
        timer = threading.Timer(self.later, click)
        timer.daemon = True
        self.clicks.append(timer)
        timer.start()

    def _get(self, url: str) -> tuple[str, str | None]:
        """The page's body and where it redirects to."""
        parts = urlsplit(url)
        connection = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=10)
        try:
            target = parts.path or "/"
            connection.request("GET", f"{target}?{parts.query}" if parts.query else target)
            response = connection.getresponse()
            body = response.read().decode()
        except ConnectionRefusedError:
            self.pages.append((parts.path, 0))
            return "", None
        finally:
            connection.close()
        self.pages.append((parts.path, response.status))
        return body, response.getheader("Location")
