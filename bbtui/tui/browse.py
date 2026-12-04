"""Browsing screens: projects, repositories, repository (files/branches/PRs), file view."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, List, Optional

from rich.syntax import Syntax
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.widgets import (Button, Footer, Header, Input, Select, SelectionList, Static, TabbedContent, TabPane,
                             TextArea)
from textual.widgets.selection_list import Selection

from .. import config
from ..api import PR_STATES
from ..api.models import Branch, BrowseEntry, Commit, Page, Project, PullRequest, Repository, format_ts
from ..services import localgit
from .common import (BaseScreen, PagedTable, PathSuggester, copy_link, error_text, guarded, human_size, ui_timeout,
                     web_url)

if TYPE_CHECKING:  # pragma: no cover
    from .app import BitbucketApp


class _Session(BaseScreen):
    @property
    def bapp(self) -> "BitbucketApp":
        return self.app  # type: ignore[return-value]

    @property
    def client(self):
        return self.bapp.require_client()


# ------------------------------------------------------------------ projects
class ProjectsScreen(_Session):
    BINDINGS = [
        Binding("slash", "search_repos", "Search repos"),
        Binding("f", "favorites", "Favorites"),
        Binding("tilde", "personal", "My repos"),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="info")
        yield PagedTable(
            ["Key", "Name", "Description"],
            self._fetch,
            lambda p: (p.key, p.name, (p.description or "")[:80]),
            limit=50,
            filter_placeholder="Filter projects by name (server-side)…",
            empty_text="No projects visible to this account.",
        )
        yield Footer()

    def on_mount(self) -> None:
        info = self.bapp.server
        self.title = "Projects"
        self.sub_title = self.bapp.session_label()
        lines = [f"Connected to {info.base_url}  ·  Bitbucket {info.version or '?'}  ·  user: {info.username or '?'}"]
        lines.append("Enter: open project   /: search all repositories   f: favorites   ~: my personal repositories   F1: help")
        for w in info.warnings:
            lines.append(f"Warning: {w}")
        self.query_one("#info", Static).update(Text("\n".join(lines)))
        self.query_one(PagedTable).focus_table()

    async def _fetch(self, start: int, limit: int, flt: str) -> Page[Project]:
        return await self.client.list_projects(start=start, limit=limit, name=flt)

    @on(PagedTable.Selected)
    def _open(self, ev: PagedTable.Selected) -> None:
        self.app.push_screen(ReposScreen(ev.item))

    def action_search_repos(self) -> None:
        self.app.push_screen(ReposScreen(None))

    def action_favorites(self) -> None:
        self.app.push_screen(ReposScreen(None, favorites=True))

    def action_personal(self) -> None:
        user = self.bapp.server.user
        if not user or not user.slug:
            self.notify("Current username unknown; cannot open personal repositories.", severity="warning")
            return
        self.app.push_screen(
            ReposScreen(Project(key=f"~{user.slug}", name=f"{user.display_name or user.name} (personal)", type="PERSONAL"))
        )


# --------------------------------------------------------------------- repos
class ReposScreen(_Session):
    """Repos of one project, or global repository search plus favorites when ``project`` is None."""

    BINDINGS = [
        Binding("asterisk", "toggle_favorite", "Favorite"),
        Binding("ctrl+t", "switch_tab", "All/Favorites"),
        Binding("y", "copy_link", "Copy link"),
    ]

    def __init__(self, project: Optional[Project], favorites: bool = False) -> None:
        super().__init__()
        self.project = project
        self.favorites = favorites

    def compose(self) -> ComposeResult:
        yield Header()
        if self.project is None:
            cols = ["Project", "Slug", "Name", "State"]
            with TabbedContent(initial="favorites" if self.favorites else "all"):
                with TabPane("All", id="all"):
                    yield PagedTable(cols, self._fetch, self._row, limit=50,
                                     filter_placeholder="Search all repositories by name (server-side, /rest/api/1.0/repos?name=)…",
                                     empty_text="No repositories found.", id="all-table")
                with TabPane("Favorites", id="favorites"):
                    yield PagedTable(cols, self._fetch_favorites, self._row, limit=50, autoload=False,
                                     empty_text="No favorites yet. Press * on a repository to add it.",
                                     id="favorites-table")
        else:
            yield PagedTable(["Slug", "Name", "State", "Description"], self._fetch, self._row, limit=50,
                             filter_placeholder=f"Filter repositories in {self.project.key} by name…",
                             empty_text="No repositories found.")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Repositories" if self.project is None else f"{self.project.key}: {self.project.name}"
        self.sub_title = self.bapp.session_label()
        pt = self._table()
        if self.favorites:
            pt.reload()
            pt.focus_table()
        elif self.project is None:
            pt.query_one(".filter").focus()
        else:
            pt.focus_table()

    def check_action(self, action: str, parameters: tuple) -> Optional[bool]:
        return self.project is None or action != "switch_tab"

    def _table(self) -> PagedTable:
        if self.project is None:
            return self.query_one(f"#{self.query_one(TabbedContent).active}-table", PagedTable)
        return self.query_one(PagedTable)

    def _row(self, r: Repository):
        state = "archived" if r.archived else r.state.lower()
        if self.project is None:
            return (r.project.key, r.slug, r.name, state)
        return (r.slug, r.name, state, (r.description or "")[:60])

    async def _fetch(self, start: int, limit: int, flt: str) -> Page[Repository]:
        c = self.client
        if self.project is None:
            return await c.search_repos(start=start, limit=limit, name=flt)
        if not flt:
            return await c.list_project_repos(self.project.key, start=start, limit=limit)
        # Server-side name filter via /repos, narrowed to this project.
        page = await c.search_repos(
            start=start, limit=limit, name=flt,
            project_name="" if self.project.is_personal else self.project.name,
        )
        key = self.project.key.lower()
        page.values = [r for r in page.values if r.project.key.lower() == key]
        return page

    async def _fetch_favorites(self, start: int, limit: int, flt: str) -> Page[Repository]:
        names = config.load_favorites(self.bapp.server.base_url)
        batch = [n.split("/", 1) for n in names[start:start + limit]]
        found = await asyncio.gather(*(self.client.get_repo(key, slug) for key, slug in batch),
                                     return_exceptions=True)
        # A repository that can no longer be read stays listed so it can still be unfavorited.
        values = [
            r if isinstance(r, Repository)
            else Repository(slug=slug, name=slug, project=Project(key=key, name=key), state="UNAVAILABLE")
            for (key, slug), r in zip(batch, found)
        ]
        last = start + limit >= len(names)
        return Page(values=values, start=start, limit=limit, size=len(values), is_last_page=last,
                    next_page_start=None if last else start + limit)

    @on(PagedTable.Selected)
    def _open(self, ev: PagedTable.Selected) -> None:
        self.app.push_screen(RepoScreen(ev.item))

    @on(TabbedContent.TabActivated)
    def _tab_activated(self, ev: TabbedContent.TabActivated) -> None:
        pt = self._table()
        if pt.id == "favorites-table":
            pt.reload()
            pt.focus_table()
        else:
            pt.query_one(".filter").focus()

    def action_switch_tab(self) -> None:
        tc = self.query_one(TabbedContent)
        tc.active = "favorites" if tc.active == "all" else "all"

    def action_copy_link(self) -> None:
        repo = self._table().current_item()
        if repo is not None:
            copy_link(self.app, web_url(self.bapp.server.base_url, repo))

    def action_toggle_favorite(self) -> None:
        pt = self._table()
        repo = pt.current_item()
        if repo is None:
            return
        if config.toggle_favorite(self.bapp.server.base_url, repo.full_name):
            self.notify(f"Added {repo.full_name} to favorites.")
        else:
            self.notify(f"Removed {repo.full_name} from favorites.")
        if pt.id == "favorites-table":
            pt.reload()


# ---------------------------------------------------------------- repository
class RepoScreen(_Session):
    BINDINGS = [
        Binding("f", "tab('files')", "Files"),
        Binding("b", "tab('branches')", "Branches"),
        Binding("h", "tab('commits')", "Commits"),
        Binding("p", "tab('prs')", "PRs"),
        Binding("l", "tab('local')", "Local changes"),
        Binding("c", "clone", "Clone"),
        Binding("N", "new_pr", "New PR"),
        Binding("y", "copy_link", "Copy link"),
        Binding("s", "cycle_state", "PR state", show=False),
        Binding("backspace", "up_dir", "Up dir", show=False),
        Binding("ctrl+s", "commit(False)", "Commit"),
        Binding("ctrl+g", "commit(True)", "Commit and push"),
        Binding("a", "toggle_all", "Check all"),
        Binding("r", "load_local", "Refresh"),
        Binding("d", "local_diff", "Diff"),
    ]
    LOCAL_ACTIONS = ("commit", "toggle_all", "load_local", "local_diff")

    DEFAULT_CSS = """
    RepoScreen #loc, RepoScreen #commits-loc, RepoScreen #pr-bar { height: auto; padding: 0 1; color: $accent; }
    RepoScreen #pr-bar Select { width: 30; }
    RepoScreen #local-info, RepoScreen #local-result { height: auto; padding: 0 1; color: $accent; }
    RepoScreen .error { color: $error; }
    RepoScreen #local-files { height: 1fr; }
    RepoScreen #local-msg { height: 8; }
    RepoScreen #local-actions { height: auto; }
    RepoScreen #local-actions Button { margin-right: 2; }
    """

    def __init__(self, repo: Repository) -> None:
        super().__init__()
        self.repo = repo
        self.ref = ""  # empty = default branch
        self.ref_label = "default branch"
        self.path = ""
        self.pr_state = "OPEN"
        self.local_dir = ""  # git top-level of the local checkout, once loaded

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="files"):
            with TabPane("Files", id="files"):
                yield Static(id="loc")
                yield PagedTable(["", "Name", "Size"], self._fetch_files, self._file_row, limit=200,
                                 empty_text="Empty directory.", id="files-table")
            with TabPane("Branches", id="branches"):
                yield PagedTable(["Branch", "Default", "Latest commit"], self._fetch_branches,
                                 lambda b: (b.display_id, "yes" if b.is_default else "", b.latest_commit[:12]),
                                 limit=50, filter_placeholder="Filter branches (server-side)…", autoload=False,
                                 id="branches-table")
            with TabPane("Commits", id="commits"):
                yield Static(id="commits-loc")
                yield PagedTable(["Commit", "Message", "Author", "Date"], self._fetch_commits,
                                 lambda c: (c.display_id, c.subject[:80], c.author.display_name or c.author.name,
                                            format_ts(c.author_timestamp)),
                                 limit=50, autoload=False, empty_text="No commits.", id="commits-table")
            with TabPane("Pull requests", id="prs"):
                with Vertical(id="pr-bar"):
                    yield Select([(s, s) for s in PR_STATES], value="OPEN", allow_blank=False, id="pr-state")
                yield PagedTable(["#", "Title", "Author", "From → To", "State", "Updated"], self._fetch_prs,
                                 self._pr_row, limit=25, autoload=False, empty_text="No pull requests in this state.",
                                 id="prs-table")
            with TabPane("Local changes", id="local"):
                yield Input(suggester=PathSuggester(), placeholder="Local checkout directory (Enter to open)",
                            id="local-path")
                yield Static(id="local-info")
                yield SelectionList[localgit.Change](id="local-files")
                yield TextArea(id="local-msg", placeholder="Commit message")
                with Horizontal(id="local-actions"):
                    yield Button("Commit (Ctrl+S)", variant="primary", id="local-commit")
                    yield Button("Commit and push (Ctrl+G)", id="local-push")
                yield Static(id="local-result")
        yield Footer()

    def on_mount(self) -> None:
        self.title = f"{self.repo.project.key}/{self.repo.slug}"
        self.sub_title = self.bapp.session_label()
        self._update_loc()
        self.query_one("#files-table", PagedTable).focus_table()

    # ------------------------------------------------------------ files
    def _update_loc(self) -> None:
        self.query_one("#loc", Static).update(
            Text(f"Branch: {self.ref_label}   Path: /{self.path}   (Enter: open · Backspace: up · b: switch branch)")
        )
        self.query_one("#commits-loc", Static).update(
            Text(f"Branch: {self.ref_label}   (Enter: view diff · b: switch branch)")
        )

    async def _fetch_files(self, start: int, limit: int, flt: str) -> Page[BrowseEntry]:
        d = await self.client.browse_dir(self.repo.project.key, self.repo.slug, self.path, at=self.ref,
                                         start=start, limit=limit)
        page = d.children
        if start == 0 and self.path:
            parent = self.path.rsplit("/", 1)[0] if "/" in self.path else ""
            page.values.insert(0, BrowseEntry(name="..", path=parent, type="PARENT"))
        return page

    @staticmethod
    def _file_row(e: BrowseEntry):
        icon = {"DIRECTORY": "dir", "PARENT": "up", "SUBMODULE": "sub"}.get(e.type, "")
        name = e.name + ("/" if e.type == "DIRECTORY" else "")
        return (icon, name, human_size(e.size) if e.type == "FILE" else "")

    def _open_dir(self, path: str) -> None:
        self.path = path.strip("/")
        self._update_loc()
        self.query_one("#files-table", PagedTable).reload()

    def action_up_dir(self) -> None:
        if self.query_one(TabbedContent).active == "files" and self.path:
            self._open_dir(self.path.rsplit("/", 1)[0] if "/" in self.path else "")

    @on(PagedTable.Selected, "#files-table")
    def _file_selected(self, ev: PagedTable.Selected) -> None:
        e: BrowseEntry = ev.item
        if e.type in ("DIRECTORY", "PARENT"):
            self._open_dir(e.path)
        elif e.type == "SUBMODULE":
            self.notify(f"{e.path} is a git submodule; browse it in its own repository.")
        else:
            self.app.push_screen(FileViewScreen(self.repo, e.path, self.ref, self.ref_label))

    # --------------------------------------------------------- branches
    async def _fetch_branches(self, start: int, limit: int, flt: str) -> Page[Branch]:
        return await self.client.list_branches(self.repo.project.key, self.repo.slug, start=start, limit=limit,
                                               filter_text=flt)

    @on(PagedTable.Selected, "#branches-table")
    def _branch_selected(self, ev: PagedTable.Selected) -> None:
        b: Branch = ev.item
        self.ref = b.id
        self.ref_label = b.display_id
        self.path = ""
        self.query_one(TabbedContent).active = "files"
        self._update_loc()
        ft = self.query_one("#files-table", PagedTable)
        ft.reload()
        ft.focus_table()
        commits = self.query_one("#commits-table", PagedTable)
        if commits.loaded_once:
            commits.reload()
        self.notify(f"Browsing branch {b.display_id}")

    # ---------------------------------------------------------- commits
    async def _fetch_commits(self, start: int, limit: int, flt: str) -> Page[Commit]:
        return await self.client.list_commits(self.repo.project.key, self.repo.slug, until=self.ref,
                                              start=start, limit=limit)

    @on(PagedTable.Selected, "#commits-table")
    def _commit_selected(self, ev: PagedTable.Selected) -> None:
        from .pr import DiffScreen

        commit: Commit = ev.item
        c, key, slug = self.client, self.repo.project.key, self.repo.slug
        self.app.push_screen(DiffScreen(
            f"Commit {commit.display_id}",
            commit.subject,
            lambda start, limit, flt: c.list_commit_changes(key, slug, commit.id, start=start, limit=limit),
            lambda ch, ctx: c.commit_diff(key, slug, commit.id, ch.path, context_lines=ctx, src_path=ch.src_path),
        ))

    # -------------------------------------------------------------- PRs
    async def _fetch_prs(self, start: int, limit: int, flt: str) -> Page[PullRequest]:
        return await self.client.list_pull_requests(self.repo.project.key, self.repo.slug, self.pr_state,
                                                    start=start, limit=limit)

    @staticmethod
    def _pr_row(p: PullRequest):
        return (
            str(p.id),
            p.title[:70],
            p.author.user.display_name or p.author.user.name,
            f"{p.from_ref.display_id} → {p.to_ref.display_id}",
            p.state,
            format_ts(p.updated_date),
        )

    @on(Select.Changed, "#pr-state")
    def _state_changed(self, ev: Select.Changed) -> None:
        if ev.value and ev.value != self.pr_state:
            self.pr_state = str(ev.value)
            self.query_one("#prs-table", PagedTable).reload()

    def action_cycle_state(self) -> None:
        if self.query_one(TabbedContent).active != "prs":
            return
        idx = (PR_STATES.index(self.pr_state) + 1) % len(PR_STATES)
        self.query_one("#pr-state", Select).value = PR_STATES[idx]

    @on(PagedTable.Selected, "#prs-table")
    def _pr_selected(self, ev: PagedTable.Selected) -> None:
        from .pr import PullRequestScreen

        self.app.push_screen(PullRequestScreen(self.repo, ev.item))

    # ---------------------------------------------------- local changes
    def _local_status(self, widget_id: str, text: str, error: bool = False) -> None:
        st = self.query_one(widget_id, Static)
        st.update(Text(text))
        st.set_class(error, "error")

    @on(Input.Submitted, "#local-path")
    def action_load_local(self) -> None:
        self.run_worker(self._load_local(self.query_one("#local-path", Input).value), group="local", exclusive=True,
                        exit_on_error=False)

    async def _load_local(self, path: str) -> None:
        files = self.query_one("#local-files", SelectionList)
        try:
            top = await localgit.toplevel(path)
            branch, changes = await localgit.status(top)
        except Exception as exc:  # noqa: BLE001
            self.local_dir = ""
            files.clear_options()
            self._local_status("#local-info", f"{error_text(exc)}\nEnter the local checkout directory above.", True)
            self.query_one("#local-path", Input).focus()
            return
        if top != self.local_dir:
            self.local_dir = top
            self.query_one("#local-path", Input).value = top
            config.save_local_path(self.bapp.server.base_url, self.repo.full_name, top)
        files.clear_options()
        files.add_options([
            Selection(Text(f"{c.group:<10} {c.index}{c.worktree}  " + (f"{c.orig_path} -> " if c.orig_path else "")
                           + c.path), c, c.staged)
            for c in changes
        ])
        if changes:
            files.highlighted = 0
        self._local_status("#local-info", f"Branch: {branch}   {len(changes)} changed file(s)   "
                                          "(Space: check · a: check all · d: diff · r: refresh)")
        files.focus()

    def action_toggle_all(self) -> None:
        files = self.query_one("#local-files", SelectionList)
        if len(files.selected) == files.option_count:
            files.deselect_all()
        else:
            files.select_all()

    def action_local_diff(self) -> None:
        from .pr import DiffScreen

        files = self.query_one("#local-files", SelectionList)
        if files.highlighted is None:
            self.notify("No changed file to diff.", severity="warning")
            return
        top = self.local_dir
        changes = [files.get_option_at_index(i).value for i in range(files.option_count)]

        async def fetch(start: int, limit: int, flt: str) -> Page[localgit.Change]:
            return Page(values=list(changes), start=0, limit=len(changes), size=len(changes), is_last_page=True,
                        next_page_start=None)

        self.app.push_screen(DiffScreen(
            "Local changes diff", top, fetch, lambda ch, ctx: localgit.diff(top, ch, ctx), row=files.highlighted,
        ))

    @on(Button.Pressed, "#local-commit")
    def _commit_pressed(self) -> None:
        self.action_commit(False)

    @on(Button.Pressed, "#local-push")
    def _push_pressed(self) -> None:
        self.action_commit(True)

    def action_commit(self, push: bool) -> None:
        changes = self.query_one("#local-files", SelectionList).selected
        message = self.query_one("#local-msg", TextArea).text.strip()
        problem = ("Open a local checkout first." if not self.local_dir else
                   "Check at least one file." if not changes else
                   "Enter a commit message." if not message else "")
        if problem:
            self.notify(problem, severity="warning")
            return
        self.run_worker(self._commit(changes, message, push), group="local", exclusive=True, exit_on_error=False)

    async def _commit(self, changes: List[localgit.Change], message: str, push: bool) -> None:
        buttons = list(self.query("#local-actions Button").results(Button))
        for b in buttons:
            b.disabled = True
        try:
            self._local_status("#local-result", "Committing…")
            try:
                await localgit.commit(self.local_dir, changes, message)
            except Exception as exc:  # noqa: BLE001
                self._local_status("#local-result", f"Commit failed: {error_text(exc)}", True)
                return
            self.query_one("#local-msg", TextArea).clear()
            if push:
                self._local_status("#local-result", "Committed. Pushing…")
                try:
                    await localgit.push(self.local_dir)
                except Exception as exc:  # noqa: BLE001
                    self._local_status("#local-result", f"Committed, but push failed: {error_text(exc)}", True)
                    return
            self._local_status("#local-result", f"Committed {len(changes)} file(s)" + (" and pushed." if push else "."))
        finally:
            for b in buttons:
                b.disabled = False
            await self._load_local(self.local_dir)

    def check_action(self, action: str, parameters: tuple) -> Optional[bool]:
        return action not in self.LOCAL_ACTIONS or self.query_one(TabbedContent).active == "local"

    # ------------------------------------------------------------- tabs
    @on(TabbedContent.TabActivated)
    def _tab_activated(self, ev: TabbedContent.TabActivated) -> None:
        self.refresh_bindings()
        pane_id = ev.pane.id if ev.pane is not None else ""
        if pane_id == "local" and self.local_dir:
            self.query_one("#local-files", SelectionList).focus()
        elif pane_id == "local":
            saved = config.load_local_path(self.bapp.server.base_url, self.repo.full_name)
            path = self.query_one("#local-path", Input)
            path.value = path.value or saved or os.path.join(self.bapp.settings.clone_dir or "~/dev", self.repo.slug)
            self.action_load_local()
        table_id = {"files": "#files-table", "branches": "#branches-table", "commits": "#commits-table",
                                                   "prs": "#prs-table"}.get(pane_id or "")
        if table_id:
            pt = self.query_one(table_id, PagedTable)
            pt.ensure_loaded()
            pt.focus_table()

    def action_tab(self, name: str) -> None:
        self.query_one(TabbedContent).active = name

    def action_new_pr(self) -> None:
        from .pr import CreatePullRequestScreen, PullRequestScreen

        on_branches = self.query_one(TabbedContent).active == "branches"
        branch = self.query_one("#branches-table", PagedTable).current_item() if on_branches else None
        if branch is None:
            self.notify("Highlight a branch on the Branches tab (b) first.", severity="warning")
            return

        def created(pr: Optional[PullRequest]) -> None:
            if pr is None:
                return
            prs = self.query_one("#prs-table", PagedTable)
            if prs.loaded_once:
                prs.reload()
            self.app.push_screen(PullRequestScreen(self.repo, pr))

        self.app.push_screen(CreatePullRequestScreen(self.repo, branch), created)

    def action_copy_link(self) -> None:
        base, repo = self.bapp.server.base_url, self.repo
        tab = self.query_one(TabbedContent).active
        item = self.query_one(f"#{tab}-table", PagedTable).current_item() if tab != "files" else None
        if isinstance(item, Branch):
            url = web_url(base, repo, ref=item.id)
        elif isinstance(item, PullRequest):
            url = web_url(base, repo, pr_id=item.id)
        else:
            url = web_url(base, repo, self.path, self.ref)
        copy_link(self.app, url)

    def action_clone(self) -> None:
        from .clone import CloneScreen

        branch = self.ref_label if self.ref else ""
        self.app.push_screen(CloneScreen(self.repo, branch=branch))


# ----------------------------------------------------------------- file view
class FileViewScreen(_Session):
    BINDINGS = [Binding("m", "more", "More lines")]
    PAGE = 1000
    MAX_LINES = 50000

    DEFAULT_CSS = """
    FileViewScreen #file-status { height: auto; padding: 0 1; color: $text-muted; }
    FileViewScreen #file-status.error { color: $error; }
    FileViewScreen ScrollableContainer { height: 1fr; }
    FileViewScreen #code { width: auto; }
    """

    def __init__(self, repo: Repository, path: str, ref: str, ref_label: str) -> None:
        super().__init__()
        self.repo = repo
        self.path = path
        self.ref = ref
        self.ref_label = ref_label
        self.lines: List[str] = []
        self.next_start: Optional[int] = 0
        self.loading = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="file-status")
        with ScrollableContainer():
            yield Static("", id="code")
        yield Footer()

    def on_mount(self) -> None:
        self.title = f"{self.repo.slug}: {self.path}"
        self.sub_title = f"@ {self.ref_label}"
        self.query_one(ScrollableContainer).focus()
        self.action_more()

    def action_more(self) -> None:
        if self.loading or self.next_start is None:
            return
        if len(self.lines) >= self.MAX_LINES:
            self._status(f"Display limit of {self.MAX_LINES} lines reached.")
            return
        self.run_api(self._load(self.next_start))

    def _status(self, text: str, error: bool = False) -> None:
        st = self.query_one("#file-status", Static)
        st.update(Text(text))
        st.set_class(error, "error")

    async def _load(self, start: int) -> None:
        self.loading = True
        self._status(f"Loading lines from {start + 1}…  (Esc to cancel)")
        try:
            page = await guarded(
                self.client.browse_file(self.repo.project.key, self.repo.slug, self.path, at=self.ref,
                                        start=start, limit=self.PAGE),
                ui_timeout(self),
            )
        except asyncio.CancelledError:
            self._status("Cancelled. Press m to retry.", True)
            raise
        except Exception as exc:  # noqa: BLE001
            self._status(error_text(exc) + "\nPress m to retry.", True)
            return
        finally:
            self.loading = False
        if page.binary:
            self.next_start = None
            self.query_one("#code", Static).update(Text("Binary file: not displayed.", style="italic yellow"))
            self._status("Binary file.")
            return
        self.lines.extend(page.lines)
        self.next_start = page.next_page_start if not page.is_last_page else None
        code = "\n".join(self.lines)
        try:
            lexer = Syntax.guess_lexer(self.path, code=code[:5000])
        except Exception:  # noqa: BLE001
            lexer = "text"
        self.query_one("#code", Static).update(
            Syntax(code, lexer, line_numbers=True, word_wrap=False, theme="monokai", background_color="default",
                   indent_guides=False)
        )
        more = "  ·  more available: press m" if self.next_start is not None else "  ·  end of file"
        self._status(f"{len(self.lines)} line(s) loaded{more}")
