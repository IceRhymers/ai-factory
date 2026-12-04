"""Providers for the plan and apply tests: one that plans a list of names
against a set it keeps, and two that plan against the fakes."""

from dataclasses import dataclass, field

from ai_factory.errors import AifError
from ai_factory.provision.context import Context, Waiting
from ai_factory.provision.model import Action, Change, Resource


@dataclass
class Listed:
    """Wants `want`, has `have`: creates what is missing, deletes what the
    spec dropped. A name in `asks` waits on someone else in the plan; one in
    `refused` turns out to while it is applied; one in `broken` fails."""

    name: str
    kind: str
    want: list[str] = field(default_factory=list)
    have: set[str] = field(default_factory=set)
    needs: tuple[str, ...] = ()
    detail: str = ""
    later: list[str] = field(default_factory=list)
    asks: dict[str, str] = field(default_factory=dict)
    refused: set[str] = field(default_factory=set)
    broken: set[str] = field(default_factory=set)
    log: list[str] = field(default_factory=list)
    plans: int = 0

    def plan(self, ctx: Context) -> list[Change]:
        self.plans += 1
        rows = []
        for name in self.want:
            resource = Resource(self.name, self.kind, name)
            if name in self.have:
                rows.append(Change(resource, "no-op"))
            elif name in self.asks:
                rows.append(
                    Change(
                        resource,
                        "waiting",
                        "needs an admin (below)",
                        request=self.asks[name],
                        link=f"https://example.com/{name}",
                    )
                )
            else:
                rows.append(Change(resource, "create", self.detail))
        rows += [
            Change(Resource(self.name, self.kind, name), "delete")
            for name in sorted(self.have - set(self.want))
        ]
        rows += [
            Change(Resource(self.name, f"{self.kind}s", name), "later", later="M4")
            for name in self.later
        ]
        return rows

    def apply(self, ctx: Context, change: Change) -> None:
        name = change.resource.name
        self.log.append(f"{change.action} {self.name} {name}")
        if name in self.broken:
            raise AifError(f"can't make {name}", "fix it")
        if name in self.refused:
            raise Waiting(f"ask an owner to make {name}", f"https://example.com/{name}")
        if change.action == "create":
            self.have.add(name)
            ctx.state.put(self.name, self.kind, name, {"id": len(self.have)})
        elif change.action == "delete":
            self.have.discard(name)
            ctx.state.remove(self.name, self.kind, name)


@dataclass
class Repos:
    """The factory's two repos, on the fake GitHub."""

    name: str = "github"
    needs: tuple[str, ...] = ()

    def plan(self, ctx: Context) -> list[Change]:
        rows = []
        for repo in (ctx.spec.repos.factory.name, ctx.spec.repos.monorepo.name):
            found = ctx.clients.github.repo(repo)
            resource = Resource(self.name, "repo", repo)
            if found is None:
                rows.append(Change(resource, "create", "private"))
            else:
                ctx.state.put(self.name, "repo", repo, {"id": found["id"]})
                rows.append(Change(resource, "no-op"))
        return rows

    def apply(self, ctx: Context, change: Change) -> None:
        made = ctx.clients.github.create_repo(change.resource.name, in_org=True)
        ctx.state.put(self.name, "repo", change.resource.name, {"id": made["id"]})


@dataclass
class Projects:
    """The factory's projects, one per repo it has, on the fake Omnigent
    server: so it plans again once the repos exist."""

    name: str = "omnigent"
    needs: tuple[str, ...] = ("github",)

    def plan(self, ctx: Context) -> list[Change]:
        have = {p["name"] for p in ctx.clients.omnigent.projects()}
        prefix = ctx.spec.omnigent.project_prefix
        rows = []
        for repo in (ctx.spec.repos.factory.name, ctx.spec.repos.monorepo.name):
            if ctx.state.get("github", "repo", repo) is None:
                continue
            title = f"{prefix} · {repo.partition('/')[2]}"
            action: Action = "no-op" if title in have else "create"
            rows.append(Change(Resource(self.name, "project", title), action))
        return rows

    def apply(self, ctx: Context, change: Change) -> None:
        made = ctx.clients.omnigent.create_project(change.resource.name)
        ctx.state.put(self.name, "project", change.resource.name, {"id": made["id"]})
