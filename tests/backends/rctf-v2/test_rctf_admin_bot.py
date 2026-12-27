from typing import Any, Dict, List, Optional, Tuple

import pytest

import rcds.backends.rctf.backend as rctf_backend
from rcds.project import Project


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


BASE_CHALLENGE = """
name: {name}
author: tester
category: web
description: Visit {{{{ challenge.name }}}}
flag: flag{{test}}
value: 100
"""


def make_project(tmp_path, monkeypatch, challenges: Dict[str, str]) -> Project:
    monkeypatch.setattr(rctf_backend, "RCTFAdmin", FakeRCTFAdmin)
    root = tmp_path / "project"
    root.mkdir()
    (root / "rcds.yaml").write_text("""
backends:
  - resolve: rctf
    options:
      url: http://rctf.example.com
      token: dummy
""")
    for name, extra in challenges.items():
        chall_dir = root / name
        chall_dir.mkdir()
        (chall_dir / "challenge.yaml").write_text(
            BASE_CHALLENGE.format(name=name) + extra
        )
    project = Project(root)
    project.load_backends()
    return project


def commit(project: Project) -> FakeRCTFAdmin:
    project.load_all_challenges()
    backend = project.scoreboard_backend
    assert backend is not None
    backend.commit(partial=True)
    return backend._admin  # type: ignore


def test_inline_code_is_uploaded(tmp_path, monkeypatch):
    project = make_project(
        tmp_path,
        monkeypatch,
        {"inline": "adminBot:\n  code: |\n    export const challenge = 1\n"},
    )
    admin = commit(project)
    assert admin.admin_bot_calls == [("inline", "export const challenge = 1\n")]
    # The v1 payload itself never carries the handler
    assert "adminBot" not in admin.put_calls[0][1]
    assert "adminBotConfig" not in admin.put_calls[0][1]


def test_file_is_uploaded(tmp_path, monkeypatch):
    project = make_project(
        tmp_path, monkeypatch, {"fromfile": "adminBot:\n  file: bot/admin-bot.ts\n"}
    )
    (project.root / "fromfile" / "bot").mkdir()
    (project.root / "fromfile" / "bot" / "admin-bot.ts").write_text("// from file\n")
    admin = commit(project)
    assert admin.admin_bot_calls == [("fromfile", "// from file\n")]


def test_template_is_rendered_only_when_enabled(tmp_path, monkeypatch):
    project = make_project(
        tmp_path,
        monkeypatch,
        {
            "templated": (
                "adminBot:\n  template: true\n"
                "  code: \"const NAME = '{{ challenge.name }}'\"\n"
            ),
            "raw": "adminBot:\n  code: \"const NAME = '{{ challenge.name }}'\"\n",
        },
    )
    admin = commit(project)
    assert sorted(admin.admin_bot_calls) == [
        ("raw", "const NAME = '{{ challenge.name }}'"),
        ("templated", "const NAME = 'templated'"),
    ]


def test_null_removes_and_absent_leaves_untouched(tmp_path, monkeypatch):
    project = make_project(
        tmp_path, monkeypatch, {"removed": "adminBot: null\n", "untouched": ""}
    )
    admin = commit(project)
    assert admin.admin_bot_calls == [("removed", None)]
    assert sorted(c[0] for c in admin.put_calls) == ["removed", "untouched"]


def test_code_and_file_together_is_rejected(tmp_path, monkeypatch):
    project = make_project(
        tmp_path,
        monkeypatch,
        {"both": "adminBot:\n  code: x\n  file: admin-bot.ts\n"},
    )
    with pytest.raises(Exception, match="is not valid under any of the given schemas"):
        project.load_all_challenges()


def test_missing_file_is_rejected_before_upload(tmp_path, monkeypatch):
    project = make_project(
        tmp_path, monkeypatch, {"missing": "adminBot:\n  file: nope.ts\n"}
    )
    project.load_all_challenges()
    backend = project.scoreboard_backend
    assert backend is not None
    with pytest.raises(ValueError, match="does not exist"):
        backend.commit(partial=True)
    assert backend._admin.put_calls == []  # type: ignore
