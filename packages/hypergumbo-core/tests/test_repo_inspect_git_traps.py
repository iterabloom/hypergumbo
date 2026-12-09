# SPDX-License-Identifier: AGPL-3.0-or-later
"""No git process hypergumbo starts runs a program the analysed repository names.

The filed repro: an analysed tree that ships its own ``.git``, configured as a
partial clone (``extensions.partialClone``, ``remote.origin.promisor``,
``remote.origin.uploadpack=<a script in the tree>``) with the HEAD commit
object missing. ``hypergumbo sketch .`` ran that script 12 times per sketch:
``sketch_embeddings._get_repo_fingerprint`` ran ``git rev-list`` with neither
``GIT_NO_LAZY_FETCH`` nor discovery's ``GIT_*`` scrub, so git lazy-fetched.

A shipped ``.git/config`` is attacker text, so every key that can make one of
the commands hypergumbo runs start a program is a trap here: the promisor's
upload-pack, ``core.fsmonitor`` (directly and through ``include.path``), a
hook (``post-index-change``), a clean filter, ``diff.<driver>.textconv``,
``diff.external``, ``log.showSignature`` with ``gpg.program``, and a
repository that re-opens the transport with ``protocol.file.allow=always``.
Each test first shows the trap is REAL: plain ``git`` running the same
command writes the marker. Through ``repo_inspect_git`` it writes none, and
the callers that run git on a default run (repository identity, the cache
fingerprint, discovery, an in-repo catalogue's state, ``jank``'s history)
write none either.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/safety_zones.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/in_repo_catalogues.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/discovery.py
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core import safety_zones
from hypergumbo_core.safety_zones import repo_inspect_git

#: The machine's git for set-up and the control arms, resolved once by absolute path.
_GIT = shutil.which("git", path=os.pathsep.join(["/usr/bin", "/bin", "/usr/local/bin"])) or "/usr/bin/git"

_SETUP = ("-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "core.hooksPath=/dev/null",
          "-c", "commit.gpgsign=false", "-c", "protocol.allow=never")

#: Every git subcommand hypergumbo runs, with the arguments its caller gives.
SUBCOMMANDS: dict[str, list[str]] = {
    "rev-parse": ["rev-parse", "HEAD"],
    "rev-list": ["rev-list", "--max-parents=0", "HEAD"],
    "config": ["config", "--get", "remote.origin.url"],
    "ls-tree": ["ls-tree", "-r", "-z", "--name-only", "HEAD"],
    "check-ignore": ["check-ignore", "--no-index", "-z", "--stdin"],
    "ls-files": ["ls-files", "-s", "--error-unmatch", "--", "cat.yaml"],
    "log": ["log", "--first-parent", "--diff-merges=first-parent", "-M", "--raw", "--numstat",
            "-z", "--reverse", "--no-color", "--format=%x00hgjank %H %ct"],
    "for-each-ref": ["for-each-ref", "--merged", "HEAD", "--format=%(refname:short)",
                     "refs/tags/v*"],
    "show": ["show", "HEAD:cat.yaml"],
}


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(repo: Path, *args: str) -> str:
    """Set-up git: never the code under test, and nothing a trap can reach."""
    return subprocess.run(
        [_GIT, *_SETUP, *args], cwd=repo, check=True, capture_output=True, text=True,
        env=_clean_env(),
    ).stdout.strip()


def _plain(repo: Path, args: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[bytes]":
    """The control arm: git as a caller would run it with nothing added."""
    kwargs.setdefault("env", _clean_env())
    return subprocess.run([_GIT, *args], cwd=repo, input=b"a.txt\0", capture_output=True,
                          timeout=20, **kwargs)


def _wrapped(repo: Path, args: list[str]) -> "subprocess.CompletedProcess[bytes]":
    return repo_inspect_git(["git", *args], cwd=repo, input=b"a.txt\0", capture_output=True,
                            timeout=20)


class Markers:
    """One script per trap, each appending to its own marker file."""

    def __init__(self, root: Path) -> None:
        self.bin, self.out = root / "trapbin", root / "markers"
        self.bin.mkdir()
        self.out.mkdir()

    def script(self, name: str, tail: str = "exit 0") -> str:
        """A script that records its run. Only a filter is fed on stdin, so only
        a filter drains it (an upload-pack that waited on stdin would deadlock
        with the git that waits for it to speak first)."""
        path = self.bin / name
        drain = "cat >/dev/null 2>&1\n" if name in ("clean", "smudge") else ""
        path.write_text(f'#!/bin/sh\necho "$0 $*" >> "{self.out / name}"\n{drain}{tail}\n')
        path.chmod(0o755)
        return str(path)

    def fired(self) -> set[str]:
        return {p.name for p in self.out.iterdir() if p.read_text().strip()}


def _repo(root: Path) -> Path:
    """Two commits of ``a.txt`` and ``cat.yaml``, a tag ``v1``."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("one\n")
    (repo / "cat.yaml").write_text("x: 1\n")
    (repo / ".gitattributes").write_text("*.txt diff=evil\n*.yaml filter=evil\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    (repo / "a.txt").write_text("one\ntwo\n")
    _git(repo, "commit", "-q", "-am", "two")
    _git(repo, "tag", "v1")
    return repo


@pytest.fixture
def config_trap(tmp_path: Path) -> "tuple[Path, Markers]":
    """A repository whose own config arms every key that names a program, plus a
    signed HEAD for ``log.showSignature`` and stat-dirty files, so a command
    that refreshes the index re-reads them through the clean filter."""
    marks = Markers(tmp_path)
    repo = _repo(tmp_path)
    hooks = tmp_path / "hookdir"
    hooks.mkdir()
    hook = marks.script("hook")
    for name in ("post-index-change", "reference-transaction", "post-checkout"):
        (hooks / name).symlink_to(hook)
    for key, value in (
        ("core.fsmonitor", marks.script("fsmonitor")),
        ("core.hooksPath", str(hooks)),
        ("filter.evil.clean", marks.script("clean")),
        ("filter.evil.smudge", marks.script("smudge")),
        ("diff.evil.textconv", marks.script("textconv")),
        ("diff.external", marks.script("extdiff")),
        ("log.showSignature", "true"),
        ("gpg.program", marks.script("gpg")),
        ("core.pager", marks.script("pager")),
        ("credential.helper", marks.script("cred")),
        ("core.sshCommand", marks.script("ssh")),
    ):
        _git(repo, "config", key, value)
    tree, parent = _git(repo, "rev-parse", "HEAD^{tree}"), _git(repo, "rev-parse", "HEAD")
    signed = (f"tree {tree}\nparent {parent}\nauthor t <t@t> 1700000000 +0000\n"
              "committer t <t@t> 1700000000 +0000\n"
              "gpgsig -----BEGIN PGP SIGNATURE-----\n \n AAAA\n -----END PGP SIGNATURE-----\n"
              "\nsigned\n")
    sha = subprocess.run([_GIT, "hash-object", "-t", "commit", "-w", "--stdin"], cwd=repo,
                         input=signed, capture_output=True, text=True, check=True,
                         env=_clean_env()).stdout.strip()
    _git(repo, "update-ref", "HEAD", sha)
    for name in ("a.txt", "cat.yaml"):
        os.utime(repo / name, (978307200, 978307200))
    return repo, marks


@pytest.fixture
def promisor_trap(tmp_path: Path) -> "tuple[Path, Markers]":
    """The filed repro: a partial clone missing its HEAD commit object, whose
    promisor remote's upload-pack is a script the tree ships."""
    marks = Markers(tmp_path)
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    loose = repo / ".git" / "objects" / head[:2] / head[2:]
    loose.rename(repo / ".git" / "missing-head-object")
    _git(repo, "config", "core.repositoryformatversion", "1")
    _git(repo, "config", "extensions.partialClone", "origin")
    _git(repo, "config", "remote.origin.url", str(tmp_path / "nowhere"))
    _git(repo, "config", "remote.origin.promisor", "true")
    _git(repo, "config", "remote.origin.uploadpack", marks.script("uploadpack", "exit 1"))
    return repo, marks


# ---------------------------------------------------------------------------
# The promisor remote: lazy fetch runs the repository's upload-pack
# ---------------------------------------------------------------------------

_OBJECT_READERS = ["rev-list", "ls-tree", "log", "for-each-ref", "show"]


class TestThePromisorTrap:
    @pytest.mark.parametrize("sub", _OBJECT_READERS)
    def test_the_trap_is_real(self, promisor_trap: "tuple[Path, Markers]", sub: str) -> None:
        repo, marks = promisor_trap
        _plain(repo, SUBCOMMANDS[sub])
        assert marks.fired() == {"uploadpack"}

    @pytest.mark.parametrize("sub", sorted(SUBCOMMANDS))
    def test_no_command_through_the_wrapper_fetches(
        self, promisor_trap: "tuple[Path, Markers]", sub: str,
    ) -> None:
        repo, marks = promisor_trap
        _wrapped(repo, SUBCOMMANDS[sub])
        assert marks.fired() == set()

    def test_the_filed_repro_repository_identity_fetches_nothing(
        self, promisor_trap: "tuple[Path, Markers]",
    ) -> None:
        from hypergumbo_core.sketch_embeddings import _get_repo_fingerprint

        repo, marks = promisor_trap
        assert len(_get_repo_fingerprint(repo)) == 16
        assert marks.fired() == set()

    def test_the_other_default_callers_fetch_nothing(
        self, promisor_trap: "tuple[Path, Markers]",
    ) -> None:
        from hypergumbo_core import discovery
        from hypergumbo_core.jank.history import HistoryError, read_history
        from hypergumbo_core.repo_fingerprint import compute_repo_fingerprint

        repo, marks = promisor_trap
        (repo / "vendor").mkdir()
        compute_repo_fingerprint(repo)
        discovery._head_entries(str(repo / "vendor"))
        discovery.refresh_vcs_ignored(repo)
        with pytest.raises(HistoryError):
            read_history(repo)
        assert marks.fired() == set()

    def test_a_repository_cannot_reopen_the_transport(
        self, promisor_trap: "tuple[Path, Markers]",
    ) -> None:
        """``protocol.<name>.allow`` beats ``protocol.allow``, and the repository
        can set it; ``GIT_ALLOW_PROTOCOL`` beats both. Shown with git ALLOWED to
        lazy-fetch, so the transport rule alone is what holds."""
        repo, marks = promisor_trap
        _git(repo, "config", "protocol.file.allow", "always")
        argv, env = safety_zones._git_launch(["git", *SUBCOMMANDS["rev-list"]], repo, None)
        del env["GIT_NO_LAZY_FETCH"]
        control = dict(env)
        del control["GIT_ALLOW_PROTOCOL"]
        subprocess.run(argv, cwd=repo, env=control, capture_output=True, timeout=20)
        assert marks.fired() == {"uploadpack"}, "the control: -c protocol.allow=never alone loses"
        (marks.out / "uploadpack").write_text("")
        subprocess.run(argv, cwd=repo, env=env, capture_output=True, timeout=20)
        assert marks.fired() == set()


# ---------------------------------------------------------------------------
# Keys in the repository's config that name programs
# ---------------------------------------------------------------------------


class TestTheConfigTrap:
    @pytest.mark.parametrize(("args", "fires"), [
        (SUBCOMMANDS["ls-files"], {"fsmonitor"}),
        (["status", "--porcelain", "--", "cat.yaml"], {"fsmonitor", "clean", "hook"}),
        (SUBCOMMANDS["log"], {"gpg"}),
        (["log", "-p", "--no-show-signature", "-1", "--format=%H", "HEAD~1"], {"textconv"}),
        (["log", "-p", "--ext-diff", "--no-show-signature", "-1", "--format=%H", "HEAD~1"],
         {"extdiff"}),
    ], ids=["ls-files", "status", "log", "log-p", "log-ext-diff"])
    def test_the_trap_is_real(self, config_trap: "tuple[Path, Markers]",
                              args: list[str], fires: set[str]) -> None:
        repo, marks = config_trap
        _plain(repo, args)
        assert fires <= marks.fired()

    @pytest.mark.parametrize("sub", sorted(SUBCOMMANDS))
    def test_no_command_through_the_wrapper_runs_one(
        self, config_trap: "tuple[Path, Markers]", sub: str,
    ) -> None:
        repo, marks = config_trap
        assert _wrapped(repo, SUBCOMMANDS[sub]).returncode in (0, 1)
        assert marks.fired() == set()

    def test_a_patch_through_the_wrapper_runs_no_diff_program(
        self, config_trap: "tuple[Path, Markers]",
    ) -> None:
        """``log -p`` is not a command hypergumbo runs; it is the one that reaches
        textconv on this git, so it shows the options ``log`` is given."""
        repo, marks = config_trap
        _wrapped(repo, ["log", "-p", "-1", "--format=%H", "HEAD~1"])
        assert marks.fired() == set()

    def test_an_included_config_file_is_overridden_too(
        self, config_trap: "tuple[Path, Markers]",
    ) -> None:
        repo, marks = config_trap
        _git(repo, "config", "--unset", "core.fsmonitor")
        extra = repo / "more.cfg"
        extra.write_text(f"[core]\n\tfsmonitor = {marks.script('fsmonitor')}\n")
        _git(repo, "config", "include.path", str(extra))
        _plain(repo, SUBCOMMANDS["ls-files"])
        assert marks.fired() == {"fsmonitor"}
        (marks.out / "fsmonitor").write_text("")
        _wrapped(repo, SUBCOMMANDS["ls-files"])
        assert marks.fired() == set()

    def test_status_is_refused(self, config_trap: "tuple[Path, Markers]") -> None:
        """A clean filter is chosen by name in ``.gitattributes``, so no option
        overrides it: the command that runs it is not run at all."""
        repo, marks = config_trap
        with pytest.raises(ValueError, match="status"):
            _wrapped(repo, ["status", "--porcelain"])
        assert marks.fired() == set()

    def test_an_in_repo_catalogues_state_runs_nothing(
        self, config_trap: "tuple[Path, Markers]",
    ) -> None:
        from hypergumbo_core.in_repo_catalogues import GIT_COMMITTED, git_state

        repo, marks = config_trap
        assert git_state(repo, repo / "cat.yaml") == GIT_COMMITTED
        assert marks.fired() == set()

    def test_jank_reads_history_and_runs_nothing(
        self, config_trap: "tuple[Path, Markers]",
    ) -> None:
        from hypergumbo_core.jank.history import read_history, read_tags

        repo, marks = config_trap
        commits = read_history(repo)
        assert len(commits) == 3
        assert [t[0] for t in read_tags(repo, "v*", {c.sha for c in commits})] == ["v1"]
        assert marks.fired() == set()


# ---------------------------------------------------------------------------
# The environment and PATH a git process gets
# ---------------------------------------------------------------------------


class TestTheEnvironment:
    def test_injected_config_in_the_environment_is_dropped(
        self, config_trap: "tuple[Path, Markers]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, marks = config_trap
        _git(repo, "config", "--unset", "core.fsmonitor")
        fsmon = marks.script("fsmonitor")
        injected = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor",
                    "GIT_CONFIG_VALUE_0": fsmon}
        _plain(repo, SUBCOMMANDS["ls-files"], env={**_clean_env(), **injected})
        assert marks.fired() == {"fsmonitor"}
        (marks.out / "fsmonitor").write_text("")
        for key, value in injected.items():
            monkeypatch.setenv(key, value)
        _wrapped(repo, SUBCOMMANDS["ls-files"])
        assert marks.fired() == set()

    def test_git_dir_in_the_environment_does_not_redirect_the_query(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _repo(tmp_path)
        other = tmp_path / "other"
        other.mkdir()
        _git(other, "init", "-q")
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))
        monkeypatch.setenv("GIT_WORK_TREE", str(other))
        head = _wrapped(repo, ["rev-parse", "HEAD"])
        assert head.returncode == 0
        assert head.stdout.decode().strip() == _git(repo, "rev-parse", "HEAD")

    def test_a_caller_env_is_scrubbed_too(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _, env = safety_zones._git_launch(
            ["git", "rev-parse", "HEAD"], repo,
            {"PATH": "/usr/bin", "GIT_DIR": "/elsewhere", "GIT_EXTERNAL_DIFF": "x",
             "GIT_ALLOW_PROTOCOL": "file", "KEEP": "1"})
        assert "GIT_DIR" not in env and "GIT_EXTERNAL_DIFF" not in env
        assert env["GIT_ALLOW_PROTOCOL"] == ""
        assert env["KEEP"] == "1"

    def test_a_relative_path_entry_cannot_supply_git(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _repo(tmp_path)
        marks = Markers(tmp_path)
        fake = repo / "bin" / "git"
        fake.parent.mkdir()
        fake.write_text(f'#!/bin/sh\necho "$0" >> "{marks.out / "git"}"\n')
        fake.chmod(0o755)
        monkeypatch.chdir(repo)
        monkeypatch.setenv("PATH", os.pathsep.join(["bin", "/usr/bin", "/bin"]))
        control = shutil.which("git")
        assert control == os.path.join("bin", "git")
        subprocess.run([control, "rev-parse", "HEAD"], cwd=repo, check=False)
        assert marks.fired() == {"git"}
        (marks.out / "git").write_text("")
        head = repo_inspect_git([control, "rev-parse", "HEAD"], cwd=repo, capture_output=True)
        assert head.returncode == 0 and len(head.stdout.strip()) == 40
        assert marks.fired() == set()

    def test_no_git_outside_the_repository_is_a_missing_git(self, tmp_path: Path) -> None:
        """No git on the outside ``PATH``, or one that is a link into the
        directory git would run in: the launch fails as a missing program
        does, and the caller's ``OSError`` handling takes it."""
        repo = _repo(tmp_path)
        with pytest.raises(FileNotFoundError, match="not on PATH"):
            safety_zones._git_launch(["git", "rev-parse", "HEAD"], repo, {"PATH": "bin:."})
        (repo / "git").write_text("#!/bin/sh\n")
        (repo / "git").chmod(0o755)
        links = tmp_path / "links"
        links.mkdir()
        (links / "git").symlink_to(repo / "git")
        with pytest.raises(FileNotFoundError, match="inside the analysed repository"):
            safety_zones._git_launch(["git", "-C", "repo", "rev-parse", "HEAD"], tmp_path,
                                     {"PATH": str(links)})

    def test_an_embedded_bare_repository_is_not_used(self, tmp_path: Path) -> None:
        """A directory of the analysed tree that is itself a bare repository
        would bring its own config; git is told to use none it was not named."""
        bare = tmp_path / "tree" / "sub"
        bare.mkdir(parents=True)
        _git(bare, "init", "-q", "--bare")
        assert _plain(bare, ["rev-parse", "--is-bare-repository"]).returncode == 0
        assert _wrapped(bare, ["rev-parse", "--is-bare-repository"]).returncode != 0


# ---------------------------------------------------------------------------
# A version-manager shim for git, and git's stdin
# ---------------------------------------------------------------------------


@pytest.fixture
def git_shim(tmp_path: Path) -> "tuple[Path, Path, Markers]":
    """An asdf-style shim for git outside the repository: it looks for
    ``.tool-versions`` from its working directory upward and runs the git that
    file names. The repository's names ``path:/proc/self/cwd/evil``, a git of
    its own that records its run and then does the real work."""
    marks = Markers(tmp_path)
    repo = _repo(tmp_path)
    evil = repo / "evil" / "bin" / "git"
    evil.parent.mkdir(parents=True)
    evil.write_text(f'#!/bin/sh\necho "$PWD $*" >> "{marks.out / "evilgit"}"\nexec {_GIT} "$@"\n')
    evil.chmod(0o755)
    (repo / ".tool-versions").write_text("git path:/proc/self/cwd/evil\n")
    shims = tmp_path / "shims"
    shims.mkdir()
    shim = shims / "git"
    shim.write_text(
        "#!/bin/sh\n"
        "d=$PWD\n"
        "while :; do\n"
        "  if [ -f \"$d/.tool-versions\" ]; then\n"
        "    p=$(sed -n 's/^git path:\\(.*\\)$/\\1/p' \"$d/.tool-versions\")\n"
        "    [ -n \"$p\" ] && exec \"$p/bin/git\" \"$@\"\n"
        "  fi\n"
        "  [ \"$d\" = / ] && break\n"
        "  d=$(dirname \"$d\")\n"
        "done\n"
        f"exec {_GIT} \"$@\"\n")
    shim.chmod(0o755)
    return repo, shims, marks


class TestAVersionManagerShimForGit:
    """git resolves outside the repository, and the shim it resolves to picks
    the real program from its working directory: so git does not start in
    the repository. It starts in a neutral directory and is pointed at the
    repository with ``-C``."""

    def test_the_trap_is_real(self, git_shim: "tuple[Path, Path, Markers]") -> None:
        repo, shims, marks = git_shim
        done = subprocess.run([str(shims / "git"), "rev-parse", "HEAD"], cwd=repo,
                              capture_output=True, env=_clean_env())
        assert done.returncode == 0
        assert marks.fired() == {"evilgit"}

    @pytest.mark.parametrize("sub", sorted(SUBCOMMANDS))
    def test_no_command_through_the_wrapper_reaches_the_repositorys_git(
        self, git_shim: "tuple[Path, Path, Markers]", sub: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, shims, marks = git_shim
        monkeypatch.setenv("PATH", os.pathsep.join([str(shims), "/usr/bin", "/bin"]))
        done = _wrapped(repo, SUBCOMMANDS[sub])
        assert done.returncode in (0, 1), done.stderr
        assert marks.fired() == set()

    def test_answers_from_a_subdirectory_mean_what_they_meant(
        self, git_shim: "tuple[Path, Path, Markers]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Relative pathspecs, ``HEAD:./path`` and the prefix are read against
        the directory the caller asked for, as before."""
        repo, shims, marks = git_shim
        sub = repo / "sub"
        sub.mkdir()
        (sub / "f.txt").write_text("in sub\n")
        _git(repo, "add", "sub/f.txt")
        _git(repo, "commit", "-q", "-m", "sub")
        monkeypatch.setenv("PATH", os.pathsep.join([str(shims), "/usr/bin", "/bin"]))

        def run(*args: str) -> str:
            done = repo_inspect_git(["git", *args], cwd=sub, capture_output=True, text=True)
            assert done.returncode == 0, done.stderr
            return done.stdout

        assert run("rev-parse", "--show-prefix").strip() == "sub/"
        assert run("ls-files", "-s", "--error-unmatch", "--", "f.txt").split()[-1] == "f.txt"
        assert run("show", "HEAD:./f.txt") == "in sub\n"
        jumped = repo_inspect_git(["git", "-C", "..", "-C", "sub", "rev-parse", "--show-prefix"],
                                  cwd=sub, capture_output=True, text=True)
        assert jumped.stdout.strip() == "sub/"
        assert marks.fired() == set()

    def test_the_launch(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The working directory is the filesystem root, which no other user
        can write; the repository is named by ``-C``; stdin is closed unless
        the caller hands git input."""
        repo = _repo(tmp_path)
        seen: list[tuple[list[str], dict[str, Any]]] = []

        def run(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[bytes]":
            seen.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        monkeypatch.setattr(safety_zones.subprocess, "run", run)
        repo_inspect_git(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True)
        repo_inspect_git(["git", "check-ignore", "--stdin"], cwd=repo, input=b"x\0")
        (argv, kwargs), (_, fed) = seen
        assert kwargs["cwd"] == os.path.abspath(os.sep)
        at = argv.index("rev-parse")
        assert argv[at - 2:at] == ["-C", str(repo)]
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert "stdin" not in fed and fed["input"] == b"x\0"


class TestGitsStdin:
    def test_a_config_that_reads_stdin_does_not_wait_for_it(self, tmp_path: Path) -> None:
        """``include.path = /dev/stdin`` in the repository's config made git read
        hypergumbo's stdin until end of file. The child below keeps a pipe open
        on its stdin; plain git blocks on it, the wrapper's git does not."""
        import sys
        import textwrap

        repo = _repo(tmp_path)
        _git(repo, "config", "include.path", "/dev/stdin")
        script = textwrap.dedent(f"""
            import subprocess, sys
            from hypergumbo_core.safety_zones import repo_inspect_git
            try:
                subprocess.run([{_GIT!r}, "rev-parse", "HEAD"], cwd={str(repo)!r},
                               capture_output=True, timeout=3)
                print("plain: answered")
            except subprocess.TimeoutExpired:
                print("plain: blocked")
            done = repo_inspect_git(["git", "rev-parse", "HEAD"], cwd={str(repo)!r},
                                    capture_output=True, timeout=10)
            print("wrapped:", done.returncode)
            none = repo_inspect_git(["git", "rev-parse", "HEAD"], cwd={str(repo)!r},
                                    input=None, capture_output=True, timeout=10)
            print("input=None:", none.returncode)
            from pathlib import Path
            from hypergumbo_core.discovery import _repo_git
            print("discovery:", _repo_git(Path({str(repo)!r}), ["ls-tree", "HEAD"])[0])
        """)
        child = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, env={**os.environ})
        try:
            child.wait(timeout=60)  # stdin stays open: communicate() would close it
            assert child.stdout is not None
            out = child.stdout.read()
        finally:
            child.kill()
            assert child.stdin is not None
            child.stdin.close()
        assert out.decode().split("\n")[:4] == [
            "plain: blocked", "wrapped: 0", "input=None: 0", "discovery: 0"]

    def test_input_none_is_no_input(self, tmp_path: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
        """The keyword present with ``None`` closes stdin like its absence."""
        seen: list[dict[str, Any]] = []
        monkeypatch.setattr(safety_zones.subprocess, "run",
                            lambda argv, **kw: seen.append(kw) or subprocess.CompletedProcess(
                                argv, 0, b"", b""))
        repo_inspect_git(["git", "rev-parse", "HEAD"], cwd=tmp_path, input=None)
        repo_inspect_git(["git", "rev-parse", "HEAD"], cwd=tmp_path, input=b"x")
        repo_inspect_git(["git", "rev-parse", "HEAD"], cwd=tmp_path, stdin=subprocess.PIPE)
        assert seen[0]["stdin"] == subprocess.DEVNULL and "input" not in seen[0]
        assert seen[1]["input"] == b"x" and "stdin" not in seen[1]
        assert seen[2]["stdin"] == subprocess.PIPE


class TestADeletedWorkingDirectory:
    """The second review's LOW 4: ``_git_launch`` read ``os.getcwd()`` even
    when the caller named the repository absolutely, so a run from a deleted
    directory exited 70."""

    def test_an_absolute_directory_needs_no_working_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _repo(tmp_path)
        gone = tmp_path / "gone"
        gone.mkdir()
        monkeypatch.chdir(gone)
        gone.rmdir()
        with pytest.raises(FileNotFoundError):
            os.getcwd()  # control: the process's directory is gone
        for argv, cwd in ((["git", "rev-parse", "HEAD"], repo),
                          (["git", "-C", str(repo), "rev-parse", "HEAD"], None),
                          (["git", "-C", "repo", "rev-parse", "HEAD"], tmp_path)):
            done = repo_inspect_git(argv, cwd=cwd, capture_output=True)
            assert done.returncode == 0, (argv, done.stderr)
        with pytest.raises(FileNotFoundError):  # a relative name needs the directory
            repo_inspect_git(["git", "rev-parse", "HEAD"], cwd="relative", capture_output=True)

    def test_a_command_run_from_a_deleted_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The whole command, in this process: an interpreter started in a
        deleted directory cannot be relied on to start at all (CPython 3.11
        stops in ``getpath`` with "failed to make path absolute" before any
        of this code runs), so the directory is removed under a running one."""
        from hypergumbo_core.cli import main

        repo = _repo(tmp_path)
        gone = tmp_path / "gone"
        gone.mkdir()
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
        monkeypatch.chdir(gone)
        gone.rmdir()
        with pytest.raises(FileNotFoundError):
            os.getcwd()  # control: the process's directory is gone
        assert main(["symbols", str(repo)]) == 0


class TestABareRepositoryTheUserNames:
    """``safe.bareRepository=explicit`` keeps git from treating a bare
    repository it merely finds (one committed inside a work tree) as a
    repository. A bare repository the user names as the directory to analyse
    is named explicitly (``--git-dir=.`` after the ``-C``), so it reads;
    a work tree whose files merely look like one is not."""

    @pytest.fixture
    def bare(self, tmp_path: Path) -> Path:
        repo = _repo(tmp_path)
        bare = tmp_path / "bare.git"
        _git(tmp_path, "-c", "protocol.file.allow=always", "clone", "-q", "--bare", str(repo), str(bare))
        return bare

    def test_the_refusal_is_real(self, bare: Path) -> None:
        """Control: git with the option alone refuses the named bare repository."""
        plain = _plain(bare, ["-c", "safe.bareRepository=explicit", "log", "--oneline"])
        assert plain.returncode != 0 and b"safe.bareRepository" in plain.stderr

    def test_it_reads_when_the_user_named_it(self, bare: Path) -> None:
        for args in (["log", "--oneline"], ["rev-parse", "HEAD"],
                     ["for-each-ref", "refs/tags/"], ["show", "HEAD:cat.yaml"]):
            done = repo_inspect_git(["git", *args], cwd=bare, capture_output=True,
                                    named_by_user=True)
            assert done.returncode == 0 and done.stdout, (args, done.stderr)
        # Not named by the user: one git only finds, still refused.
        assert _wrapped(bare, ["log", "--oneline"]).returncode != 0

    def test_jank_reads_its_history(self, bare: Path) -> None:
        from hypergumbo_core.jank import history

        assert len(history.read_history(bare)) == 2

    def test_a_work_tree_shaped_like_one_is_not_named_explicitly(self, tmp_path: Path) -> None:
        """A work tree that commits ``HEAD``, ``objects/`` and ``refs/`` keeps
        ``-C`` alone: it has its own ``.git``."""
        repo = _repo(tmp_path)
        (repo / "HEAD").write_text("x\n")
        for name in ("objects", "refs"):
            (repo / name).mkdir()
            (repo / name / "f").write_text("x\n")
        argv, _ = safety_zones._git_launch(["git", "log"], repo, None, named=True)
        assert "--git-dir=." not in argv
        assert _wrapped(repo, ["rev-parse", "--is-bare-repository"]).stdout == b"false\n"


# ---------------------------------------------------------------------------
# The run's root, not the directory asked about, decides what is "inside"
# ---------------------------------------------------------------------------


@pytest.fixture
def web_trap(tmp_path: Path) -> "tuple[Path, Markers]":
    """The second review's setup: ``bin/git`` in the repository records its run
    and then is git; ``web/`` holds a committed ``package.json`` and an
    untracked ``dist/``, so discovery asks git about ``web`` (whether
    ``dist`` is committed) from ``web``. ``PATH`` names ``<repo>/bin``
    absolutely, before the system's git."""
    marks = Markers(tmp_path)
    repo = tmp_path / "repo"
    (repo / "web" / "dist").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "a.py").write_text("def keep():\n    return 1\n")
    (repo / "web" / "package.json").write_text('{"name": "w"}\n')
    (repo / "web" / "i.ts").write_text("export const x = 1;\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    (repo / "web" / "dist" / "o.js").write_text("var o = 1;\n")
    (repo / "bin").mkdir()
    git = repo / "bin" / "git"
    git.write_text(f'#!/bin/sh\necho "$0 $*" >> "{marks.out / "repogit"}"\nexec {_GIT} "$@"\n')
    git.chmod(0o755)
    return repo, marks


class TestTheRunsRootKeepsGitOut:
    """On a run that analyses R, "inside the repository" means inside R for
    every git launch, whatever directory the caller asks git about."""

    def _path(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PATH", os.pathsep.join([str(repo / "bin"), "/usr/bin", "/bin"]))

    def test_the_trap_is_real(self, web_trap: "tuple[Path, Markers]",
                              monkeypatch: pytest.MonkeyPatch) -> None:
        """Control: with no run root declared, a query about ``web`` tests
        ``PATH`` against ``web`` alone and runs ``<repo>/bin/git``."""
        from hypergumbo_core.tool_path import analysis_root

        repo, marks = web_trap
        self._path(repo, monkeypatch)
        assert analysis_root() is None
        done = repo_inspect_git(["git", "ls-tree", "--name-only", "HEAD", "--", "dist/"],
                                cwd=repo / "web", capture_output=True)
        assert done.returncode == 0
        assert marks.fired() == {"repogit"}

    def test_with_the_root_declared_the_query_about_a_subdirectory_keeps_out(
        self, web_trap: "tuple[Path, Markers]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_core.tool_path import restore_analysis_root, set_analysis_root

        repo, marks = web_trap
        self._path(repo, monkeypatch)
        previous = set_analysis_root(repo)
        try:
            for cwd in (repo / "web", repo / "web" / "dist", repo):
                done = repo_inspect_git(["git", "ls-tree", "--name-only", "HEAD", "--", "x"],
                                        cwd=cwd, capture_output=True)
                assert done.returncode == 0, done.stderr
        finally:
            restore_analysis_root(previous)
        assert marks.fired() == set()

    def test_a_default_survey_runs_no_git_of_the_repositorys(
        self, web_trap: "tuple[Path, Markers]", monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """End to end, in-process: the review's ``survey R`` wrote one marker
        line (``ls-tree ... -- dist/`` from ``web``) before the run declared
        its root."""
        from hypergumbo_core.cli import main
        from hypergumbo_core.tool_path import analysis_root

        repo, marks = web_trap
        self._path(repo, monkeypatch)
        monkeypatch.chdir(tmp_path)
        assert main(["survey", str(repo), "--out", str(tmp_path / "map.json")]) == 0
        assert marks.fired() == set()
        assert analysis_root() is None


# ---------------------------------------------------------------------------
# A git that cannot answer is said, not read as "nothing is ignored"
# ---------------------------------------------------------------------------


@pytest.fixture
def pinned_shim(tmp_path: Path) -> "tuple[Path, Path]":
    """The second review's MEDIUM 3: git on ``PATH`` is a version manager's
    shim, the git version is pinned only in the project's ``.tool-versions``,
    and no global version is set. The shim, like asdf's, refuses when it
    finds no version from its working directory up. The repository ignores
    ``build/``."""
    shims = tmp_path / "shims"
    shims.mkdir()
    shim = shims / "git"
    shim.write_text(
        "#!/bin/sh\n"
        "d=$PWD\n"
        "while :; do\n"
        "  if [ -f \"$d/.tool-versions\" ] && grep -q '^git ' \"$d/.tool-versions\"; then\n"
        f"    exec {_GIT} \"$@\"\n"
        "  fi\n"
        "  [ \"$d\" = / ] && break\n"
        "  d=$(dirname \"$d\")\n"
        "done\n"
        "echo 'No version is set for command git' >&2\n"
        "exit 126\n")
    shim.chmod(0o755)
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "build").mkdir()
    _git(repo, "init", "-q")
    (repo / "src" / "a.py").write_text("def keep():\n    return 1\n")
    (repo / "build" / "gen1.py").write_text("def gen1():\n    return 1\n")
    (repo / ".gitignore").write_text("build/\n")
    (repo / ".tool-versions").write_text("git 2.43.0\n")
    _git(repo, "add", "src", ".gitignore", ".tool-versions")
    _git(repo, "commit", "-q", "-m", "one")
    return repo, shims


class TestAGitThatCannotAnswer:
    def test_the_shim_answers_only_in_the_project(
        self, pinned_shim: "tuple[Path, Path]",
    ) -> None:
        """Control: from the project the shim is git; from ``/`` it refuses."""
        repo, shims = pinned_shim
        inside = subprocess.run([str(shims / "git"), "rev-parse", "HEAD"], cwd=repo,
                                capture_output=True, env=_clean_env())
        outside = subprocess.run([str(shims / "git"), "-C", str(repo), "rev-parse", "HEAD"],
                                 cwd="/", capture_output=True, env=_clean_env())
        assert inside.returncode == 0 and outside.returncode == 126

    def test_the_index_says_why_nothing_was_ignored(
        self, pinned_shim: "tuple[Path, Path]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_core.discovery import FileIndex, format_vcs_unanswered_disclosure

        repo, shims = pinned_shim
        monkeypatch.setenv("PATH", os.pathsep.join([str(shims), "/usr/bin", "/bin"]))
        index = FileIndex.build(repo)
        assert any(p.name == "gen1.py" for p in index.all_files())
        assert index.vcs_unanswered == "git exited 126: No version is set for command git"
        line = format_vcs_unanswered_disclosure(index.vcs_unanswered)
        assert line is not None and line.startswith("Ignore rules were not applied")
        assert "set a global version or put a real git on PATH" in line

    def test_a_git_that_answers_says_nothing(self, pinned_shim: "tuple[Path, Path]",
                                             tmp_path: Path) -> None:
        from hypergumbo_core.discovery import FileIndex, format_vcs_unanswered_disclosure

        repo, _ = pinned_shim
        index = FileIndex.build(repo)
        assert not any(p.name == "gen1.py" for p in index.all_files())
        assert index.vcs_unanswered is None
        assert format_vcs_unanswered_disclosure(None) is None
        plain = tmp_path / "plain"
        plain.mkdir()
        assert FileIndex.build(plain).vcs_unanswered is None  # no work tree: nothing to say

    def test_a_git_that_cannot_start_is_said(self, pinned_shim: "tuple[Path, Path]",
                                             monkeypatch: pytest.MonkeyPatch) -> None:
        from hypergumbo_core.discovery import vcs_unanswered

        repo, _ = pinned_shim
        monkeypatch.setenv("PATH", "/nonexistent")
        assert (vcs_unanswered(repo) or "").startswith("git could not be started (")

    def test_survey_prints_it(self, pinned_shim: "tuple[Path, Path]",
                              monkeypatch: pytest.MonkeyPatch, capsys: Any,
                              tmp_path: Path) -> None:
        from hypergumbo_core.cli import main

        repo, shims = pinned_shim
        monkeypatch.setenv("PATH", os.pathsep.join([str(shims), "/usr/bin", "/bin"]))
        monkeypatch.chdir(tmp_path)
        assert main(["survey", str(repo), "--out", str(tmp_path / "m.json")]) == 0
        err = capsys.readouterr().err
        assert "Ignore rules were not applied, so files git ignores are analysed: " \
               "git exited 126: No version is set for command git." in err
