from typing import Any, Dict, List, Optional, Tuple

import pytest

import rcds.backends.rctf.backend as rctf_backend
from rcds.backends.rctf.rctf import RCTFAdmin
from rcds.challenge.docker import ContainerManager
from rcds.project import Project


class FakeRCTFAdmin:
    """Stands in for RCTFAdmin so no network calls are made."""

    def __init__(self, endpoint: str, login_token: Optional[str]):
        self.calls: List[Tuple[str, str, Any]] = []

    def list_challenges_v1(self) -> List[Dict[str, Any]]:
        return []

    def put_challenge_v1(self, chall_id: str, data: Dict[str, Any]) -> None:
        self.calls.append(("challenge", chall_id, data))

    def put_challenge_instancer_config_v2(self, chall_id: str, config: Any) -> None:
        self.calls.append(("instancer", chall_id, config))

    def put_challenge_admin_bot_v2(self, chall_id: str, code: Optional[str]) -> None:
        self.calls.append(("admin_bot", chall_id, code))

    def get_url_for_files_v1(self, files: Dict[str, str]) -> Dict[str, Optional[str]]:
        return {}

    def create_upload_v1(self, uploads: Dict[str, bytes]) -> Dict[str, str]:
        return {}

    def instancer_calls(self) -> List[Tuple[str, Any]]:
        return [(c[1], c[2]) for c in self.calls if c[0] == "instancer"]


BASE_CHALLENGE = """
name: Web demo
author: tester
category: web
description: hi
flag: flag{test}
value: 100
"""

PLAIN = """
instancerConfig:
  instancer: docker
  timeoutMilliseconds: 600000
  config:
    services:
      app:
        image: redis:7
"""

WITH_BUILD = """
extraBuilds:
  app: ./app
instancerConfig:
  instancer: docker
  timeoutMilliseconds: 600000
  config:
    services:
      app:
        image: { rcdsImage: app }
        environment:
          FLAG: ${RCTF_FLAG}
          TEMPLATE: "{{ untouched }}"
      redis:
        image: redis:7
    list:
      - { rcdsImage: app }
  expose:
    - kind: https
      hostPrefix: web-demo
      containerName: app
      containerPort: 8080
    - kind: tcp
      hostPrefix: hidden
      containerName: redis
      containerPort: 6379
      shouldDisplay: false
"""


@pytest.fixture
def make_project(tmp_path, monkeypatch):
    def make(extra: str) -> Project:
        monkeypatch.setattr(rctf_backend, "RCTFAdmin", FakeRCTFAdmin)
        (tmp_path / "rcds.yaml").write_text("""
docker:
  image:
    prefix: registry.com/ns
backends:
  - resolve: rctf
    options:
      url: http://rctf.example.com
      token: dummy
""")
        chall_dir = tmp_path / "web-demo"
        (chall_dir / "app").mkdir(parents=True)
        (chall_dir / "app" / "Dockerfile").write_text("FROM scratch\n")
        (chall_dir / "challenge.yaml").write_text(BASE_CHALLENGE + extra)
        project = Project(tmp_path)
        project.load_backends()
        return project

    return make


def commit(project: Project, containers: bool = True) -> FakeRCTFAdmin:
    project.load_all_challenges()
    if containers:
        for challenge in project.challenges.values():
            ContainerManager(challenge)
    backend = project.scoreboard_backend
    assert backend is not None
    backend.commit(partial=True)
    return backend._admin  # type: ignore


def test_images_and_defaults_are_filled_in(make_project):
    project = make_project(WITH_BUILD)
    admin = commit(project)
    (challenge,) = project.challenges.values()
    tag = ContainerManager(challenge).containers["app"].get_full_tag()
    assert tag.startswith("registry.com/ns/")
    assert admin.instancer_calls() == [
        (
            "web-demo",
            {
                "challengeIntegrationId": "web-demo",
                "instancer": "docker",
                "timeoutMilliseconds": 600000,
                "extendable": True,
                "config": {
                    "services": {
                        "app": {
                            "image": tag,
                            "environment": {
                                "FLAG": "${RCTF_FLAG}",
                                "TEMPLATE": "{{ untouched }}",
                            },
                        },
                        "redis": {"image": "redis:7"},
                    },
                    "list": [tag],
                },
                "expose": [
                    {
                        "kind": "https",
                        "hostPrefix": "web-demo",
                        "containerName": "app",
                        "containerPort": 8080,
                        "shouldDisplay": True,
                    },
                    {
                        "kind": "tcp",
                        "hostPrefix": "hidden",
                        "containerName": "redis",
                        "containerPort": 6379,
                        "shouldDisplay": False,
                    },
                ],
            },
        )
    ]


def test_explicit_values_override_defaults(make_project):
    admin = commit(
        make_project(PLAIN + "  extendable: false\n  challengeIntegrationId: other\n")
    )
    ((_, config),) = admin.instancer_calls()
    assert config["extendable"] is False
    assert config["challengeIntegrationId"] == "other"
    assert config["expose"] == []


def test_upload_order(make_project):
    admin = commit(make_project(PLAIN + "adminBot:\n  code: x\n"))
    assert [c[0] for c in admin.calls] == ["challenge", "instancer", "admin_bot"]
    assert "instancerConfig" not in admin.calls[0][2]


def test_null_removes(make_project):
    admin = commit(make_project("instancerConfig: null\n"), containers=False)
    assert admin.instancer_calls() == [("web-demo", None)]


def test_absent_leaves_untouched(make_project):
    admin = commit(make_project(""))
    assert [c[0] for c in admin.calls] == ["challenge"]


def test_no_docker_skips_only_configs_with_image_references(make_project, capsys):
    admin = commit(make_project(WITH_BUILD), containers=False)
    assert [c[0] for c in admin.calls] == ["challenge"]
    assert "web-demo: not uploading instancerConfig" in capsys.readouterr().out


def test_no_docker_uploads_plain_images(make_project):
    admin = commit(make_project(PLAIN), containers=False)
    assert len(admin.instancer_calls()) == 1


@pytest.mark.parametrize(
    "ref,message",
    [
        ("{ rcdsImage: nope }", '"nope" which is not defined in `extraBuilds`'),
        ("{ rcdsImage: app, tag: x }", "only key"),
        ("{ rcdsImage: [app] }", "only key"),
    ],
)
def test_bad_image_reference_fails_before_upload(make_project, ref, message):
    project = make_project(WITH_BUILD.replace("{ rcdsImage: app }", ref))
    with pytest.raises(ValueError, match=message):
        commit(project)
    assert project.scoreboard_backend._admin.calls == []


@pytest.mark.parametrize(
    "extra",
    [
        PLAIN.replace("  instancer: docker\n", ""),
        PLAIN.replace("  timeoutMilliseconds: 600000\n", ""),
        PLAIN + "  extendible: true\n",
        # `config:` with nothing but a comment under it is null
        "instancerConfig:\n  instancer: docker\n  timeoutMilliseconds: 1\n"
        "  config:\n    # todo\n",
        WITH_BUILD.replace("containerPort: 8080", "containerPort: 0"),
        WITH_BUILD.replace("kind: https", "kind: ftp"),
    ],
)
def test_invalid_config_is_rejected(make_project, extra):
    with pytest.raises(Exception, match="instancerConfig"):
        make_project(extra).load_all_challenges()


@pytest.mark.parametrize(
    "reply,error",
    [
        ({"kind": "goodChallengeUpdateV2"}, None),
        (
            {"kind": "badInstancerConfig", "data": {"error": "bad image"}},
            "chall: rCTF rejected the instancer config: bad image",
        ),
        ({"kind": "badEndpoint"}, "requires rCTF v2"),
        ({"kind": "badPerms"}, "badPerms"),
    ],
)
def test_client(monkeypatch, reply, error):
    client = RCTFAdmin("http://rctf.example.com/", None)
    requests = []

    class Response:
        def json(self):
            return reply

    def request(method, path, **kwargs):
        requests.append((method, path, kwargs["json"]))
        return Response()

    monkeypatch.setattr(client.session_v2, "request", request)
    if error is None:
        client.put_challenge_instancer_config_v2("chall", {"config": {}})
    else:
        with pytest.raises(RuntimeError, match=error):
            client.put_challenge_instancer_config_v2("chall", {"config": {}})
    assert requests == [
        ("PUT", "challs/chall", {"data": {"instancerConfig": {"config": {}}}})
    ]
