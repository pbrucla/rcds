from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import pytest
from click.testing import CliRunner
from kubernetes.client.exceptions import ApiException  # type: ignore

import rcds.backends.k8s.backend as k8s_backend
import rcds.backends.rctf.backend as rctf_backend
from rcds.backends.k8s.rctf_v2_admin_bot_env import (
    ENV_HASH_ANNOTATION,
    RCTFV2AdminBotEnvSync,
    secret_hash,
)
from rcds.cli.deploy import deploy
from rcds.project import Project

# k8s and rctf backends: collecting and merging adminBot.environment


class FakeRCTFAdmin:
    """Stands in for RCTFAdmin so no network calls are made."""

    def __init__(self, endpoint: str, login_token: Optional[str]):
        self.put_calls: List[Tuple[str, Dict[str, Any]]] = []
        self.admin_bot_calls: List[Tuple[str, Optional[str]]] = []

    def list_challenges_v1(self) -> List[Dict[str, Any]]:
        return []

    def put_challenge_v1(self, chall_id: str, data: Dict[str, Any]) -> None:
        self.put_calls.append((chall_id, data))

    def put_challenge_admin_bot_v2(self, chall_id: str, code: Optional[str]) -> None:
        self.admin_bot_calls.append((chall_id, code))

    def delete_challenge_v1(self, chall_id: str) -> None:
        raise AssertionError("unexpected delete")

    def get_url_for_files_v1(self, files: Dict[str, str]) -> Dict[str, Optional[str]]:
        return {name: None for name in files}

    def create_upload_v1(self, uploads: Dict[str, bytes]) -> Dict[str, str]:
        return {name: f"https://example.com/{name}" for name in uploads}


class FakeEnvSync:
    """Stands in for RCTFV2AdminBotEnvSync so no Kubernetes calls are made."""

    def __init__(self, options: Dict[str, Any]):
        self.options = options
        self.calls: List[Tuple[Dict[str, str], bool]] = []

    def sync(self, env: Dict[str, str], partial: bool) -> None:
        self.calls.append((env, partial))


BASE_CHALLENGE = """
name: {name}
author: tester
category: web
description: desc
flag: flag{{test}}
value: 100
"""

K8S_BACKEND = """
  - resolve: k8s
    options:
      domain: example.com
"""

ENV_OPTION = """
      rctfAdminBotEnvironment:
        namespace: rctf
        secret: admin-bot-challenge-env
"""

RCTF_BACKEND = """
  - resolve: rctf
    options:
      url: http://rctf.example.com
      token: dummy
"""


def admin_bot(env: Dict[str, str]) -> str:
    lines = "".join(f'    {k}: "{v}"\n' for k, v in env.items())
    return "adminBot:\n  code: x\n  environment:\n" + lines


class Cluster:
    """Records the k8s backend's other cluster calls, which tests don't make."""

    def __init__(self):
        self.manifest_syncs = 0

    def sync_manifests(self, manifests, partial=False):
        self.manifest_syncs += 1


def make_project(
    tmp_path,
    monkeypatch,
    challenges: Dict[str, str],
    k8s: bool = True,
    env_option: bool = True,
) -> Tuple[Path, Cluster]:
    cluster = Cluster()
    monkeypatch.setattr(rctf_backend, "RCTFAdmin", FakeRCTFAdmin)
    monkeypatch.setattr(k8s_backend, "RCTFV2AdminBotEnvSync", FakeEnvSync)
    monkeypatch.setattr(k8s_backend.config, "load_kube_config", lambda **_: None)
    monkeypatch.setattr(k8s_backend, "ensure_seccomp_profiles", lambda *_: None)
    monkeypatch.setattr(k8s_backend, "sync_manifests", cluster.sync_manifests)
    monkeypatch.setattr("docker.from_env", mock.Mock)
    root = tmp_path / "project"
    root.mkdir()
    backends = ""
    if k8s:
        backends += K8S_BACKEND + (ENV_OPTION if env_option else "")
    backends += RCTF_BACKEND
    (root / "rcds.yaml").write_text(
        "docker:\n  image:\n    prefix: test\nbackends:" + backends
    )
    for name, extra in challenges.items():
        chall_dir = root / name
        chall_dir.mkdir()
        (chall_dir / "challenge.yaml").write_text(
            BASE_CHALLENGE.format(name=name) + extra
        )
    return root, cluster


def load(root: Path) -> Project:
    project = Project(root)
    project.load_backends()
    project.load_all_challenges()
    return project


def commit(project: Project, partial: bool = False, dry_run: bool = False):
    k8s = project.container_backends["k8s"]
    k8s.commit(dry_run=dry_run, partial=partial)
    assert project.scoreboard_backend is not None
    project.scoreboard_backend.commit(partial=partial)
    return k8s, project.scoreboard_backend


def test_environment_is_merged_and_not_sent_to_rctf(tmp_path, monkeypatch):
    root, _ = make_project(
        tmp_path,
        monkeypatch,
        {
            "one": admin_bot({"CHALL_ONE_PW": "a"}),
            "two": admin_bot({"CHALL_TWO_PW": "b", "SHARED": "s"}),
            "three": admin_bot({"SHARED": "s"}),  # same value is fine
            "plain": "",
        },
    )
    k8s, rctf = commit(load(root))
    assert k8s._rctf_v2_admin_bot_env_sync.options == {
        "namespace": "rctf",
        "secret": "admin-bot-challenge-env",
    }
    assert k8s._rctf_v2_admin_bot_env_sync.calls == [
        ({"CHALL_ONE_PW": "a", "CHALL_TWO_PW": "b", "SHARED": "s"}, False)
    ]
    for _, data in rctf._admin.put_calls:
        assert "environment" not in str(data)
    # only the handler code goes to rCTF
    assert sorted(rctf._admin.admin_bot_calls) == [
        ("one", "x"),
        ("three", "x"),
        ("two", "x"),
    ]


def test_partial_deploy_is_passed_through(tmp_path, monkeypatch):
    root, _ = make_project(
        tmp_path, monkeypatch, {"one": admin_bot({"CHALL_ONE_PW": "a"})}
    )
    k8s, _ = commit(load(root), partial=True)
    assert k8s._rctf_v2_admin_bot_env_sync.calls == [({"CHALL_ONE_PW": "a"}, True)]


def test_dry_run_writes_nothing(tmp_path, monkeypatch):
    root, _ = make_project(
        tmp_path, monkeypatch, {"one": admin_bot({"CHALL_ONE_PW": "a"})}
    )
    k8s, _ = commit(load(root), dry_run=True)
    assert k8s._rctf_v2_admin_bot_env_sync.calls == []


def test_full_deploy_without_environment_still_syncs(tmp_path, monkeypatch):
    # so variables of removed challenges are pruned from the Secret
    root, _ = make_project(tmp_path, monkeypatch, {"plain": ""})
    k8s, _ = commit(load(root))
    assert k8s._rctf_v2_admin_bot_env_sync.calls == [({}, False)]


def test_hidden_challenges_are_skipped(tmp_path, monkeypatch):
    root, _ = make_project(
        tmp_path,
        monkeypatch,
        {"hidden": "visible: false\n" + admin_bot({"CHALL_HIDDEN": "h"})},
    )
    k8s, _ = commit(load(root))
    assert k8s._rctf_v2_admin_bot_env_sync.calls == [({}, False)]


def test_conflicts_are_rejected_before_any_cluster_change(tmp_path, monkeypatch):
    root, cluster = make_project(
        tmp_path,
        monkeypatch,
        {"one": admin_bot({"SHARED": "a"}), "two": admin_bot({"SHARED": "b"})},
    )
    project = load(root)
    k8s = project.container_backends["k8s"]
    with pytest.raises(ValueError, match="SHARED` conflicts"):
        k8s.commit()
    assert k8s._rctf_v2_admin_bot_env_sync.calls == []  # type: ignore
    assert cluster.manifest_syncs == 0


def test_missing_k8s_option_is_rejected_before_any_cluster_change(
    tmp_path, monkeypatch
):
    root, cluster = make_project(
        tmp_path,
        monkeypatch,
        {"one": admin_bot({"CHALL_ONE_PW": "a"})},
        env_option=False,
    )
    project = load(root)
    with pytest.raises(ValueError, match="CHALL_ONE_PW but the k8s backend"):
        project.container_backends["k8s"].commit()
    assert cluster.manifest_syncs == 0


def test_missing_k8s_backend_is_rejected_by_rctf(tmp_path, monkeypatch):
    root, _ = make_project(
        tmp_path, monkeypatch, {"one": admin_bot({"CHALL_ONE_PW": "a"})}, k8s=False
    )
    project = load(root)
    rctf = project.scoreboard_backend
    assert rctf is not None
    with pytest.raises(ValueError, match="rctfAdminBotEnvironment` option is not"):
        rctf.commit()
    assert rctf._admin.put_calls == []  # type: ignore


def test_no_option_and_no_environment_is_fine(tmp_path, monkeypatch):
    root, _ = make_project(tmp_path, monkeypatch, {"plain": ""}, env_option=False)
    k8s, rctf = commit(load(root))
    assert k8s._rctf_v2_admin_bot_env_sync is None
    assert [c[0] for c in rctf._admin.put_calls] == ["plain"]


@pytest.mark.parametrize(
    "extra",
    [
        'adminBot:\n  code: x\n  environment:\n    "BAD-NAME": "v"\n',
        "adminBot:\n  code: x\n  environment:\n    PORT: 1337\n",
    ],
    ids=["invalid-name", "non-string-value"],
)
def test_invalid_environment_is_rejected(tmp_path, monkeypatch, extra):
    root, _ = make_project(tmp_path, monkeypatch, {"bad": extra})
    with pytest.raises(Exception, match="is not valid under any of the given schemas"):
        load(root)


@pytest.mark.parametrize("no_docker", [False, True], ids=["deploy", "dry-run"])
def test_deploy_syncs_even_when_k8s_has_no_challenges(tmp_path, monkeypatch, no_docker):
    # e.g. a partial deploy of challenges that all use another container backend
    root, cluster = make_project(
        tmp_path,
        monkeypatch,
        {"elsewhere": "backend: other\n" + admin_bot({"CHALL_PW": "a"})},
    )
    synced: List[Tuple[bool, bool]] = []
    commits: List[bool] = []
    monkeypatch.setattr(
        k8s_backend.ContainerBackend,
        "sync_rctf_v2_admin_bot_environment",
        lambda self, dry_run=False, partial=False: synced.append((dry_run, partial)),
    )
    monkeypatch.setattr(
        k8s_backend.ContainerBackend,
        "commit",
        lambda self, dry_run=False, partial=False: commits.append(dry_run),
    )
    # without -D, deploy checks every challenge's containers (none here)
    monkeypatch.setattr(
        "rcds.challenge.docker.ContainerManager",
        lambda challenge: SimpleNamespace(containers={}),
    )
    monkeypatch.chdir(root)
    args = ["-c", "elsewhere"] + (["-D"] if no_docker else [])
    result = CliRunner().invoke(deploy, args, catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert commits == []  # k8s has nothing to deploy...
    assert synced == [(no_docker, True)]  # ...but the Secret is still written


# RCTFV2AdminBotEnvSync: writing the Secret and restarting the worker


class FakeCore:
    def __init__(self, existing: Optional[Dict[str, str]]):
        # existing: the Secret's current data, or None if it doesn't exist
        self.data = existing
        self.calls: List[Tuple[str, Any]] = []

    def read_namespaced_secret(self, name, namespace):
        if self.data is None:
            raise ApiException(status=404)
        return SimpleNamespace(data=self.data)

    def create_namespaced_secret(self, namespace, body):
        self.calls.append(("create", body))
        self.data = dict(body["stringData"])
        return SimpleNamespace(data=self.data)

    def replace_namespaced_secret(self, name, namespace, body):
        self.calls.append(("replace", body))
        self.data = dict(body["stringData"])
        return SimpleNamespace(data=self.data)

    def patch_namespaced_secret(self, name, namespace, body):
        self.calls.append(("patch", body))
        self.data = {**(self.data or {}), **body["stringData"]}
        return SimpleNamespace(data=self.data)


class FakeApps:
    def __init__(self, annotations: Optional[Dict[str, str]] = None):
        self.annotations = annotations
        self.patches: List[Dict[str, Any]] = []

    def read_namespaced_deployment(self, name, namespace):
        metadata = SimpleNamespace(annotations=self.annotations)
        return SimpleNamespace(
            spec=SimpleNamespace(template=SimpleNamespace(metadata=metadata))
        )

    def patch_namespaced_deployment(self, name, namespace, body):
        self.patches.append(body)
        self.annotations = body["spec"]["template"]["metadata"]["annotations"]


def make_sync(core: FakeCore, apps: FakeApps, deployment: bool = True):
    options = {"namespace": "rctf", "secret": "env"}
    if deployment:
        options["deployment"] = "admin-bot"
    sync = RCTFV2AdminBotEnvSync(options)
    sync._core = core
    sync._apps = apps
    return sync


def test_secret_is_created_when_missing():
    core, apps = FakeCore(None), FakeApps()
    make_sync(core, apps).sync({"A": "1"}, partial=False)
    assert [c[0] for c in core.calls] == ["create"]
    body = core.calls[0][1]
    assert body["metadata"]["namespace"] == "rctf"
    assert body["metadata"]["labels"] == {"app.kubernetes.io/managed-by": "rcds"}
    assert len(apps.patches) == 1


def test_full_deploy_replaces_contents():
    core, apps = FakeCore({"OLD": "x", "A": "0"}), FakeApps()
    make_sync(core, apps).sync({"A": "1"}, partial=False)
    assert [c[0] for c in core.calls] == ["replace"]
    assert core.data == {"A": "1"}


def test_partial_deploy_only_patches_given_variables():
    core, apps = FakeCore({"OTHER": "keep", "A": "0"}), FakeApps()
    make_sync(core, apps).sync({"A": "1"}, partial=True)
    assert core.calls == [
        (
            "patch",
            {
                "metadata": {
                    "name": "env",
                    "namespace": "rctf",
                    "labels": {"app.kubernetes.io/managed-by": "rcds"},
                },
                "stringData": {"A": "1"},
            },
        )
    ]
    assert core.data == {"OTHER": "keep", "A": "1"}


def test_partial_deploy_with_no_variables_does_nothing():
    core, apps = FakeCore({"OTHER": "keep"}), FakeApps()
    make_sync(core, apps).sync({}, partial=True)
    assert core.calls == []
    assert apps.patches == []


def test_worker_restarts_only_when_contents_change():
    core = FakeCore({"A": "1"})
    apps = FakeApps({ENV_HASH_ANNOTATION: secret_hash({"A": "1"}), "other": "x"})
    sync = make_sync(core, apps)

    sync.sync({"A": "1"}, partial=False)
    assert apps.patches == []

    sync.sync({"A": "2"}, partial=False)
    assert apps.patches == [
        {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {ENV_HASH_ANNOTATION: secret_hash({"A": "2"})}
                    }
                }
            }
        }
    ]


def test_no_restart_without_deployment_option():
    core, apps = FakeCore({"A": "1"}), FakeApps()
    make_sync(core, apps, deployment=False).sync({"A": "2"}, partial=False)
    assert [c[0] for c in core.calls] == ["replace"]
    assert apps.patches == []


def test_other_read_errors_are_raised():
    class BrokenCore(FakeCore):
        def read_namespaced_secret(self, name, namespace):
            raise ApiException(status=403)

    core, apps = BrokenCore(None), FakeApps()
    with pytest.raises(ApiException):
        make_sync(core, apps).sync({"A": "1"}, partial=False)
    assert core.calls == []
