"""Unit tests for the remote release manager (no Docker/SSH/production)."""
from __future__ import annotations

import importlib.util
import json
import pathlib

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
