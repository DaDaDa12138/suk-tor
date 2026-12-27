#!/usr/bin/env python3
"""Remote release manager for Suk-Tor.

The production host only receives a small Python program.  Every image is
addressed by its immutable registry digest after the tag has been verified;
`latest` is never used as the production reference.  Release state is kept in
`.suk-release.json` and the legacy `.suk-image` / `.suk-previous` files stay in
sync for compatibility.

Design rules:
  * a published tag is never moved: a different digest for the same tag is
    refused before the running service is stopped;
  * a same-tag/same-digest call is a restart and does not change `previous`;
  * `previous` only advances to a *different*, verified healthy release;
  * rollback targets must be different from the failed release and pass the
    existing fail-closed schema/authorization gate;
  * state is written atomically only after the new container is healthy.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

TAG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[a-z]+$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
STATE_SCHEMA = 1


def _digest_from_inspect(text: str) -> str | None:
    """Accept raw, JSON-quoted, or plain-table buildx output.

    Older buildx releases ignore ``--format`` and print the human table;
    newer ones return a JSON string for ``{{json .Manifest.Digest}}``.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    if DIGEST_RE.match(raw):
        return raw
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = None
    if isinstance(value, str) and DIGEST_RE.match(value):
        return value
    match = re.search(r"(?m)^Digest:\s+(sha256:[0-9a-f]{64})\s*$", raw)
    return match.group(1) if match else None


class ReleaseError(RuntimeError):
    pass


def tag_order(value: str) -> tuple[str, int, str]:
    """Order canonical tags: date first, then suffix length, then suffix.

    Multi-letter suffixes continue after a single letter (z < aa), so plain
    string comparison would put 2026-12-23aa before 2026-12-23z.
    """
    return (value[:10], len(value) - 10, value[10:])


def canonical_tag(value: str) -> bool:
    if not TAG_RE.match(value or ""):
        return False
    try:
        time.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return False
    return True


def valid_release(rel: dict[str, Any] | None, min_safe: str) -> bool:
    if not isinstance(rel, dict):
        return False
    tag = str(rel.get("tag") or "")
    digest = str(rel.get("digest") or "")
    image_id = str(rel.get("image_id") or "")
    return (
        canonical_tag(tag)
        and canonical_tag(min_safe)
        and tag_order(tag) >= tag_order(min_safe)
        and bool(DIGEST_RE.match(digest))
        and bool(IMAGE_ID_RE.match(image_id))
    )


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        try:
            dfd = os.open(str(path.parent), os.O_DIRECTORY)
        except OSError:
            dfd = None
        if dfd is not None:
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


class StateStore:
    def __init__(self, suk_dir: Path):
        self.suk_dir = Path(suk_dir)
        self.state_path = self.suk_dir / ".suk-release.json"
        self.image_path = self.suk_dir / ".suk-image"
        self.digest_path = self.suk_dir / ".suk-image-digest"
        self.prev_path = self.suk_dir / ".suk-previous"
        self.prev_digest_path = self.suk_dir / ".suk-previous-digest"

    def load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {"schema": STATE_SCHEMA, "current": None, "previous": None}
        if not isinstance(raw, dict) or raw.get("schema") != STATE_SCHEMA:
            return {"schema": STATE_SCHEMA, "current": None, "previous": None}
        return {
            "schema": STATE_SCHEMA,
            "current": raw.get("current") if isinstance(raw.get("current"), dict) else None,
            "previous": raw.get("previous") if isinstance(raw.get("previous"), dict) else None,
        }

    def legacy_tag(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def write(self, state: dict[str, Any]) -> None:
        current = state.get("current") or {}
        previous = state.get("previous") or {}
        payload = {
            "schema": STATE_SCHEMA,
            "current": current,
            "previous": previous or None,
            "updated_at": int(time.time()),
        }
        _atomic_write(self.state_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        _atomic_write(self.image_path, str(current.get("tag") or "") + "\n")
        _atomic_write(self.digest_path, str(current.get("digest") or "") + "\n")
        _atomic_write(self.prev_path, str(previous.get("tag") or "") + "\n")
        _atomic_write(self.prev_digest_path, str(previous.get("digest") or "") + "\n")


class Docker:
    def __init__(self, image: str, suk_dir: Path, gate_b64: str,
                 health_timeout: int = 90, sleep=time.sleep):
        self.image = image
        self.suk_dir = Path(suk_dir)
        self.gate = base64.b64decode(gate_b64) if gate_b64 else b""
        self.health_timeout = int(health_timeout)
        self.sleep = sleep

    def _run(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.run(args, text=True, capture_output=True, **kwargs)

    def pull(self, ref: str) -> None:
        proc = self._run(["docker", "pull", ref])
        if proc.returncode != 0:
            raise ReleaseError(f"pull failed: {ref}: {proc.stderr.strip()[-400:]}")

    def remote_digest(self, ref: str) -> str | None:
        for fmt in ("{{json .Manifest.Digest}}", "{{.Manifest.Digest}}"):
            proc = self._run(
                ["docker", "buildx", "imagetools", "inspect", ref, "--format", fmt]
            )
            if proc.returncode == 0:
                digest = _digest_from_inspect(proc.stdout or "")
                if digest:
                    return digest
        proc = self._run(["docker", "buildx", "imagetools", "inspect", ref])
        if proc.returncode != 0:
            return None
        return _digest_from_inspect(proc.stdout or "")

    def inspect_image(self, ref: str) -> dict[str, Any]:
        proc = self._run(["docker", "image", "inspect", ref, "--format", "{{json .}}"])
        if proc.returncode != 0:
            raise ReleaseError(f"image not found: {ref}: {proc.stderr.strip()[-300:]}")
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ReleaseError(f"bad docker image inspect output for {ref}: {exc}") from exc
        if not isinstance(data, dict):
            raise ReleaseError(f"bad docker image inspect output for {ref}")
        return data

    def inspect_container(self, name: str = "suk") -> dict[str, Any] | None:
        proc = self._run(["docker", "inspect", name, "--format", "{{json .}}"])
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def inspect_state(self, name: str = "suk") -> dict[str, Any] | None:
        """Read only the container State; None means docker proved it absent.

        Daemon/CLI failures and malformed output raise ReleaseError so callers
        never mistake an unreadable container for a stopped one.
        """
        proc = self._run(["docker", "inspect", name, "--format", "{{json .State}}"])
        if proc.returncode == 0:
            try:
                state = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                raise ReleaseError(
                    f"cannot verify container {name} stopped: invalid inspect output: {exc}"
                ) from exc
            if not isinstance(state, dict):
                raise ReleaseError(f"cannot verify container {name} stopped: invalid inspect output")
            return state
        err = (proc.stderr or "").strip()
        if re.search(r"no such (?:object|container)", err, re.IGNORECASE):
            return None
        raise ReleaseError(
            f"cannot verify container {name} stopped: docker inspect failed: {err[-300:]}"
        )

    def ensure_stopped(self, name: str = "suk") -> None:
        state = self.inspect_state(name)
        if state is None:
            return
        running = state.get("Running")
        status = state.get("Status")
        if running is False and status in ("created", "exited", "dead"):
            return
        raise ReleaseError(
            f"container {name} is not confirmed stopped: status={status!r} running={running!r}"
        )

    def compose_stop(self) -> None:
        proc = self._run(["docker", "compose", "stop", "suk"], cwd=str(self.suk_dir))
        if proc.returncode != 0:
            self._run(["docker", "stop", "suk"])
        self.ensure_stopped("suk")

    def compose_up(self, image_ref: str) -> None:
        env = os.environ.copy()
        env["SUK_IMAGE"] = image_ref
        # The production compose project also contains an independent `oneshot`
        # service.  Target `suk` explicitly and do not start dependencies so a
        # release/rollback only recreates the Suk container.
        proc = self._run(
            ["docker", "compose", "up", "-d", "--no-deps", "--force-recreate",
             "--no-build", "suk"],
            cwd=str(self.suk_dir), env=env,
        )
        if proc.returncode != 0:
            raise ReleaseError(f"compose up failed: {proc.stderr.strip()[-500:]}")

    def logs_tail(self, lines: int = 80) -> str:
        proc = self._run(["docker", "logs", "--tail", str(lines), "suk"])
        return (proc.stdout or "") + (proc.stderr or "")

    def run_gate(self, image_ref: str, target: str, min_safe: str) -> bool:
        if not self.gate:
            raise ReleaseError("gate script missing")
        proc = subprocess.run(
            ["docker", "run", "--rm", "-i", "--network", "none", "--entrypoint", "python",
             "-v", f"{self.suk_dir}/data:/data", image_ref, "-",
             "--db", "/data/suk.db", "--target", target, "--min-safe", min_safe],
            input=self.gate, capture_output=True,
        )
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "replace")
            out = (proc.stdout or b"").decode("utf-8", "replace")
            raise ReleaseError(f"rollback gate refused {target}: {err[-300:]} {out[-500:]}")
        return True

    def wait_healthy(self, target_image_id: str) -> tuple[bool, str]:
        deadline = time.monotonic() + self.health_timeout
        status = "starting"
        while time.monotonic() < deadline:
            container = self.inspect_container()
            status = str((((container or {}).get("State") or {}).get("Health") or {}).get("Status") or "missing")
            if status == "healthy":
                break
            self.sleep(2)
        container = self.inspect_container() or {}
        running_id = str(container.get("Image") or "")
        if status != "healthy":
            return False, f"health={status}"
        if running_id != target_image_id:
            return False, f"stale-image running={running_id} expected={target_image_id}"
        return True, "healthy"


def _repo_digest(image: str, data: dict[str, Any]) -> str:
    digests = data.get("RepoDigests") or []
    for entry in digests:
        text = str(entry)
        if text.startswith(image + "@"):
            digest = text.split("@", 1)[1]
            if DIGEST_RE.match(digest):
                return digest
    return ""


def _release(image: str, tag: str, data: dict[str, Any], digest: str | None = None) -> dict[str, Any]:
    image_id = str(data.get("Id") or "")
    digest = digest or _repo_digest(image, data)
    if not canonical_tag(tag):
        raise ReleaseError(f"invalid release tag: {tag}")
    if not IMAGE_ID_RE.match(image_id):
        raise ReleaseError(f"invalid image id for {image}:{tag}")
    if not DIGEST_RE.match(digest):
        raise ReleaseError(f"image {image}:{tag} has no registry digest")
    return {"tag": tag, "digest": digest, "image_id": image_id}


class ReleaseManager:
    def __init__(self, docker: Docker, image: str, suk_dir: Path, min_safe: str,
                 store: StateStore | None = None):
        self.docker = docker
        self.image = image
        self.suk_dir = Path(suk_dir)
        self.min_safe = min_safe
        self.store = store or StateStore(self.suk_dir)

    def _current_from_legacy(self) -> dict[str, Any] | None:
        tag = self.store.legacy_tag(self.store.image_path)
        if not canonical_tag(tag):
            return None
        container = self.docker.inspect_container()
        if not container:
            return None
        image_id = str(container.get("Image") or "")
        # Inspect the tagged image, not the bare image id: RepoDigests (and thus
        # the immutable registry digest) are only attached to the tagged image.
        try:
            data = self.docker.inspect_image(f"{self.image}:{tag}")
        except ReleaseError:
            return None
        if str(data.get("Id") or "") != image_id:
            return None
        try:
            return _release(self.image, tag, data)
        except ReleaseError:
            return None

    def load_state(self) -> dict[str, Any]:
        state_file_present = self.store.state_path.exists()
        state = self.store.load()
        current = state.get("current")
        if not valid_release(current, self.min_safe):
            if state_file_present:
                raise ReleaseError(
                    "release state file is invalid; refusing to continue without manual verification"
                )
            current = self._current_from_legacy()
            state = {"schema": STATE_SCHEMA, "current": current, "previous": None}
        else:
            container = self.docker.inspect_container()
            if container:
                running_id = str(container.get("Image") or "")
                if running_id != current.get("image_id"):
                    raise ReleaseError(
                        "recorded release does not match the running container; "
                        "refusing to continue without manual verification"
                    )
        previous = state.get("previous")
        if not valid_release(previous, self.min_safe):
            previous = None
        if previous and current and previous.get("digest") == current.get("digest"):
            previous = None
        state["previous"] = previous
        return state

    def resolve_target(self, tag: str, expected_digest: str | None = None) -> dict[str, Any]:
        if not canonical_tag(tag):
            raise ReleaseError(f"invalid tag: {tag}")
        if expected_digest and not DIGEST_RE.match(expected_digest):
            raise ReleaseError(f"invalid EXPECTED_DIGEST: {expected_digest}")
        ref = f"{self.image}:{tag}"
        remote = self.docker.remote_digest(ref)
        if not remote:
            raise ReleaseError(
                f"published tag {tag} has no verifiable registry digest; refusing to deploy"
            )
        if expected_digest and remote != expected_digest:
            raise ReleaseError(
                f"published tag {tag} points to {remote}, expected {expected_digest}; refusing to move it"
            )
        expected_digest = expected_digest or remote
        self.docker.pull(ref)
        data = self.docker.inspect_image(ref)
        digest = _repo_digest(self.image, data)
        if not digest:
            raise ReleaseError(f"cannot resolve registry digest for {ref}")
        if expected_digest and digest != expected_digest:
            raise ReleaseError(
                f"pulled {ref} digest {digest} != expected {expected_digest}"
            )
        return _release(self.image, tag, data, digest)

    def _image_ref(self, rel: dict[str, Any]) -> str:
        return f"{self.image}@{rel['digest']}"

    def _check_target_identity(self, rel: dict[str, Any]) -> None:
        data = self.docker.inspect_image(self._image_ref(rel))
        if str(data.get("Id") or "") != rel["image_id"]:
            raise ReleaseError(
                f"image id mismatch for {rel['tag']}: {data.get('Id')} != {rel['image_id']}"
            )

    def _decide(self, current: dict[str, Any] | None, target: dict[str, Any]) -> str:
        if not current:
            return "upgrade"
        if current.get("tag") == target.get("tag"):
            if current.get("digest") == target.get("digest"):
                return "restart"
            raise ReleaseError(
                f"same tag {target['tag']} resolves to a different digest "
                f"({current.get('digest')} -> {target['digest']}); refusing to move a published tag"
            )
        if current.get("digest") == target.get("digest"):
            return "same-digest-new-tag"
        return "upgrade"

    def _commit(self, state: dict[str, Any], current: dict[str, Any], previous: dict[str, Any] | None) -> None:
        new_state = {
            "schema": STATE_SCHEMA,
            "current": current,
            "previous": previous if previous and previous.get("digest") != current.get("digest") else None,
        }
        try:
            self.store.write(new_state)
        except Exception as exc:  # noqa: BLE001 - fail closed
            self.docker.compose_stop()
            raise ReleaseError(f"state write failed; service stopped: {exc}") from exc

    def _rollback(self, state: dict[str, Any], failed: dict[str, Any],
                  candidates: list[dict[str, Any] | None]) -> dict[str, Any]:
        target = None
        for candidate in candidates:
            if not valid_release(candidate, self.min_safe):
                continue
            if candidate.get("digest") == failed.get("digest"):
                continue
            target = candidate
            break
        if target is None:
            self.docker.compose_stop()
            raise ReleaseError("no verified different rollback target; service stopped")
        self.docker.compose_stop()
        try:
            self.docker.pull(self._image_ref(target))
            self._check_target_identity(target)
            self.docker.run_gate(self._image_ref(target), target["tag"], self.min_safe)
            self.docker.compose_up(self._image_ref(target))
            ok, why = self.docker.wait_healthy(target["image_id"])
            if not ok:
                raise ReleaseError(f"rollback health check failed: {why}")
        except Exception as exc:  # noqa: BLE001 - fail closed
            self.docker.compose_stop()
            raise ReleaseError(f"rollback failed; service stopped: {exc}") from exc
        previous = state.get("previous")
        if previous and previous.get("digest") == target.get("digest"):
            previous = None
        self._commit(state, target, previous)
        return target

    def upgrade(self, tag: str, expected_digest: str | None = None) -> dict[str, Any]:
        if not expected_digest:
            raise ReleaseError("expected registry digest is required for upgrade")
        state = self.load_state()
        current = state.get("current")
        # Refuse a moved tag before pulling it: pulling would rewrite the local
        # tag even though the running container is unchanged, and a later
        # legacy fallback could then point at the moved image.
        if current and current.get("tag") == tag:
            remote = self.docker.remote_digest(f"{self.image}:{tag}")
            if remote and remote != current.get("digest"):
                raise ReleaseError(
                    f"same tag {tag} resolves to a different digest "
                    f"({current.get('digest')} -> {remote}); refusing to move a published tag"
                )
        target = self.resolve_target(tag, expected_digest)
        action = self._decide(current, target)
        try:
            self._check_target_identity(target)
            self.docker.compose_up(self._image_ref(target))
            ok, why = self.docker.wait_healthy(target["image_id"])
        except Exception as exc:  # noqa: BLE001 - fail closed
            logs = self.docker.logs_tail()
            if logs:
                print(logs[-4000:], file=sys.stderr)
            if action == "restart":
                self.docker.compose_stop()
                raise ReleaseError(f"restart failed; service stopped: {exc}") from exc
            self._rollback(state, target, [current, state.get("previous")])
            raise ReleaseError(f"upgrade failed; rolled back: {exc}") from exc
        if not ok:
            logs = self.docker.logs_tail()
            if logs:
                print(logs[-4000:], file=sys.stderr)
            if action == "restart":
                # Same image failed to restart: keep the recorded state; do not
                # pretend a rollback to the same digest happened.
                self.docker.compose_stop()
                raise ReleaseError(f"restart health check failed: {why}")
            self._rollback(state, target, [current, state.get("previous")])
            raise ReleaseError(f"upgrade health check failed: {why}")
        if action == "restart":
            self._commit(state, target, state.get("previous"))
        elif action == "same-digest-new-tag":
            self._commit(state, target, state.get("previous"))
        else:
            previous = current if current and current.get("digest") != target.get("digest") else None
            if previous is None:
                previous = state.get("previous")
            self._commit(state, target, previous)
        return {"ok": True, "action": action, "current": target, "previous": self.store.load().get("previous")}

    def rollback(self, tag: str | None = None, expected_digest: str | None = None) -> dict[str, Any]:
        state = self.load_state()
        current = state.get("current")
        previous = state.get("previous")
        if tag:
            if not canonical_tag(tag):
                raise ReleaseError(f"invalid rollback tag: {tag}")
            if not expected_digest or not DIGEST_RE.match(expected_digest):
                raise ReleaseError(
                    "explicit rollback tag requires a fixed EXPECTED_DIGEST (sha256:...)"
                )
            if current and tag == current.get("tag"):
                raise ReleaseError("rollback target is the current release")
            target = self.resolve_target(tag, expected_digest)
        else:
            if expected_digest:
                raise ReleaseError("EXPECTED_DIGEST requires an explicit rollback tag")
            target = previous
        if not valid_release(target, self.min_safe):
            self.docker.compose_stop()
            raise ReleaseError("no verified previous release to roll back to; service stopped")
        if current and target.get("digest") == current.get("digest"):
            raise ReleaseError("rollback target has the same digest as current")
        self.docker.compose_stop()
        try:
            self.docker.pull(self._image_ref(target))
            self._check_target_identity(target)
            self.docker.run_gate(self._image_ref(target), target["tag"], self.min_safe)
            self.docker.compose_up(self._image_ref(target))
            ok, why = self.docker.wait_healthy(target["image_id"])
            if not ok:
                raise ReleaseError(f"rollback health check failed: {why}")
        except Exception as exc:  # noqa: BLE001 - fail closed
            self.docker.compose_stop()
            raise ReleaseError(f"rollback failed; service stopped: {exc}") from exc
        self._commit(state, target, None)
        return {"ok": True, "current": target, "previous": None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Suk-Tor remote release manager")
    parser.add_argument("--action", choices=("upgrade", "rollback"), required=True)
    parser.add_argument("--image", default=os.environ.get("IMAGE", "nick404/suk"))
    parser.add_argument("--tag", default=os.environ.get("TAG", ""))
    parser.add_argument("--expected-digest", default=os.environ.get("EXPECTED_DIGEST", ""))
    parser.add_argument("--min-safe", default=os.environ.get("MIN_SAFE_TAG", "2026-12-17c"))
    parser.add_argument("--suk-dir", default=os.environ.get("SUK_DIR", "/opt/suk"))
    parser.add_argument("--health-timeout", type=int, default=int(os.environ.get("HEALTH_TIMEOUT", "90")))
    parser.add_argument("--gate-b64", default=os.environ.get("GATE_B64", ""))
    args = parser.parse_args(argv)
    docker = Docker(args.image, Path(args.suk_dir), args.gate_b64, args.health_timeout)
    manager = ReleaseManager(docker, args.image, Path(args.suk_dir), args.min_safe)
    try:
        if args.action == "upgrade":
            result = manager.upgrade(args.tag, args.expected_digest or None)
        else:
            result = manager.rollback(args.tag or None, args.expected_digest or None)
    except ReleaseError as exc:
        print(f"release error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
