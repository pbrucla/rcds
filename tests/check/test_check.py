import base64
import bz2
import gzip
import io
import json
import lzma
import os
import struct
import tarfile
import zipfile
from pathlib import Path

import pytest  # type: ignore
from click.testing import CliRunner

import rcds
from rcds.challenge import config
from rcds.check import scanner
from rcds.cli import cli

FLAG = "flag{r3al_flag_h3re}"
PLACEHOLDER = "flag{fake}"


def make_zip(files, compression=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def make_tar(files, mode="w:gz", links=None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as t:
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            t.addfile(info)
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return out.getvalue()


class Env:
    def __init__(self, root: Path):
        self.root = root
        self.chall = root / "web" / "chall"
        self.chall.mkdir(parents=True)
        self.project = {"flagFormat": r"flag\{[^}]*\}"}

    def config(self, **kwargs):
        cfg = {"name": "x", "description": "x", "flag": FLAG, **kwargs}
        (self.chall / "challenge.json").write_text(json.dumps(cfg))

    def provide(self, data, name="handout", **kwargs):
        if isinstance(data, str):
            data = data.encode()
        (self.chall / name).write_bytes(data)
        self.config(**{"provide": [name], **kwargs})

    def run(self, *args):
        (self.root / "rcds.json").write_text(json.dumps(self.project))
        before = self.snapshot()
        result = CliRunner().invoke(cli, ["check", *args])
        assert result.exception is None or isinstance(result.exception, SystemExit)
        # These have to hold for every single test
        assert FLAG not in result.output
        assert self.snapshot() == before
        return result.exit_code, result.output

    def snapshot(self):
        return sorted(self.root.parent.rglob("*"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "project"
    env = Env(root)
    monkeypatch.chdir(root)
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent.sock")
    return env


def test_clean(env):
    env.provide("nothing here")
    code, output = env.run()
    assert code == 0
    assert "OK web/chall" in output


@pytest.mark.parametrize("flag", [FLAG, {"file": "flag.txt"}, {"regex": r"^flag\{r3al_.*\}$"}])
def test_flag_sources(env, flag):
    (env.chall / "flag.txt").write_text(FLAG + "\n")
    env.provide(f"a\nb\n{FLAG}\n", flag=flag)
    code, output = env.run()
    assert code == 1
    assert "flag found in handout (line 3)" in output

    env.provide("clean", flag=flag)
    assert env.run()[0] == 0


def test_flag_file_provided_directly(env):
    env.provide(FLAG, name="flag.txt", flag={"file": "flag.txt"})
    assert env.run()[0] == 1


def test_no_flag(env):
    (env.chall / "challenge.json").write_text('{"name": "x", "description": "x"}')
    code, output = env.run()
    assert code == 0
    assert "note: no flag is set" in output


@pytest.mark.parametrize("flag", ["", "  \n"])
def test_empty_flag(env, flag):
    env.config(flag=flag)
    assert env.run()[0] == 2


@pytest.mark.parametrize("padding", range(6))
@pytest.mark.parametrize(
    "encode,label",
    [
        (lambda b: base64.b64encode(b), "base64"),
        (lambda b: base64.urlsafe_b64encode(b), "base64"),
        (lambda b: b.hex().encode(), "hex"),
        (lambda b: b.hex().upper().encode(), "hex"),
        (lambda b: b.decode().encode("utf-16-le"), "UTF-16"),
        (lambda b: b.decode().encode("utf-16-be"), "UTF-16"),
    ],
)
def test_encodings(env, encode, label, padding):
    env.provide(encode(b"A" * padding + FLAG.encode() + b"B" * (padding % 4)))
    code, output = env.run()
    assert code == 1
    assert f"as {label}" in output


@pytest.mark.parametrize("position", [-30, -10, 0, 10])
def test_across_chunks(env, position):
    env.provide(b"\n" * (scanner.CHUNK_SIZE + position) + FLAG.encode())
    code, output = env.run()
    assert code == 1
    assert f"(line {scanner.CHUNK_SIZE + position + 1})" in output


def test_lookalikes_only_warn(env):
    env.provide(make_zip({"a.txt": f"{PLACEHOLDER} flag{{other}}"}), name="a.zip")
    code, output = env.run()
    assert code == 0
    assert "warning: a.zip -> a.txt (2x): matches flagFormat" in output


def test_leak_is_not_also_a_lookalike(env):
    env.provide(FLAG)
    assert "warning" not in env.run()[1]


@pytest.mark.parametrize(
    "archive",
    [
        make_zip({"src/.env": FLAG}),
        make_zip({"src/.env": FLAG}, zipfile.ZIP_STORED),
        make_zip({"src/.env": FLAG}, zipfile.ZIP_LZMA),
        make_tar({"src/.env": FLAG.encode()}, "w:"),
        make_tar({"src/.env": FLAG.encode()}, "w:gz"),
        make_tar({"src/.env": FLAG.encode()}, "w:bz2"),
        make_tar({"src/.env": FLAG.encode()}, "w:xz"),
        # Appended to another file
        b"\x89PNG" + make_zip({"src/.env": FLAG}),
    ],
)
def test_archives(env, archive):
    # The name doesn't matter
    env.provide(archive, name="image.png")
    code, output = env.run()
    assert code == 1
    assert "flag found in image.png -> src/.env (line 1)" in output
    assert output.count("flag found in") == 1


@pytest.mark.parametrize("compress", [gzip.compress, bz2.compress, lzma.compress])
def test_compressed_file(env, compress):
    env.provide(compress(FLAG.encode()))
    assert env.run()[0] == 1


def test_nested_archives(env):
    inner = make_zip({"flag.txt": FLAG})
    env.provide(make_zip({"b.tar.gz": make_tar({"c.zip": inner})}), name="a.zip")
    code, output = env.run()
    assert code == 1
    assert "a.zip -> b.tar.gz -> c.zip -> flag.txt" in output


def test_tar_ending_with_zip(env):
    files = {"a.gz": gzip.compress(FLAG.encode()), "b.zip": make_zip({"x": "clean"})}
    env.provide(make_tar(files, "w:"))
    assert env.run()[0] == 1


@pytest.mark.parametrize("name", ["../../../evil", "/tmp/rcds-check-evil", "..\\evil"])
@pytest.mark.parametrize("make", [make_zip, make_tar])
def test_zip_slip(env, name, make):
    env.provide(make({name: b"clean"}))
    assert env.run()[0] == 0  # Env.run() checks that no files were created
    assert not os.path.exists("/tmp/rcds-check-evil")

    env.provide(make({name: FLAG.encode()}))
    assert env.run()[0] == 1


def test_tar_symlink_not_followed(env, tmp_path):
    (tmp_path / "outside").write_text(FLAG)
    link = {"link": str(tmp_path / "outside")}
    env.provide(make_tar({"link/x": b"clean"}, links=link))
    assert env.run()[0] == 0


def test_allow_flag(env):
    (env.chall / "a.7z").write_bytes(b"7z\xbc\xaf\x27\x1c" + FLAG.encode())
    entry = {"file": "a.7z", "as": "a.7z", "allowFlag": True}
    env.config(provide=[entry])
    code, output = env.run()
    assert code == 0
    assert "note: a.7z: not scanned because of `allowFlag`" in output

    # Only applies to that file
    (env.chall / "b").write_text(FLAG)
    env.config(provide=[entry, "b"])
    assert env.run()[0] == 1

    # Paths are still checked
    env.config(provide=[{**entry, "file": "../../../outside"}])
    assert env.run()[0] == 2


@pytest.mark.parametrize(
    "extra",
    [
        {"description": f"The flag is {FLAG}"},
        {"adminBot": {"code": f"const flag = '{FLAG}'"}},
        {"adminBot": {"file": "bot.js"}},
        {"provide": [{"file": "clean", "as": f"{FLAG}.txt"}]},
    ],
)
def test_other_places(env, extra):
    (env.chall / "bot.js").write_text(FLAG)
    (env.chall / "clean").write_text("")
    env.config(**extra)
    assert env.run()[0] == 1


@pytest.mark.parametrize("key", ["provide", "flag", "adminBot"])
@pytest.mark.parametrize("kind", ["relative", "absolute", "symlink"])
def test_path_escape(env, tmp_path, key, kind):
    outside = tmp_path / "outside"
    outside.write_text("SECRET")
    if kind == "relative":
        path = "../../../outside"
    elif kind == "absolute":
        path = str(outside)
    else:
        path = "link"
        (env.chall / "link").symlink_to(outside)
    value = [path] if key == "provide" else {"file": path}
    env.config(**{key: value})
    code, output = env.run()
    assert code == 2
    assert "outside the project root" in output
    assert "SECRET" not in output


def test_symlink_inside_project(env):
    (env.root / "shared").write_text(FLAG)
    (env.chall / "link").symlink_to(env.root / "shared")
    env.config(provide=["link"])
    assert env.run()[0] == 1


def encrypted_zip() -> bytes:
    data = bytearray(make_zip({"a": "x"}))
    data[6] |= 1
    data[data.index(b"PK\x01\x02") + 8] |= 1
    return bytes(data)


@pytest.mark.parametrize(
    "data,message",
    [
        (encrypted_zip(), "a: is encrypted"),
        (b"7z\xbc\xaf\x27\x1c", "7z files are not supported"),
        (b"Rar!\x1a\x07\x01\x00", "RAR files are not supported"),
        (make_zip({"a": "x" * 100})[:50], "could not read archive"),
        (gzip.compress(b"x" * 100)[:-10], "could not read archive"),
        (b"version https://git-lfs.github.com/spec/v1\n", "Git LFS pointer"),
    ],
)
def test_unreadable(env, data, message):
    env.provide(data)
    code, output = env.run()
    assert code == 2
    assert message in output


def test_unreadable_member_does_not_hide_leak(env):
    env.provide(make_zip({"a.7z": b"7z\xbc\xaf\x27\x1c", "b": FLAG}))
    code, output = env.run()
    assert code == 1
    assert "could not check" in output


def test_size_limits(env, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_MEMBER_SIZE", 3 * 1024 * 1024)
    monkeypatch.setattr(scanner, "MAX_TOTAL_SIZE", 5 * 1024 * 1024)
    env.provide(make_zip({"a": b"\0" * 4 * 1024 * 1024}))
    code, output = env.run()
    assert code == 2
    assert "larger than 3 MiB" in output

    env.provide(make_zip({c: b"\0" * 2 * 1024 * 1024 for c in "abc"}))
    code, output = env.run()
    assert code == 2
    assert "larger than 5 MiB" in output


def test_size_limit_ignores_header(env, monkeypatch):
    """The size in the headers is a lie, so it can't be what is checked"""
    monkeypatch.setattr(scanner, "MAX_MEMBER_SIZE", 1024 * 1024)
    data = bytearray(make_zip({"a": b"\0" * 4 * 1024 * 1024}))
    struct.pack_into("<I", data, 22, 1)
    struct.pack_into("<I", data, data.index(b"PK\x01\x02") + 24, 1)
    env.provide(bytes(data))
    assert env.run()[0] == 2


def test_member_and_depth_limits(env, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_MEMBERS", 5)
    env.provide(make_zip({str(i): "" for i in range(6)}))
    assert env.run()[0] == 2

    data = b"x"
    for _ in range(4):
        data = gzip.compress(data)
    env.provide(data)
    assert env.run()[0] == 0
    monkeypatch.setattr(scanner, "MAX_DEPTH", 3)
    assert env.run()[0] == 2


def test_output_injection(env):
    name = f"a\n::error::hi\x1b[31m##[error]{FLAG}"
    env.provide(make_tar({name: FLAG.encode()}))
    code, output = env.run()
    assert code == 1
    assert "\n::error" not in output
    assert "\x1b" not in output
    assert "##[" not in output
    assert "<flag>" in output


def test_config_errors_do_not_show_values(env):
    env.config(flag=[FLAG])
    assert env.run()[0] == 2
    (env.chall / "challenge.json").unlink()
    (env.chall / "challenge.yaml").write_text(f"name: [\nflag: '{FLAG}")
    code, output = env.run()
    assert code == 2
    assert "invalid YAML" in output


def test_flag_as_flag_file(env):
    env.config(flag={"file": FLAG})
    code, output = env.run()  # Env.run() checks that the flag isn't shown
    assert code == 2
    assert "`flag.file` references a file which does not exist" in output


def test_one_bad_challenge_does_not_stop_others(env):
    env.provide(FLAG)
    bad = env.root / "a" / "bad"
    bad.mkdir(parents=True)
    (bad / "challenge.yaml").write_text("[]")
    code, output = env.run()
    assert code == 1
    assert "ERROR a/bad" in output
    assert "FAIL web/chall" in output


def test_no_code_execution(env):
    env.project["backends"] = [{"resolve": "nonexistent_module", "options": {}}]
    env.config(
        description="{{ cycler.__init__.__globals__.os.mkdir('pwned') }}",
    )
    assert env.run()[0] == 0  # Env.run() checks that no files were created


def test_project_defaults(env):
    env.project["defaults"] = {"description": "default"}
    (env.chall / "challenge.json").write_text(json.dumps({"name": "x", "flag": FLAG}))
    assert env.run()[0] == 0


def test_challenge_dir(env, tmp_path):
    env.provide(FLAG)
    (env.root / "empty").mkdir()
    assert env.run("-c", "web")[0] == 1
    assert env.run("-c", "empty")[0] == 2
    assert env.run("-c", "nonexistent")[0] == 2
    assert env.run("-c", str(tmp_path))[0] == 2


class TestDeployConfigLoader:
    """`rcds deploy` has to reject files outside of the project as well"""

    @staticmethod
    @pytest.mark.parametrize("key", ["provide", "flag"])
    def test_path_escape(env, tmp_path, monkeypatch, key):
        from unittest.mock import Mock

        (tmp_path / "outside").write_text("SECRET")
        path = "../../../outside"
        env.config(**{key: [path] if key == "provide" else {"file": path}})
        (env.root / "rcds.json").write_text("{}")
        project = rcds.Project(env.root, docker_client=Mock())
        with pytest.raises(config.TargetFileOutsideProjectError):
            config.ConfigLoader(project).load_config(env.chall / "challenge.json")
