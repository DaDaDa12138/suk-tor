"""Unit tests for the remote release manager (no Docker/SSH/production)."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("release_remote", ROOT / "scripts" / "release_remote.py")
rr = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(rr)

IMAGE = "nick404/suk"
A = "sha256:" + "a" * 64
B = "sha256:" + "b" * 64
C = "sha256:" + "c" * 64


def image_id(ch: str) -> str:
    return "sha256:" + ch * 64


class FakeDocker:
    def __init__(self):
        self.images: dict[str, dict] = {}
        self.remote: dict[str, str] = {}
        self.container: dict | None = None
        self.calls: list[tuple] = []
        self.healthy: set[str] = set()
        self.gate_ok = True
        self.pull_error: set[str] = set()
        self.compose_up_error: Exception | None = None
        self.compose_up_fail: set[str] = set()
        self.health_fail: set[str] = set()
        self.stop_error: Exception | None = None

    def add(self, tag: str, digest: str, iid: str):
        data = {"Id": iid, "RepoDigests": [f"{IMAGE}@{digest}"]}
        self.images[f"{IMAGE}:{tag}"] = data
        self.images[f"{IMAGE}@{digest}"] = data
        self.remote[f"{IMAGE}:{tag}"] = digest
        self.healthy.add(iid)
        return data

    def set_running(self, iid: str):
        self.container = {"Image": iid, "State": {"Health": {"Status": "healthy"}}}

    def remote_digest(self, ref: str):
        return self.remote.get(ref)

    def pull(self, ref: str):
        self.calls.append(("pull", ref))
        if ref in self.pull_error:
            raise rr.ReleaseError(f"pull failed: {ref}")
        if ref in self.remote and self.remote[ref] in {d.split("@", 1)[1] for d in self.images if "@" in d}:
            self.images[ref] = self.images[f"{IMAGE}@{self.remote[ref]}"]

    def inspect_image(self, ref: str):
        self.calls.append(("inspect_image", ref))
        if ref not in self.images:
            raise rr.ReleaseError(f"image not found: {ref}")
        return self.images[ref]

    def inspect_container(self, name: str = "suk"):
        return self.container

    def compose_stop(self):
        self.calls.append(("stop",))
        if self.stop_error:
            raise self.stop_error
        self.container = None

    def compose_up(self, image_ref: str):
        self.calls.append(("up", image_ref))
        if self.compose_up_error:
            raise self.compose_up_error
        if image_ref in self.compose_up_fail:
            raise rr.ReleaseError(f"compose up failed: {image_ref}")
        digest = image_ref.split("@", 1)[1]
        self.set_running(self.images[image_ref]["Id"])

    def logs_tail(self, lines: int = 80):
        return "synthetic log tail"

    def run_gate(self, image_ref: str, target: str, min_safe: str):
        self.calls.append(("gate", image_ref, target))
        if not self.gate_ok:
            raise rr.ReleaseError("rollback gate refused")
        return True

    def wait_healthy(self, target_image_id: str):
        self.calls.append(("health", target_image_id))
        if target_image_id in self.health_fail:
            return False, "health=unhealthy"
        return True, "healthy"


def manager(tmp_path, docker):
    return rr.ReleaseManager(docker, IMAGE, tmp_path, "2026-12-17c", rr.StateStore(tmp_path))


def test_canonical_tag_and_valid_release():
    assert rr.canonical_tag("2026-12-23h")
    assert rr.canonical_tag("2026-12-23aa")
    assert not rr.canonical_tag("2026-12-23AA")
    assert rr.tag_order("2026-12-23aa") > rr.tag_order("2026-12-23z")
    assert rr.tag_order("2026-12-23aa") > rr.tag_order("2026-12-23a")
    assert not rr.canonical_tag("latest")
    assert not rr.canonical_tag("2026-13-01a")
    assert not rr.valid_release({"tag": "2026-12-23h", "digest": A, "image_id": image_id("a")}, "2026-12-24a")
    assert rr.valid_release({"tag": "2026-12-23h", "digest": A, "image_id": image_id("a")}, "2026-12-17c")


def test_legacy_current_is_derived_from_running_tag_and_untrusted_previous_is_dropped(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.set_running(image_id("a"))
    (tmp_path / ".suk-image").write_text("2026-12-23g\n")
    (tmp_path / ".suk-previous").write_text("2026-12-23g\n")
    state = manager(tmp_path, docker).load_state()
    assert state["current"] == {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")}
    assert state["previous"] is None


def test_upgrade_requires_expected_digest_and_published_tag(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.set_running(image_id("a"))
    m = manager(tmp_path, docker)
    with pytest.raises(rr.ReleaseError, match="expected registry digest"):
        m.upgrade("2026-12-24a")
    with pytest.raises(rr.ReleaseError, match="no verifiable registry digest"):
        m.resolve_target("2026-12-24a", B)


def test_upgrade_promotes_previous_only_for_different_digest_and_restart_keeps_it(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("a"))
    (tmp_path / ".suk-image").write_text("2026-12-23g\n")
    m = manager(tmp_path, docker)
    first = m.upgrade("2026-12-24a", B)
    assert first["action"] == "upgrade"
    assert first["current"] == {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")}
    assert first["previous"] == {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")}
    second = m.upgrade("2026-12-24a", B)
    assert second["action"] == "restart"
    assert second["previous"] == {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")}
    state = json.loads((tmp_path / ".suk-release.json").read_text())
    assert state["current"]["tag"] == "2026-12-24a"
    assert state["previous"]["tag"] == "2026-12-23g"
    assert (tmp_path / ".suk-image").read_text().strip() == "2026-12-24a"
    assert (tmp_path / ".suk-image-digest").read_text().strip() == B
    assert (tmp_path / ".suk-previous").read_text().strip() == "2026-12-23g"


def test_same_tag_different_digest_is_refused_before_stop(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.set_running(image_id("a"))
    (tmp_path / ".suk-image").write_text("2026-12-23g\n")
    m = manager(tmp_path, docker)
    # simulate the registry tag having been moved to a different digest while
    # the local tag still points at the running release
    docker.remote[f"{IMAGE}:2026-12-23g"] = C
    docker.images[f"{IMAGE}@{C}"] = {"Id": image_id("c"), "RepoDigests": [f"{IMAGE}@{C}"]}
    docker.healthy.add(image_id("c"))
    before = len(docker.calls)
    with pytest.raises(rr.ReleaseError, match="refusing to move a published tag"):
        m.upgrade("2026-12-23g", C)
    assert not any(c[0] in ("stop", "up", "pull") for c in docker.calls[before:])


def test_expected_digest_mismatch_refuses_before_pull(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("a"))
    m = manager(tmp_path, docker)
    before = len(docker.calls)
    with pytest.raises(rr.ReleaseError, match="expected"):
        m.resolve_target("2026-12-24a", A)
    assert not any(c[0] == "pull" for c in docker.calls[before:])


def test_health_failure_rolls_back_to_previous_different_release(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.add("2026-12-24b", C, image_id("c"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    state = {"schema": 1, "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
             "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")}}
    m.store.write(state)
    docker.health_fail.add(image_id("c"))
    with pytest.raises(rr.ReleaseError, match="upgrade health check failed"):
        m.upgrade("2026-12-24b", C)
    # rollback target is the old current (b), not the failed c
    assert ("up", f"{IMAGE}@{B}") in docker.calls
    assert m.store.load()["current"]["digest"] == B
    assert m.store.load()["previous"]["digest"] == A


def test_compose_up_failure_rolls_back_to_different_previous(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("a"))
    (tmp_path / ".suk-image").write_text("2026-12-23g\n")
    m = manager(tmp_path, docker)
    docker.compose_up_fail.add(f"{IMAGE}@{B}")
    with pytest.raises(rr.ReleaseError, match="upgrade failed; rolled back"):
        m.upgrade("2026-12-24a", B)
    assert ("up", f"{IMAGE}@{A}") in docker.calls
    state = m.store.load()
    assert state["current"]["digest"] == A
    assert state["previous"] is None


def test_pull_failure_leaves_running_service_and_state_untouched(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("a"))
    m = manager(tmp_path, docker)
    docker.pull_error.add(f"{IMAGE}:2026-12-24a")
    before = len(docker.calls)
    with pytest.raises(rr.ReleaseError, match="pull failed"):
        m.upgrade("2026-12-24a", B)
    assert not any(c[0] in ("stop", "up") for c in docker.calls[before:])
    assert docker.container["Image"] == image_id("a")


def test_rollback_gate_refusal_stops_service_and_keeps_state(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({"schema": 1, "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
                   "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")}})
    docker.gate_ok = False
    before = m.store.load()
    with pytest.raises(rr.ReleaseError, match="rollback gate refused"):
        m.rollback()
    assert ("stop",) in docker.calls
    assert m.store.load()["current"] == before["current"]
    assert m.store.load()["previous"] == before["previous"]


def test_rollback_success_requires_different_digest_and_clears_previous(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({"schema": 1, "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
                   "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")}})
    result = m.rollback()
    assert result["current"]["tag"] == "2026-12-23g"
    assert result["previous"] is None
    assert m.store.load()["current"]["digest"] == A
    assert ("gate", f"{IMAGE}@{A}", "2026-12-23g") in docker.calls


def test_state_write_failure_stops_service(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("a"))
    m = manager(tmp_path, docker)

    def fail_write(_state):
        raise OSError("disk full")

    m.store.write = fail_write  # type: ignore[method-assign]
    with pytest.raises(rr.ReleaseError, match="state write failed"):
        m.upgrade("2026-12-24a", B)
    assert ("stop",) in docker.calls


def test_state_mismatch_with_running_container_is_refused(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({"schema": 1, "current": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
                   "previous": None})
    with pytest.raises(rr.ReleaseError, match="does not match the running container"):
        m.load_state()


def test_digest_parser_accepts_raw_json_and_table_output():
    digest = "sha256:" + "1" * 64
    assert rr._digest_from_inspect(digest) == digest
    assert rr._digest_from_inspect('"' + digest + '"') == digest
    table = f"Name: x\nMediaType: application/vnd.oci.image.index.v1+json\nDigest:    {digest}\n"
    assert rr._digest_from_inspect(table) == digest
    assert rr._digest_from_inspect("not a digest") is None


def test_invalid_release_state_file_is_refused(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.set_running(image_id("a"))
    (tmp_path / ".suk-image").write_text("2026-12-23g\n")
    (tmp_path / ".suk-release.json").write_text("{not json")
    m = manager(tmp_path, docker)
    with pytest.raises(rr.ReleaseError, match="state file is invalid"):
        m.load_state()


def test_wrappers_use_release_manager_and_require_immutable_digest():
    upgrade = (ROOT / "scripts" / "upgrade.sh").read_text()
    rollback = (ROOT / "scripts" / "rollback.sh").read_text()
    release = (ROOT / "scripts" / "release.sh").read_text()
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "release_remote.py" in upgrade and "--action upgrade" in upgrade
    assert "EXPECTED_DIGEST" in upgrade and "sha256:" in upgrade
    assert "release_remote.py" in rollback and "--action rollback" in rollback
    assert "GATE_B64" in upgrade and "GATE_B64" in rollback
    assert "docker push \"$IMAGE:latest\"" not in release
    assert "已发布 tag 不可覆盖" in release
    assert "candidate-" in release
    assert "docker push \"$IMAGE:$TAG\"" not in release
    assert "refusing to move a published tag" in workflow
    assert "imagetools inspect" in workflow
    assert "target_commitish" in workflow
    assert "nick404/suk:latest" in workflow  # CI may still maintain latest; production uses digest


def test_compose_up_and_stop_argv_are_service_scoped(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), (kwargs.get("env") or {}).get("SUK_IMAGE")))
        return rr.subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    docker = rr.Docker(IMAGE, tmp_path, "")
    docker.compose_up(f"{IMAGE}@{A}")
    assert calls == [(
        ["docker", "compose", "up", "-d", "--no-deps", "--force-recreate", "--no-build", "suk"],
        f"{IMAGE}@{A}",
    )]
    calls.clear()

    def fail_compose_stop(args, **kwargs):
        calls.append((list(args), (kwargs.get("env") or {}).get("SUK_IMAGE")))
        if args[:2] == ["docker", "compose"]:
            return rr.subprocess.CompletedProcess(args, 1, "", "synthetic")
        if args[:2] == ["docker", "inspect"]:
            return rr.subprocess.CompletedProcess(
                args, 0, json.dumps({"Running": False, "Status": "exited"}), "",
            )
        return rr.subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(rr.subprocess, "run", fail_compose_stop)
    docker.compose_stop()
    assert calls == [
        (["docker", "compose", "stop", "suk"], None),
        (["docker", "stop", "suk"], None),
        (["docker", "inspect", "suk", "--format", "{{json .State}}"], None),
    ]


FAKE_DOCKER = r'''#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
state_path = root / "fake-docker-state.json"
calls_path = root / "fake-docker-calls.jsonl"
args = sys.argv[1:]
with calls_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({
        "argv": ["docker"] + args,
        "suk_image": os.environ.get("SUK_IMAGE"),
    }) + "\n")
state = json.loads(state_path.read_text(encoding="utf-8"))


def save():
    state_path.write_text(json.dumps(state), encoding="utf-8")


if args[:3] == ["buildx", "imagetools", "inspect"]:
    digest = state["remote"].get(args[3])
    if not digest:
        sys.exit(1)
    print(digest)
    sys.exit(0)
if args[:1] == ["pull"]:
    sys.exit(0)
if args[:2] == ["image", "inspect"]:
    data = state["images"].get(args[2])
    if not data:
        sys.exit(1)
    print(json.dumps(data))
    sys.exit(0)
if args[:1] == ["inspect"]:
    container = state.get("container")
    if args[1] != "suk" or not container:
        print("Error: No such object: suk", file=sys.stderr)
        sys.exit(1)
    if "--format" in args and args[args.index("--format") + 1] == "{{json .State}}":
        print(json.dumps(container.get("State") or {}))
    else:
        print(json.dumps(container))
    sys.exit(0)
if args[:2] == ["compose", "stop"]:
    if args[2:3] == ["suk"]:
        state["container"] = None
        save()
    sys.exit(0)
if args[:2] == ["compose", "up"]:
    ref = os.environ.get("SUK_IMAGE", "")
    digest = ref.split("@", 1)[1] if "@" in ref else ""
    if state.get("fail_up_digest") == digest:
        print("synthetic compose up failure", file=sys.stderr)
        sys.exit(1)
    data = state["images"].get(ref) or state["images"].get(f"{state['image']}@{digest}")
    if not data:
        sys.exit(1)
    state["container"] = {
        "Image": data["Id"],
        "State": {"Status": "running", "Running": True, "Health": {"Status": "healthy"}},
    }
    save()
    sys.exit(0)
if args[:1] == ["logs"]:
    print("synthetic log tail")
    sys.exit(0)
if args[:1] == ["run"]:
    sys.stdin.read()
    sys.exit(0)
if args[:1] == ["stop"]:
    if args[1:2] == ["suk"]:
        state["container"] = None
        save()
    sys.exit(0)
print("unexpected docker argv: " + repr(args), file=sys.stderr)
sys.exit(99)
'''


def _fake_docker_state(tags, container, **extra):
    images = {}
    remote = {}
    for tag, (digest, iid) in tags.items():
        data = {"Id": iid, "RepoDigests": [f"{IMAGE}@{digest}"]}
        images[f"{IMAGE}:{tag}"] = data
        images[f"{IMAGE}@{digest}"] = data
        remote[f"{IMAGE}:{tag}"] = digest
    state = {
        "image": IMAGE,
        "remote": remote,
        "images": images,
        "container": (
            {"Image": container, "State": {"Status": "running", "Running": True, "Health": {"Status": "healthy"}}}
            if container else None
        ),
    }
    state.update(extra)
    return state


def _fake_docker_setup(tmp_path, monkeypatch, state):
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    script = bindir / "docker"
    script.write_text(FAKE_DOCKER, encoding="utf-8")
    script.chmod(0o755)
    (bindir / "fake-docker-state.json").write_text(json.dumps(state), encoding="utf-8")
    calls_path = bindir / "fake-docker-calls.jsonl"
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return calls_path


def _fake_manager(tmp_path):
    suk_dir = tmp_path / "suk"
    suk_dir.mkdir()
    docker = rr.Docker(
        IMAGE, suk_dir, base64.b64encode(b"# gate\n").decode(), health_timeout=1,
    )
    return rr.ReleaseManager(docker, IMAGE, suk_dir, "2026-12-17c", rr.StateStore(suk_dir))


def _read_fake_calls(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _compose_up_calls(calls):
    return [
        c for c in calls
        if c["argv"][:3] == ["docker", "compose", "up"]
    ]


def test_upgrade_real_compose_argv_recreates_only_suk_without_deps(tmp_path, monkeypatch):
    state = _fake_docker_state(
        {"2026-12-23g": (A, image_id("a")), "2026-12-24a": (B, image_id("b"))},
        image_id("a"),
    )
    calls_path = _fake_docker_setup(tmp_path, monkeypatch, state)
    m = _fake_manager(tmp_path)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
        "previous": None,
    })
    result = m.upgrade("2026-12-24a", B)
    assert result["current"]["tag"] == "2026-12-24a"
    calls = _read_fake_calls(calls_path)
    ups = _compose_up_calls(calls)
    assert ups == [{
        "argv": [
            "docker", "compose", "up", "-d", "--no-deps", "--force-recreate",
            "--no-build", "suk",
        ],
        "suk_image": f"{IMAGE}@{B}",
    }]
    assert not any("oneshot" in " ".join(c["argv"]) for c in calls)


def test_rollback_real_compose_argv_recreates_only_suk_without_deps(tmp_path, monkeypatch):
    state = _fake_docker_state(
        {"2026-12-23g": (A, image_id("a")), "2026-12-24a": (B, image_id("b"))},
        image_id("b"),
    )
    calls_path = _fake_docker_setup(tmp_path, monkeypatch, state)
    m = _fake_manager(tmp_path)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
        "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
    })
    result = m.rollback()
    assert result["current"]["tag"] == "2026-12-23g"
    calls = _read_fake_calls(calls_path)
    assert ["docker", "compose", "stop", "suk"] in [c["argv"] for c in calls]
    ups = _compose_up_calls(calls)
    assert ups == [{
        "argv": [
            "docker", "compose", "up", "-d", "--no-deps", "--force-recreate",
            "--no-build", "suk",
        ],
        "suk_image": f"{IMAGE}@{A}",
    }]
    assert not any("oneshot" in " ".join(c["argv"]) for c in calls)


def test_upgrade_failure_auto_rollback_compose_argv_recreates_only_suk(tmp_path, monkeypatch):
    state = _fake_docker_state(
        {"2026-12-23g": (A, image_id("a")), "2026-12-24a": (B, image_id("b"))},
        image_id("a"),
        fail_up_digest=B,
    )
    calls_path = _fake_docker_setup(tmp_path, monkeypatch, state)
    m = _fake_manager(tmp_path)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
        "previous": None,
    })
    with pytest.raises(rr.ReleaseError, match="upgrade failed; rolled back"):
        m.upgrade("2026-12-24a", B)
    calls = _read_fake_calls(calls_path)
    ups = _compose_up_calls(calls)
    assert [u["suk_image"] for u in ups] == [f"{IMAGE}@{B}", f"{IMAGE}@{A}"]
    for up in ups:
        assert up["argv"] == [
            "docker", "compose", "up", "-d", "--no-deps", "--force-recreate",
            "--no-build", "suk",
        ]
    assert ["docker", "compose", "stop", "suk"] in [c["argv"] for c in calls]
    assert not any("oneshot" in " ".join(c["argv"]) for c in calls)


FAKE_SSH = r'''#!/usr/bin/env bash
set -euo pipefail
cmd="${@: -1}"
printf '%s\n' "$cmd" >> "$FAKE_SSH_LOG"
case "$cmd" in
  "mkdir -p "*)
    p="$(printf '%s' "${cmd#mkdir -p }" | tr -d "'")"
    mkdir -p "$p"
    ;;
  "cat > "*)
    p="$(printf '%s' "${cmd#cat > }" | tr -d "'")"
    cat > "$p"
    ;;
  "mv "*)
    bash -c "$cmd"
    ;;
esac
exit 0
'''


@pytest.mark.parametrize(("script_name", "args", "action"), [
    ("upgrade.sh", ["2026-12-27a", "sha256:" + "a" * 64], "--action upgrade"),
    ("rollback.sh", [], "--action rollback"),
])
def test_release_wrappers_send_current_remote_code(tmp_path, script_name, args, action):
    bindir = tmp_path / "fake-ssh-bin"
    bindir.mkdir()
    ssh = bindir / "ssh"
    ssh.write_text(FAKE_SSH, encoding="utf-8")
    ssh.chmod(0o755)
    log = tmp_path / "ssh.log"
    remote_dir = tempfile.mkdtemp(prefix="suk-upgrade-")
    try:
        # Simulate the existing production host still running an older copy of
        # the remote release manager; the wrapper must overwrite it before use.
        (pathlib.Path(remote_dir) / ".suk-release_remote.py").write_text(
            "# old remote release manager\n", encoding="utf-8",
        )
        env = os.environ.copy()
        env.update({
            "PATH": f"{bindir}{os.pathsep}{env.get('PATH', '')}",
            "HOST": "test@example.invalid",
            "SSH_PORT": "22",
            "SUK_DIR": remote_dir,
            "FAKE_SSH_LOG": str(log),
        })
        proc = subprocess.run(
            ["bash", str(ROOT / "scripts" / script_name), *args],
            cwd=ROOT, env=env, capture_output=True, text=True,
        )
        assert proc.returncode == 0, proc.stderr
        sent = pathlib.Path(remote_dir) / ".suk-release_remote.py"
        assert sent.read_bytes() == (ROOT / "scripts" / "release_remote.py").read_bytes()
        lines = log.read_text(encoding="utf-8").splitlines()
        assert any(action in line and str(sent) in line for line in lines)
    finally:
        shutil.rmtree(remote_dir, ignore_errors=True)


@pytest.mark.parametrize("args", [
    ["2026-12-23g"],
    ["2026-12-23g", "sha256:bad"],
])
def test_rollback_wrapper_explicit_tag_requires_fixed_digest(tmp_path, args):
    bindir = tmp_path / "fake-ssh-bin"
    bindir.mkdir()
    ssh = bindir / "ssh"
    ssh.write_text("#!/usr/bin/env bash\nexit 99\n", encoding="utf-8")
    ssh.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "PATH": f"{bindir}{os.pathsep}{env.get('PATH', '')}",
        "HOST": "test@example.invalid",
        "SSH_PORT": "22",
    })
    proc = subprocess.run(
        ["bash", str(ROOT / "scripts" / "rollback.sh"), *args],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert proc.returncode == 2
    assert "EXPECTED_DIGEST" in proc.stderr


def test_compose_stop_both_stop_commands_fail_and_running_is_refused(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[:2] == ["docker", "compose"]:
            return rr.subprocess.CompletedProcess(args, 1, "", "compose stop failed")
        if args[:2] == ["docker", "stop"]:
            return rr.subprocess.CompletedProcess(args, 1, "", "docker stop failed")
        if args[:2] == ["docker", "inspect"]:
            return rr.subprocess.CompletedProcess(
                args, 0, json.dumps({"Running": True, "Status": "running"}), "",
            )
        raise AssertionError(args)

    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    docker = rr.Docker(IMAGE, tmp_path, "")
    with pytest.raises(rr.ReleaseError, match="not confirmed stopped"):
        docker.compose_stop()
    assert calls == [
        ["docker", "compose", "stop", "suk"],
        ["docker", "stop", "suk"],
        ["docker", "inspect", "suk", "--format", "{{json .State}}"],
    ]


def test_compose_stop_daemon_inspect_failure_is_unknown_not_absent(tmp_path, monkeypatch):
    def fake_run(args, **kwargs):
        if args[:2] == ["docker", "compose"]:
            return rr.subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["docker", "inspect"]:
            return rr.subprocess.CompletedProcess(
                args, 1, "", "Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
            )
        raise AssertionError(args)

    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    docker = rr.Docker(IMAGE, tmp_path, "")
    with pytest.raises(rr.ReleaseError, match="cannot verify container suk stopped"):
        docker.compose_stop()


def test_compose_stop_absent_container_is_confirmed_stopped(tmp_path, monkeypatch):
    def fake_run(args, **kwargs):
        if args[:2] == ["docker", "compose"]:
            return rr.subprocess.CompletedProcess(args, 1, "", "compose stop failed")
        if args[:2] == ["docker", "stop"]:
            return rr.subprocess.CompletedProcess(args, 1, "", "docker stop failed")
        if args[:2] == ["docker", "inspect"]:
            return rr.subprocess.CompletedProcess(args, 1, "", "Error: No such object: suk")
        raise AssertionError(args)

    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    docker = rr.Docker(IMAGE, tmp_path, "")
    docker.compose_stop()  # absent container proves there is no running service


def test_compose_stop_malformed_inspect_is_unknown(tmp_path, monkeypatch):
    def fake_run(args, **kwargs):
        if args[:2] == ["docker", "compose"]:
            return rr.subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["docker", "inspect"]:
            return rr.subprocess.CompletedProcess(args, 0, "not-json", "")
        raise AssertionError(args)

    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    docker = rr.Docker(IMAGE, tmp_path, "")
    with pytest.raises(rr.ReleaseError, match="invalid inspect output"):
        docker.compose_stop()


def test_upgrade_failure_aborts_before_gate_when_stop_unconfirmed(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("a"))
    m = manager(tmp_path, docker)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
        "previous": None,
    })
    before = m.store.load()
    docker.compose_up_fail.add(f"{IMAGE}@{B}")
    docker.stop_error = rr.ReleaseError("cannot verify container suk stopped: daemon down")
    with pytest.raises(rr.ReleaseError, match="cannot verify container suk stopped"):
        m.upgrade("2026-12-24a", B)
    assert ("stop",) in docker.calls
    assert not any(c[0] == "gate" for c in docker.calls)
    assert not any(c[0] == "up" and c[1] == f"{IMAGE}@{A}" for c in docker.calls)
    assert m.store.load()["current"] == before["current"]
    assert m.store.load()["previous"] == before["previous"]


def test_default_rollback_aborts_before_gate_when_stop_unconfirmed(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
        "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
    })
    before = m.store.load()
    docker.stop_error = rr.ReleaseError("cannot verify container suk stopped: daemon down")
    with pytest.raises(rr.ReleaseError, match="cannot verify container suk stopped"):
        m.rollback()
    assert ("stop",) in docker.calls
    assert not any(c[0] in ("pull", "gate", "up") for c in docker.calls)
    assert m.store.load()["current"] == before["current"]
    assert m.store.load()["previous"] == before["previous"]


def test_explicit_rollback_aborts_before_gate_when_stop_unconfirmed(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
        "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
    })
    before = m.store.load()
    docker.stop_error = rr.ReleaseError("cannot verify container suk stopped: daemon down")
    with pytest.raises(rr.ReleaseError, match="cannot verify container suk stopped"):
        m.rollback("2026-12-23g", A)
    assert ("stop",) in docker.calls
    assert not any(c[0] in ("gate", "up") for c in docker.calls)
    assert m.store.load()["current"] == before["current"]
    assert m.store.load()["previous"] == before["previous"]


def test_explicit_rollback_requires_well_formed_fixed_digest(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
        "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
    })
    before = m.store.load()
    for digest in (None, "", "latest", "sha256:" + "a" * 63, "sha256:" + "A" * 64, A + " "):
        with pytest.raises(rr.ReleaseError, match="fixed EXPECTED_DIGEST"):
            m.rollback("2026-12-23g", digest)
    assert docker.calls == []
    assert m.store.load()["current"] == before["current"]
    assert m.store.load()["previous"] == before["previous"]


def test_explicit_rollback_with_fixed_digest_uses_exact_digest(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
        "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
    })
    result = m.rollback("2026-12-23g", A)
    assert result["current"]["digest"] == A
    assert result["previous"] is None
    assert ("pull", f"{IMAGE}@{A}") in docker.calls
    assert ("gate", f"{IMAGE}@{A}", "2026-12-23g") in docker.calls
    assert ("up", f"{IMAGE}@{A}") in docker.calls
    assert ("stop",) in docker.calls


def test_default_rollback_uses_saved_previous_digest_not_moved_tag(tmp_path):
    docker = FakeDocker()
    docker.add("2026-12-23g", A, image_id("a"))
    docker.add("2026-12-24a", B, image_id("b"))
    docker.set_running(image_id("b"))
    m = manager(tmp_path, docker)
    m.store.write({
        "schema": 1,
        "current": {"tag": "2026-12-24a", "digest": B, "image_id": image_id("b")},
        "previous": {"tag": "2026-12-23g", "digest": A, "image_id": image_id("a")},
    })
    docker.remote[f"{IMAGE}:2026-12-23g"] = C
    result = m.rollback()
    assert result["current"]["digest"] == A
    assert ("pull", f"{IMAGE}@{A}") in docker.calls
    assert ("pull", f"{IMAGE}:2026-12-23g") not in docker.calls
    assert ("gate", f"{IMAGE}@{A}", "2026-12-23g") in docker.calls
    assert ("up", f"{IMAGE}@{A}") in docker.calls
    assert m.store.load()["previous"] is None
