import itertools
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from jinja2 import Environment, Template
from kubernetes import config  # type: ignore

import rcds
import rcds.backend
from rcds.util import load_any
from rcds.util.jsonschema import DefaultValidatingDraft7Validator

from .jinja import jinja_env
from .manifests import AnyManifest, ensure_seccomp_profiles, sync_manifests
from .rctf_v2_admin_bot_env import (
    RCTFV2AdminBotEnvSync,
    collect_rctf_v2_admin_bot_environment,
    missing_option_error,
)

options_schema_validator = DefaultValidatingDraft7Validator(
    schema=load_any(Path(__file__).parent / "options.schema.yaml")
)


class ContainerBackend(rcds.backend.BackendContainerRuntime):
    _project: rcds.Project
    _options: Dict[str, Any]
    _namespace_template: Template
    _jinja_env: Environment
    _seccomp_profile_root: Path
    _rctf_v2_admin_bot_env_sync: Optional[RCTFV2AdminBotEnvSync]

    def __init__(self, project: rcds.Project, options: Dict[str, Any]):
        self._project = project
        self._options = options

        # FIXME: validate options better
        if not options_schema_validator.is_valid(self._options):
            raise ValueError("Invalid options")

        self._namespace_template = Template(self._options["namespaceTemplate"])
        self._jinja_env = jinja_env.overlay()
        self._jinja_env.globals["options"] = self._options

        config.load_kube_config(context=self._options.get("kubeContext", None))
        
        self._seccomp_profile_root = self._project.root / ".rcds" / "seccompProfiles"

        self._rctf_v2_admin_bot_env_sync = (
            RCTFV2AdminBotEnvSync(self._options["rctfAdminBotEnvironment"])
            if "rctfAdminBotEnvironment" in self._options
            else None
        )

    @property
    def has_rctf_v2_admin_bot_environment(self) -> bool:
        return self._rctf_v2_admin_bot_env_sync is not None

    def sync_rctf_v2_admin_bot_environment(
        self, dry_run: bool = False, partial: bool = False
    ) -> None:
        """
        Write every visible challenge's `adminBot.environment` to the Secret set
        by the `rctfAdminBotEnvironment` option. This covers all challenges, not
        only those deployed by this backend, so `rcds deploy` calls it even when
        this backend has no challenges to commit.
        """
        env = collect_rctf_v2_admin_bot_environment(self._project.challenges.values())
        if self._rctf_v2_admin_bot_env_sync is None:
            if env:
                raise missing_option_error(env)
            return
        if dry_run:
            names = ", ".join(sorted(env)) or "(none)"
            print(f"Dry run: not writing rCTF admin bot environment: {names}")
            return
        self._rctf_v2_admin_bot_env_sync.sync(env, partial=partial)

    def patch_challenge_schema(self, schema: Dict[str, Any]):
        schema["properties"]["containers"]["additionalProperties"]["properties"][
            "k8s"
        ] = {
            "type": "object",
            "properties": {
                "deployment": {
                    "type": "object",
                    "properties": {
                        "annotations": {
                            "type": "object",
                            "additionalProperties": {
                                "type": "string",
                            },
                        },
                    },
                },
            },
        }

    def _should_handle_challenge(self, challenge: rcds.Challenge) -> bool:
        """Check if this backend should handle the given challenge."""
        return self._project.get_backend_name_for_challenge(challenge) == "k8s"

    def commit(self, dry_run: bool = False, partial: bool = False) -> bool:
        deployed_challs = list(filter(
            lambda c: c.config["deployed"] and self._should_handle_challenge(c),
            self._project.challenges.values(),
        ))
        seccomp_profiles = [
            p
            for chall in deployed_challs
            for p in self.collect_seccomp_rule_paths(chall)
        ]
        # TODO: auto assignment of expose params
        # Before any other change, so a conflict or missing option stops the
        # deploy before anything in the cluster is touched
        self.sync_rctf_v2_admin_bot_environment(dry_run=dry_run, partial=partial)
        manifests = list(
            itertools.chain.from_iterable(
                map(
                    lambda chall: self.gen_manifests_for_challenge(chall),
                    deployed_challs,
                )
            )
        )
        if not dry_run:
            ensure_seccomp_profiles(seccomp_profiles, self._seccomp_profile_root)
            sync_manifests(manifests, partial=partial)
        return True

    def get_namespace_for_challenge(self, challenge: rcds.Challenge) -> str:
        return self._namespace_template.render({"challenge": challenge.config})

    def gen_manifests_for_challenge(
        self, challenge: rcds.Challenge
    ) -> List[AnyManifest]:
        if "containers" not in challenge.config:
            return []

        manifests: List[Dict[str, Any]] = []

        def render_and_append(env: Environment, template: str) -> None:
            nonlocal manifests
            manifest = env.get_template(template).render().strip()
            manifests += filter(lambda x: x is not None, yaml.safe_load_all(manifest))

        challenge_env: Environment = self._jinja_env.overlay()
        challenge_env.globals["challenge"] = challenge.config
        challenge_env.globals["namespace"] = self.get_namespace_for_challenge(challenge)

        render_and_append(challenge_env, "namespace.yaml")
        render_and_append(challenge_env, "network-policy.yaml")

        for container_name, container_config in challenge.config["containers"].items():
            expose_config = challenge.config.get("expose", dict()).get(
                container_name, None
            )

            if expose_config is not None:
                for expose_port in expose_config:
                    if "http" in expose_port:
                        if isinstance(expose_port["http"], str):
                            expose_port["http"] += "." + (
                                self._options.get("httpDomain", self._options["domain"])
                            )
                        else:
                            assert isinstance(expose_port["http"], dict)
                            if "raw" in expose_port["http"]:
                                expose_port["http"] = expose_port["http"]["raw"]
                    if "tcp" in expose_port:
                        expose_port["host"] = self._options["domain"]

            container_env: Environment = challenge_env.overlay()
            container_env.globals["container"] = {
                "name": container_name,
                "config": container_config,
            }
            if expose_config is not None:
                container_env.globals["container"]["expose"] = expose_config

            render_and_append(container_env, "deployment.yaml")
            render_and_append(container_env, "service.yaml")
            render_and_append(container_env, "ingress.yaml")

        return manifests

    def collect_seccomp_rule_paths(self, challenge: rcds.Challenge) -> List[str]:
        if "containers" not in challenge.config:
            return []

        paths = []

        for container_config in challenge.config["containers"].values():
            try:
                profile = container_config["securityContext"]["seccompProfile"]
                if not (self._seccomp_profile_root / profile).exists():
                    raise ValueError(f"Cannot find seccomp profile {profile}")
                paths.append(profile)
            except KeyError:
                pass

        return paths


class BackendsInfo(rcds.backend.BackendsInfo):
    HAS_CONTAINER_RUNTIME = True

    def get_container_runtime(
        self, project: rcds.Project, options: Dict[str, Any]
    ) -> ContainerBackend:
        return ContainerBackend(project, options)


def get_info() -> BackendsInfo:
    return BackendsInfo()
