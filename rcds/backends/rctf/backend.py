import os
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import re
from typing import Any, Dict, Optional, Set

import rcds
import rcds.backend
from rcds.util import deep_merge, load_any
from rcds.util.jsonschema import DefaultValidatingDraft7Validator
from rcds.util.paths import PathEscapeError, resolve_within

from rcds.backends.k8s.rctf_v2_admin_bot_env import (
    collect_rctf_v2_admin_bot_environment,
    missing_option_error,
)

from .rctf_v2_instancer_config import (
    RCTF_V2_INSTANCER_CONFIG_SCHEMA,
    build_rctf_v2_instancer_config,
    has_image_references,
    validate_image_references,
)
from .rctf import RCTFAdmin

options_schema_validator = DefaultValidatingDraft7Validator(
    schema=load_any(Path(__file__).parent / "options.schema.yaml")
)


class ScoreboardBackend(rcds.backend.BackendScoreboard):
    _project: rcds.Project
    _options: Dict[str, Any]
    _admin: RCTFAdmin

    def __init__(self, project: rcds.Project, options: Dict[str, Any]):
        self._project = project
        self._options = options

        for option_key in ["url", "token"]:
            env_key = f"RCDS_RCTF_{option_key.upper()}"
            self._options[option_key] = os.environ.get(
                env_key, self._options.get(option_key, None)
            )

        # FIXME: validate options better
        if not options_schema_validator.is_valid(self._options):
            raise ValueError("Invalid options")

        self._admin = RCTFAdmin(self._options["url"], self._options["token"])

    def patch_challenge_schema(self, schema: Dict[str, Any]) -> None:
        # Disallow regex flags
        flag_schema = next(
            s for s in schema["properties"]["flag"]["oneOf"] if s["type"] == "object"
        )
        flag_schema["properties"].pop("regex")
        flag_schema["oneOf"] = [
            s for s in flag_schema["oneOf"] if s["required"][0] != "regex"
        ]

        # tiebreakEligible flag
        schema["properties"]["tiebreakEligible"] = {
            "type": "boolean",
            "description": "Whether or not this challenge affects tiebreakers.",
            "default": True,
        }

        # sortWeight
        schema["properties"]["sortWeight"] = {
            "type": "number",
            "description": (
                "A parameter used for ordering when points and solves are equal."
            ),
            "default": 0,
        }

        # adminBot (rCTF v2 only)
        # No "default" keywords in here: the default-filling validator would call
        # setdefault() on an explicit `adminBot: null`.
        admin_bot_properties = {
            "code": {
                "type": "string",
                "description": "Inline admin bot handler source.",
            },
            "file": {
                "type": "string",
                "description": (
                    "Path to the admin bot handler source, relative to the"
                    " challenge directory."
                ),
            },
            "template": {
                "type": "boolean",
                "description": (
                    "Render the handler source as a Jinja template with the same"
                    " context as the description. Defaults to false."
                ),
            },
            "environment": {
                "type": "object",
                "description": (
                    "Environment variables for the admin bot worker, written to"
                    " the Kubernetes Secret set by the k8s backend's"
                    " `rctfAdminBotEnvironment` option. They are never sent to"
                    " rCTF."
                ),
                "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
                "additionalProperties": {"type": "string"},
            },
        }
        schema["properties"]["adminBot"] = {
            "description": (
                "rCTF v2 admin bot handler for this challenge. Provide exactly one"
                " of `code` or `file`. Set to null to remove the handler from"
                " rCTF; omit to leave whatever rCTF currently has untouched."
            ),
            "oneOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "properties": admin_bot_properties,
                    "additionalProperties": False,
                    "required": ["code"],
                    "not": {"required": ["file"]},
                },
                {
                    "type": "object",
                    "properties": admin_bot_properties,
                    "additionalProperties": False,
                    "required": ["file"],
                    "not": {"required": ["code"]},
                },
            ],
        }

        # instancerConfig (rCTF v2 only)
        schema["properties"]["instancerConfig"] = deepcopy(
            RCTF_V2_INSTANCER_CONFIG_SCHEMA
        )

        schema["required"] += ["author", "category", "tiebreakEligible", "sortWeight"]

    def commit(self, dry_run: bool = False, partial: bool = False) -> bool:
        # Validate challenges
        for challenge in self._project.challenges.values():
            self.validate_challenge(challenge)

        self.check_rctf_v2_admin_bot_environment()

        for challenge in self._project.challenges.values():
            self.preprocess_challenge(challenge, partial=partial)

        # validate sort order
        if "sortOrder" in self._options and not partial:
            chall_ids = set(
                challenge.config["id"]
                for challenge in self._project.challenges.values()
            )
            for chall_id in self._options["sortOrder"]:
                if chall_id not in chall_ids:
                    print(
                        f"WARNING: sortOrder specifies challenge {chall_id} which doesn't exist"
                    )

        # Begin actual commit
        remote_challenges: Set[str] = set(
            c["id"]
            for c in self._admin.list_challenges_v1()
            if c.get("managedBy", None) == "rcds"
        )
        for challenge in self._project.challenges.values():
            if not challenge.config["visible"]:
                continue
            try:
                remote_challenges.remove(challenge.config["id"])
            except KeyError:
                pass
            self.commit_challenge(challenge)
        if not partial:
            for chall_id in remote_challenges:
                print(f"Deleting {chall_id}")
                self._admin.delete_challenge_v1(chall_id)
        return True

    def validate_challenge(self, challenge: rcds.Challenge) -> None:
        """
        Raises exception on validation fail
        """
        if isinstance(challenge.config["flag"], dict):
            if challenge.config["flag"]["regex"] is not None:
                raise ValueError("rCTF does not support regex flags")
            else:
                raise RuntimeError(
                    'Unexpected content in "flag" key on challenge config'
                )
        admin_bot = challenge.config.get("adminBot")
        if isinstance(admin_bot, dict) and "file" in admin_bot:
            try:
                path = resolve_within(
                    self._project.root, challenge.root, admin_bot["file"]
                )
            except PathEscapeError as e:
                raise ValueError(
                    f"{challenge.config['id']}: `adminBot.file` references file"
                    f" \"{admin_bot['file']}\", but {e}"
                )
            if not path.is_file():
                raise ValueError(
                    f"{challenge.config['id']}: `adminBot.file` references file"
                    f" \"{admin_bot['file']}\" which does not exist"
                )
        validate_image_references(challenge)

    def check_rctf_v2_admin_bot_environment(self) -> None:
        """
        The k8s backend writes `adminBot.environment` to a Secret. It runs before
        this backend and checks the same things, but this catches projects with
        no k8s backend, where the variables would otherwise be silently dropped.
        """
        env = collect_rctf_v2_admin_bot_environment(self._project.challenges.values())
        if env and not any(
            getattr(backend, "has_rctf_v2_admin_bot_environment", False)
            for backend in self._project.container_backends.values()
        ):
            raise missing_option_error(env)

    def get_admin_bot_code(self, challenge: rcds.Challenge) -> Optional[str]:
        """
        Resolve the challenge's admin bot handler source (inline or from file),
        rendering it as a template if requested. Returns None if `adminBot` is
        null or absent.
        """
        admin_bot = challenge.config.get("adminBot")
        if not isinstance(admin_bot, dict):
            return None
        if "file" in admin_bot:
            code = (challenge.root / admin_bot["file"]).read_text()
        else:
            code = admin_bot["code"]
        if admin_bot.get("template", False):
            code = challenge.render_template(code)
        return code

    def preprocess_challenge(self, challenge: rcds.Challenge, partial: bool = False) -> None:
        chall_id = challenge.config["id"]
        if "sortOrder" in self._options:
            if chall_id in self._options["sortOrder"]:
                challenge.config["sortWeight"] = -self._options["sortOrder"].index(
                    chall_id
                )
            elif not partial:
                print(
                    f"WARNING: sortOrder specified but does not contain challenge {chall_id}"
                )

    def commit_challenge(self, challenge: rcds.Challenge) -> None:
        chall_id = challenge.config["id"]
        rctf_challenge: Dict[str, Any] = {"managedBy": "rcds"}
        for common_field in [
            "name",
            "author",
            "category",
            "flag",
            "tiebreakEligible",
            "sortWeight",
        ]:
            rctf_challenge[common_field] = challenge.config[common_field]

        challenge.context["instancer"] = "{instancer}"
        description = challenge.render_description()

        # Convert `{instancer}` to just {instancer}
        # Used so if `{{nc}}` is in the description, it becomes just {instancer} instead of `{instancer}`
        # after processing by both the instancer backend and here
        rctf_challenge["description"] = re.sub(r"` ?\{instancer\} ?`", "{instancer}", description)

        # add tags
        rctf_challenge["tags"] = []
        if "tags" in challenge.config:
            rctf_challenge["tags"] = challenge.config["tags"].copy()

        if challenge.config["event"] != "":
            rctf_challenge["tags"].append(challenge.config["event"])

        if "value" in challenge.config:
            # Static value
            rctf_challenge["points"] = {
                "min": challenge.config["value"],
                "max": challenge.config["value"],
            }
        else:
            # No value = dynamically scored
            rctf_challenge["points"] = {
                "min": self._options["scoring"]["minPoints"],
                "max": self._options["scoring"]["maxPoints"],
            }

        am_ctx = challenge.get_asset_manager_context()
        file_hashes: Dict[str, str] = dict()
        for filename in am_ctx.ls():
            h = sha256()
            with am_ctx.get(filename).open("rb") as fd:
                for chunk in iter(lambda: fd.read(5245288), b""):
                    h.update(chunk)
            file_hashes[filename] = h.hexdigest()
        file_urls: Dict[str, str] = {
            f: u
            for f, u in self._admin.get_url_for_files_v1(file_hashes).items()
            if u is not None
        }
        deep_merge(
            file_urls,
            self._admin.create_upload_v1(
                {
                    name: am_ctx.get(name).read_bytes()
                    for name in am_ctx.ls()
                    if name not in file_urls
                }
            ),
        )
        rctf_challenge["files"] = [
            {"name": name, "url": url} for name, url in file_urls.items()
        ]

        self._admin.put_challenge_v1(chall_id, rctf_challenge)

        # The v1 API has no instancer or admin bot fields, so both go through the
        # v2 API. Absent key = leave what rCTF has alone; null = remove it.
        if "instancerConfig" in challenge.config:
            self.commit_instancer_config_v2(challenge)

        if "adminBot" in challenge.config:
            code = self.get_admin_bot_code(challenge)
            self._admin.put_challenge_admin_bot_v2(chall_id, code)

    def commit_instancer_config_v2(self, challenge: rcds.Challenge) -> None:
        chall_id = challenge.config["id"]
        if challenge.config["instancerConfig"] is None:
            self._admin.put_challenge_instancer_config_v2(chall_id, None)
            return
        if challenge.extra_build_images is None and has_image_references(challenge):
            # --no-docker: the images may not have been built or pushed
            print(
                f"{chall_id}: not uploading instancerConfig, since it uses rcdsImage"
                " and containers weren't built"
            )
            return
        self._admin.put_challenge_instancer_config_v2(
            chall_id, build_rctf_v2_instancer_config(challenge)
        )


class BackendsInfo(rcds.backend.BackendsInfo):
    HAS_SCOREBOARD = True

    def get_scoreboard(
        self, project: rcds.Project, options: Dict[str, Any]
    ) -> ScoreboardBackend:
        return ScoreboardBackend(project, options)


def get_info() -> BackendsInfo:
    return BackendsInfo()
