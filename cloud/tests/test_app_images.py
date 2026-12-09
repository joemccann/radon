"""P3 app-plane images: buildable, host-default, never Gateway/Caddy/docker.sock."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

CLOUD_ROOT =Path(__file__).resolve().parents[1]
REPO_ROOT = CLOUD_ROOT.parent
DOCKER_APP = REPO_ROOT / "docker" / "app"
PYTHON_DF = DOCKER_APP / "Dockerfile.python"
NODE_DF = DOCKER_APP / "Dockerfile.node"
DOCKERIGNORE = DOCKER_APP / ".dockerignore"
# nodejs.org SHASUMS256.txt for node-v22.24.0-linux-x64.tar.xz (2026-12-07 security release).
NODE_22_24_TARBALL_SHA256 = (
    "d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2"
)
FLEET_DROPIN = (
    CLOUD_ROOT / "services" / "radon-.service.d" / "runtime-container.conf.example"
)
APP_UNITS = (
    "radon-api.service",
    "radon-nextjs.service",
    "radon-relay.service",
    "radon-monitor.service",
    "radon-newsfeed.service",
)
BOOTSTRAP = CLOUD_ROOT / "scripts" / "bootstrap-control-plane.sh"
SETUP = CLOUD_ROOT / "scripts" / "setup-vps.sh"
HELPER = CLOUD_ROOT / "scripts" / "deploy-root-helper.sh"


def _function_body(script: str, name: str) -> str:
    match = re.search(
        rf"^{name}\(\)\s*\{{\s*\n(.+?)\n\}}\s*$",
        script,
        re.DOTALL | re.MULTILINE,
    )
    assert match, f"{name}() function not found"
    return match.group(1)


def _readonly_array(script: str, name: str) -> str:
    match = re.search(rf"readonly(?: -a)? {name}=\((.*?)\)", script, re.DOTALL)
    assert match, f"{name} array not found"
    return match.group(1)


def _from_images(text: str) -> list[str]:
    # Stage aliases inherit the same digest-pinned parent, rather than pulling a tag.
    aliases: dict[str, str] = {}
    images = []
    for line in text.splitlines():
        if line.startswith("FROM "):
            fields = line.split()
            image = aliases.get(fields[1], fields[1])
            images.append(image)
            if len(fields) == 4 and fields[2].upper() == "AS":
                aliases[fields[3]] = image
    return images


def _final_user(text: str) -> str | None:
    last_from = 0
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("FROM "):
            last_from = i
    user = None
    for line in lines[last_from:]:
        if line.startswith("USER "):
            user = line.split()[1]
    return user


def _start_lines(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if line.startswith(("CMD", "ENTRYPOINT", "CMD ", "ENTRYPOINT "))
    ]


def _dropin_for(unit: str) -> Path:
    # The SHIPPED drop-in, not the deleted `.conf.example`. R-420.
    return CLOUD_ROOT / "services" / f"{unit}.d" / "runtime-container.conf"


class TestImageWorkflowTokenScope:
    """The PR build path must never hold a token that can write GHCR."""

    WF_DIR = CLOUD_ROOT.parent / ".github" / "workflows"

    def test_reusable_workflow_is_call_only_with_no_own_permissions(self) -> None:
        text = (self.WF_DIR / "app-images.yml").read_text(encoding="utf-8")
        assert "workflow_call:" in text
        assert "pull_request:" not in text
        assert "packages: write" not in text

    def test_pr_caller_grants_read_only(self) -> None:
        text = (self.WF_DIR / "app-images-pr.yml").read_text(encoding="utf-8")
        assert "pull_request:" in text
        assert "contents: read" in text
        assert ": write" not in text
        assert "uses: ./.github/workflows/app-images.yml" in text

    def test_main_push_caller_still_grants_publish(self) -> None:
        text = (self.WF_DIR / "ci.yml").read_text(encoding="utf-8")
        assert "packages: write" in text

    MAIN_PUSH = "github.ref == 'refs/heads/main' && github.event_name == 'push'"

    @pytest.mark.parametrize("inspect_status", [0, 1])
    def test_pull_request_registry_calls_are_read_only(self, tmp_path, inspect_status) -> None:
        """PR jobs may look up a public tag (input-hash reuse), never write one.

        Every step that drives `imagetools` and is reachable on a pull request
        runs here with a docker that logs its argv, for both lookup outcomes.
        """
        import os

        jobs = yaml.safe_load((self.WF_DIR / "app-images.yml").read_text(encoding="utf-8"))["jobs"]
        values = {
            "${{ steps.pyimage.outputs.tag }}": "ghcr.io/joemccann/radon-python:ihash-" + "a" * 64,
            "${{ steps.pyimage.outputs.hash }}": "a" * 64,
            "${{ steps.pyimage.outputs.payload }}": "a" * 64,
            "${{ github.sha }}": "c" * 40,
        }
        docker = tmp_path / "bin" / "docker"
        docker.parent.mkdir()
        docker.write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$*" >> "$CALL_LOG"\n'
            'if [ "$3" = inspect ] && [ "${5:-}" = --raw ]; then echo manifest; exit 0; fi\n'
            'if [ "$3" = inspect ]; then exit "$INSPECT_STATUS"; fi\n'
            "exit 0\n",
            encoding="utf-8",
        )
        docker.chmod(0o755)
        log = tmp_path / "docker.log"
        exercised = []
        for job_name, job in jobs.items():
            for step in job.get("steps", []):
                script = step.get("run", "")
                condition = str(step.get("if", ""))
                if "imagetools" not in script:
                    continue
                if condition.startswith(self.MAIN_PUSH) and "||" not in condition:
                    continue
                for expression, value in values.items():
                    script = script.replace(expression, value)
                assert "${{" not in script, f"{job_name}/{step['name']}: unknown interpolation"
                env = {
                    "PATH": f"{docker.parent}{os.pathsep}{os.environ['PATH']}",
                    "CALL_LOG": str(log),
                    "INSPECT_STATUS": str(inspect_status),
                    "GITHUB_OUTPUT": str(tmp_path / "github-output"),
                    "GITHUB_EVENT_NAME": "pull_request",
                    "GITHUB_REF": "refs/pull/7/merge",
                    **{key: str(value) for key, value in (step.get("env") or {}).items()},
                }
                completed = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                    env=env, capture_output=True, text=True, check=False,
                )
                assert completed.returncode == 0, f"{step['name']}: {completed.stderr}"
                exercised.append(step["name"])
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        assert {
            "Reuse identical python image",
            "Reuse identical model gateway image",
            "Reuse verified client disk bounds",
        } <= set(exercised)
        assert calls, "no PR-reachable registry lookup ran"
        assert all(call.startswith("buildx imagetools inspect ") for call in calls), calls
        assert not any("--raw" in call or "buildcache" in call for call in calls), calls


@pytest.mark.parametrize("dockerfile", [PYTHON_DF, NODE_DF], ids=lambda p: p.name)
def test_every_production_base_is_digest_pinned(dockerfile: Path) -> None:
    """DS-2026-10-09-01 / DS-2026-10-11-03: a tag-only FROM lets a registry
    republish change the production image on the next rebuild."""
    images = _from_images(dockerfile.read_text(encoding="utf-8"))
    assert images
    unpinned = [i for i in images if not re.search(r"@sha256:[0-9a-f]{64}$", i)]
    assert not unpinned, f"{dockerfile.name} has tag-only bases: {unpinned}"


class TestAppDockerfilesExist:
    def test_python_dockerfile_exists(self) -> None:
        assert PYTHON_DF.is_file()

    def test_node_dockerfile_exists(self) -> None:
        assert NODE_DF.is_file()

    def test_dockerignore_exists(self) -> None:
        assert DOCKERIGNORE.is_file()


class TestPythonImage:
    def test_base_and_cmd(self) -> None:
        text = PYTHON_DF.read_text(encoding="utf-8")
        images = _from_images(text)
        # DS-2026-10-09-01: the runtime base is digest-pinned like the vendor stage.
        assert re.fullmatch(r"python:3\.13\.\d+-slim@sha256:[0-9a-f]{64}", images[-1])
        assert len(images) == 7
        assert len(set(images)) == 2
        for image in images[:2]:
            assert re.fullmatch(r"node:22\.23\.4-bookworm-slim@sha256:[0-9a-f]{64}", image)
        # Docker Hub has no node:22.24.0-bookworm-slim yet (2026-12-09). The
        # published digest stays the OS base; the runtime is the upstream tarball.
        assert text.count(NODE_22_24_TARBALL_SHA256) == 3
        assert text.count("node --version | grep -qx 'v22.24.0'") == 3
        assert f"FROM {images[0]} AS vendor-clis" in text
        assert f"FROM {images[1]} AS chart-runtime" in text
        assert "COPY requirements.txt" in text
        assert "scripts/requirements-api.txt" in text
        assert "WORKDIR /home/radon/radon" in text
        assert "uvicorn" in text
        assert "scripts.api.server:app" in text
        assert "0.0.0.0" in text
        assert "8321" in text
        assert "--proxy-headers" in text
        assert "127.0.0.1" in text

    def test_chart_runtime_ships_locked_d3_and_local_fonts_read_only(self) -> None:
        text = PYTHON_DF.read_text(encoding="utf-8")
        stage = text.split(" AS chart-runtime", 1)[1].split("\nFROM ", 1)[0]
        assert "WORKDIR /opt/radon-charts" in stage
        assert "COPY docker/app/chart-runtime/package.json docker/app/chart-runtime/package-lock.json ./" in stage
        assert "npm ci --ignore-scripts --omit=dev --no-audit --no-fund" in stage
        package = json.loads((DOCKER_APP / "chart-runtime/package.json").read_text())
        lock = json.loads((DOCKER_APP / "chart-runtime/package-lock.json").read_text())
        assert package["dependencies"] == {"d3": "7.9.0"}
        assert lock["packages"][""]["dependencies"] == package["dependencies"]
        assert lock["packages"]["node_modules/d3"]["version"] == "7.9.0"
        assert lock["packages"]["node_modules/d3"]["integrity"].startswith("sha512-")
        assert "COPY --from=chart-runtime /opt/radon-charts /opt/radon-charts" in text
        assert "COPY web/public/fonts/Inter-Variable.woff2 web/public/fonts/IBMPlexMono-400.woff2 /opt/radon-charts/fonts/" in text
        assert "RUN chmod -R a-w /opt/radon-charts" in text
        assert text.index("RUN chmod -R a-w /opt/radon-charts") < text.index("USER radon")
        for name in ("Inter-Variable.woff2", "IBMPlexMono-400.woff2"):
            assert (REPO_ROOT / "web/public/fonts" / name).is_file()

    def test_user_radon_is_final(self) -> None:
        text = PYTHON_DF.read_text(encoding="utf-8")
        assert _final_user(text) == "radon"
        assert "--uid 1000" in text
        assert "chmod 755 /home/radon" in text

    def test_application_code_is_not_writable_by_the_runtime_user(self) -> None:
        """Code COPYs must stay root-owned; only genuinely writable paths
        (the radon home itself, created by useradd) belong to the runtime
        user. A `--chown` on the code COPY or a recursive chown over the
        home tree hands the import tree to the uid the service runs as."""
        text = PYTHON_DF.read_text(encoding="utf-8")
        copy_lines = [line for line in text.splitlines() if line.startswith("COPY ")]
        assert copy_lines, "expected COPY lines in Dockerfile.python"
        for line in copy_lines:
            assert "--chown" not in line, line
        assert "chown -R radon:radon /home/radon" not in text

    def test_pinned_python_playwright_installs_and_launches_headless_chromium(self) -> None:
        text = PYTHON_DF.read_text(encoding="utf-8")
        install = "python -m playwright install --with-deps --only-shell chromium"
        launch = "chromium.launch(headless=True)"

        assert "ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright" in text
        assert install in text
        # Playwright 1.65's driver node needs libatomic.so.1. The slim base
        # does not ship it, and --with-deps never runs if the driver cannot start.
        assert "apt-get install -y --no-install-recommends libatomic1" in text
        assert text.index("libatomic1") < text.index(install)
        assert "npx playwright" not in text
        assert "bun x playwright" not in text
        assert text.index("RUN python -m pip install") < text.index(install)
        assert text.index(install) < text.index("COPY scripts ./scripts")
        assert "sync_playwright" in text
        assert launch in text
        assert text.index("USER radon") < text.index(launch)

    def test_monitor_logs_are_writable_without_owning_application_code(self) -> None:
        text = PYTHON_DF.read_text(encoding="utf-8")
        provision = "install -d -o radon -g radon -m 0755 /home/radon/radon/logs"
        assert provision in text
        assert text.index(provision) < text.index("USER radon")
        # Require a real build-time filesystem check under the final runtime uid,
        # including rotation (which also needs directory write permission).
        smoke = text.split("# Monitor log permissions smoke", 1)[1]
        assert text.index("USER radon") < text.index("# Monitor log permissions smoke")
        for check in (
            "assert os.geteuid() == 1000",
            'assert not os.access(".", os.W_OK)',
            'assert not os.access("scripts", os.W_OK)',
            'assert not os.access("scripts/monitor_daemon/run.py", os.W_OK)',
            "log_dir.mkdir(exist_ok=True)",
            "RotatingFileHandler(",
            "handler.emit(",
            "handler.doRollover()",
        ):
            assert check in smoke


class TestNodeImage:
    def test_base_copies_and_cmd(self) -> None:
        text = NODE_DF.read_text(encoding="utf-8")
        images = _from_images(text)
        # DS-2026-10-11-03: both stages are digest-pinned like the Python image.
        assert re.fullmatch(r"node:22\.23\.4-bookworm-slim@sha256:[0-9a-f]{64}", images[-1])
        assert text.count(NODE_22_24_TARBALL_SHA256) == 1
        assert "node --version | grep -qx 'v22.24.0'" in text
        assert images[0] == (
            "oven/bun:1.4.4@sha256:1d22548f177f4ff38e0c15baa3c2c46c6c2060ba2d1bc573bb4720b407548f1d"
        )
        assert "1.4.4" in text
        assert "COPY web/" in text or "COPY web" in text
        assert "scripts/" in text
        assert "bun install --frozen-lockfile" in text
        assert "bun run build" in text
        assert "playwright" in text.lower()
        assert "bunx" not in text
        assert "next start" in text or '"next", "start"' in text or "npm run start" in text

    def test_playwright_install_uses_repo_root_binary(self) -> None:
        """Newsfeed imports playwright from the repo-root package
        (scripts/newsfeed/browser.js). `bun x playwright install` from
        WORKDIR web fetched a CLI revision that was not
        chromium_headless_shell-1217, so launch failed with Executable
        doesn't exist and the unit crash-looped (page 3e952746).
        """
        text = NODE_DF.read_text(encoding="utf-8")
        assert "bun x playwright" not in text
        assert "./node_modules/.bin/playwright install chromium chromium-headless-shell" in text
        workdir = None
        install_workdir = None
        for line in text.splitlines():
            if line.startswith("WORKDIR "):
                workdir = line.split(maxsplit=1)[1].strip()
            if "node_modules/.bin/playwright install" in line:
                install_workdir = workdir
        assert install_workdir == "/home/radon/radon", install_workdir

    def test_user_radon_is_final(self) -> None:
        text = NODE_DF.read_text(encoding="utf-8")
        assert _final_user(text) == "radon"
        assert "--uid 1000" in text
        assert "chmod 755 /home/radon" in text
        assert "web/public/data" in text
        assert "socat" in text

    def test_runtime_writes_do_not_require_a_recursive_chown_layer(self) -> None:
        """A final recursive chown copied the entire 4.7 GB filesystem into a
        new layer on every source change. Keep immutable dependency and source
        trees readable, and own only the cache/data paths written at runtime.
        """
        text = NODE_DF.read_text(encoding="utf-8")
        assert "chown -R radon:radon /home/radon/radon /ms-playwright" not in text
        assert "rm -rf /home/radon/radon/web/.next/cache" in text
        assert "install -d -o radon -g radon" in text
        assert "/home/radon/radon/web/.next/cache" in text
        assert "/home/radon/radon/web/public/data" in text

    def test_node_image_build_receives_the_release_sha(self) -> None:
        text = NODE_DF.read_text(encoding="utf-8")
        assert "ARG RADON_RELEASE_SHA" in text
        assert "ENV RADON_RELEASE_SHA=$RADON_RELEASE_SHA" in text
        workflow = (REPO_ROOT / ".github" / "workflows" / "app-images.yml").read_text(encoding="utf-8")
        assert "RADON_RELEASE_SHA=${{ github.sha }}" in workflow

    def test_node_image_build_receives_the_derived_release_version(self) -> None:
        text = NODE_DF.read_text(encoding="utf-8")
        assert "ARG RADON_RELEASE_VERSION" in text
        assert "ENV RADON_RELEASE_VERSION=$RADON_RELEASE_VERSION" in text
        workflow = (REPO_ROOT / ".github" / "workflows" / "app-images.yml").read_text(encoding="utf-8")
        node = workflow.split("  node-image:", 1)[1]
        assert "fetch-depth: 0" in node
        assert "python3 scripts/release_version.py" in node
        assert "RADON_RELEASE_VERSION=${{ steps.release.outputs.version }}" in node

    def test_clerk_public_env_is_required_at_build(self, tmp_path) -> None:
        text = NODE_DF.read_text(encoding="utf-8")
        assert 'ARG NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY=""' not in text
        assert "NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY" in text
        assert 'test -n "$NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY"' in text
        # Runtime env cannot repair a client bundle baked without the key.
        assert ".next/static" in text
        assert "grep -RF" in text
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_app_runtime import _run
        result = _run(tmp_path, ["run", "radon-nextjs.service"])
        assert result.returncode == 0, result.stderr
        run_line = next(line for line in result.docker_log.read_text().splitlines() if line.startswith("run "))
        assert run_line.endswith(" /usr/local/bin/next-clerk-guard")


class TestImageSafety:
    def test_docker_app_files_omit_docker_sock(self) -> None:
        for path in DOCKER_APP.iterdir():
            if path.is_file():
                assert "docker.sock" not in path.read_text(encoding="utf-8"), path.name

    def test_dockerfiles_do_not_from_caddy(self) -> None:
        for path in (PYTHON_DF, NODE_DF):
            for image in _from_images(path.read_text(encoding="utf-8")):
                assert "caddy" not in image.lower(), path.name

    def test_dockerfiles_do_not_start_ib_gateway(self) -> None:
        for path in (PYTHON_DF, NODE_DF):
            text = path.read_text(encoding="utf-8")
            for line in _start_lines(text):
                assert "ib-gateway" not in line.lower(), path.name
            assert "privileged" not in text.lower()

    def test_dockerignore_pins(self) -> None:
        text = DOCKERIGNORE.read_text(encoding="utf-8")
        for pattern in (
            ".git",
            "data/replica.db",
            "**/.env",
            "cloud/",
            "docker/ib-gateway",
            "scripts/tests/",
            "scripts/api/tests/",
            "web/tests/",
            "web/e2e/",
        ):
            assert pattern in text, pattern


def _dockerignore_patterns() -> list[str]:
    return [
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _dockerignore_regex(pattern: str) -> re.Pattern[str]:
    """moby/patternmatcher: `**` spans directories, `*` and `?` stop at `/`."""
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            i += 2
            if i >= len(pattern) or pattern[i] == "/":
                out += "(.*/)?"
                i += 1
            else:
                out += ".*"
            continue
        ch = pattern[i]
        if ch == "*":
            out += "[^/]*"
        elif ch == "?":
            out += "[^/]"
        else:
            out += re.escape(ch)
        i += 1
    return re.compile("^" + out + "$")


def _dockerignore_excludes(patterns: list[str], path: str) -> bool:
    """Pure-Python evaluator for a build context path (no docker binary here).

    Docker semantics: the LAST matching pattern wins, `!` re-includes, and a
    pattern that matches any parent directory of ``path`` matches ``path``
    (``MatchesOrParentMatches``). Patterns are anchored at the context root.
    """
    parts = path.split("/")
    candidates = [path] + ["/".join(parts[:n]) for n in range(len(parts) - 1, 0, -1)]
    excluded = False
    for raw in patterns:
        negate = raw.startswith("!")
        regex = _dockerignore_regex((raw[1:] if negate else raw).strip("/"))
        if any(regex.match(candidate) for candidate in candidates):
            excluded = not negate
    return excluded


class TestDockerContextExcludesEveryEnvFile:
    """R-443: `.dockerignore` excluded only the literal `**/.env`, while
    `COPY scripts/ ./scripts` and `COPY web/ ./web` take everything else in
    the context. The gitignored secret files the repo itself enumerates
    (`.env.local`, `.env.*.local`, `.env.production`, `.env.ib-mode`) were
    not matched, and the Dockerfile header says to build from the repo root
    on a workstation where they exist. CI is a clean checkout; this bites a
    laptop build pushed under a 40-hex tag, which the runtime accepts.
    """

    SECRET_FILES = (
        ".env",
        ".env.ib-mode",
        ".env.local",
        ".env.production",
        ".env.development",
        "web/.env",
        "web/.env.local",
        "web/.env.production.local",
        "scripts/.env",
        "scripts/api/.env.local",
    )
    KEPT_FILES = (
        ".env.example",
        "web/.env.example",
        "web/.env.local.example",
        "web/next-env.d.ts",
        "scripts/lib/env.py",
    )

    def test_matcher_follows_docker_semantics(self) -> None:
        assert _dockerignore_excludes(["cloud/"], "cloud/tests/x.py")
        assert _dockerignore_excludes(["**/node_modules"], "web/node_modules/a/b.js")
        assert not _dockerignore_excludes([".git"], "web/.gitkeep")
        assert not _dockerignore_excludes(["data/replica.db"], "web/data/replica.db")
        assert _dockerignore_excludes(["**/.env"], "web/.env")
        assert not _dockerignore_excludes(["**/.env"], "web/.env.local")
        assert _dockerignore_excludes(["**/.env*"], "web/.env.local")
        assert not _dockerignore_excludes(
            ["**/.env*", "!**/.env.example"], "web/.env.example"
        )

    @pytest.mark.parametrize("path", SECRET_FILES)
    def test_gitignored_secret_files_stay_out_of_the_context(self, path: str) -> None:
        assert _dockerignore_excludes(_dockerignore_patterns(), path), path

    @pytest.mark.parametrize("path", KEPT_FILES)
    def test_examples_and_env_named_source_stay_in_the_context(self, path: str) -> None:
        assert not _dockerignore_excludes(_dockerignore_patterns(), path), path

    def test_every_tracked_env_file_in_the_context_is_an_example(self) -> None:
        tracked = subprocess.check_output(
            ["git", "ls-files"], cwd=REPO_ROOT, text=True
        ).split("\n")
        env_like = [p for p in tracked if p and Path(p).name.startswith(".env")]
        assert env_like, "git ls-files returned no .env* files"
        patterns = _dockerignore_patterns()
        for path in env_like:
            in_context = not _dockerignore_excludes(patterns, path)
            outside_pruned_dirs = not path.startswith(("cloud/", "docker/ib-gateway/"))
            assert in_context == (path.endswith(".example") and outside_pruned_dirs), path


class TestRuntimeContainerDropin:
    def test_fleet_example_is_commented_and_forbids_install(self) -> None:
        assert FLEET_DROPIN.is_file()
        text = FLEET_DROPIN.read_text(encoding="utf-8")
        assert "docker.sock" not in text
        assert "DO NOT" in text or "MUST NOT" in text
        assert "radon-ib-gateway" in text
        assert "radon-health" in text
        for line in text.splitlines():
            if line.strip():
                assert line.lstrip().startswith("#")

    def test_per_unit_dropins_call_the_wrapper(self) -> None:
    # R-420: the per-unit drop-ins are LIVE artifacts now — `bootstrap-control-
    # plane.sh` and `refresh_install_file` install the real `.conf` for all five
    # on every deploy — so the `.conf.example` files that said "MUST NOT be
    # installed" were deleted and these assertions moved onto the shipped file.
    # The FLEET template (`radon-.service.d`) keeps its example: nothing installs
    # a fleet-wide runtime-container drop-in, and it exists to say so.
        for unit in APP_UNITS:
            path = _dropin_for(unit)
            assert path.is_file(), unit
            text = path.read_text(encoding="utf-8")
            assert "docker.sock" not in text, unit
            assert "RADON_RUNTIME=container" in text, unit
            assert "radon-app-runtime run %n" in text, unit
            assert "NotifyAccess=all" in text, unit
            assert "User=root" in text, unit

    def test_example_not_in_bootstrap_sources(self) -> None:
        sources = _readonly_array(BOOTSTRAP.read_text(encoding="utf-8"), "SOURCES")
        assert "runtime-container.conf.example" not in sources

    def test_example_not_in_setup_service_files(self) -> None:
        units = _readonly_array(SETUP.read_text(encoding="utf-8"), "SERVICE_FILES")
        assert "runtime-container.conf.example" not in units

    def test_fleet_dropin_installs_only_common_conf(self) -> None:
        body = _function_body(SETUP.read_text(encoding="utf-8"), "install_fleet_dropin")
        assert "common.conf" in body
        assert "runtime-container" not in body

    def test_helper_control_plane_includes_runtime_wrapper(self) -> None:
        sources = _readonly_array(HELPER.read_text(encoding="utf-8"), "CONTROL_PLANE_SOURCES")
        targets = _readonly_array(HELPER.read_text(encoding="utf-8"), "CONTROL_PLANE_TARGETS")
        assert "scripts/radon-app-runtime.sh" in sources
        assert "/usr/local/sbin/radon-app-runtime" in targets
        assert "runtime-container.conf.example" not in sources

    def test_live_dropins_are_control_plane_and_type_simple(self) -> None:
        sources = _readonly_array(BOOTSTRAP.read_text(encoding="utf-8"), "SOURCES")
        helper = _readonly_array(HELPER.read_text(encoding="utf-8"), "CONTROL_PLANE_SOURCES")
        assert "radon-ib-gateway.service.d" not in sources
        assert "radon-health.service.d" not in sources
        for unit in APP_UNITS:
            rel = f"services/{unit}.d/runtime-container.conf"
            live = CLOUD_ROOT / "services" / f"{unit}.d" / "runtime-container.conf"
            assert live.is_file(), unit
            text = live.read_text(encoding="utf-8")
            assert "Type=simple" in text, unit
            assert "WatchdogSec=infinity" in text, unit
            assert "ExecStart=/usr/local/sbin/radon-app-runtime run %n" in text, unit
            assert "ExecStartPre=" in text, unit
            assert "ib-gateway" not in text, unit
            assert rel in sources, unit
            assert rel in helper, unit
