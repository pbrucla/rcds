"""
Sync the rCTF v2 admin bot environment variables set in challenges'
``adminBot.environment`` into a Kubernetes Secret that the admin bot worker
loads with ``envFrom``.
"""

import hashlib
import json
from typing import Any, Dict, Iterable, Optional, Tuple

import rcds

ENV_HASH_ANNOTATION = "rcds.redpwn.net/admin-bot-env-hash"


def collect_rctf_v2_admin_bot_environment(
    challenges: Iterable[rcds.Challenge],
) -> Dict[str, str]:
    """
    Merge the ``adminBot.environment`` of every visible challenge. Raises if
    two challenges set the same variable to different values.
    """
    merged: Dict[str, Tuple[str, str]] = dict()  # name -> (value, chall id)
    for challenge in challenges:
        if not challenge.config["visible"]:
            continue
        admin_bot = challenge.config.get("adminBot")
        if not isinstance(admin_bot, dict):
            continue
        chall_id = challenge.config["id"]
        for name, value in admin_bot.get("environment", dict()).items():
            if name in merged and merged[name][0] != value:
                raise ValueError(
                    f"{chall_id}: `adminBot.environment.{name}` conflicts with"
                    f" the value set by challenge {merged[name][1]}"
                )
            merged.setdefault(name, (value, chall_id))
    return {name: value for name, (value, _) in merged.items()}


def missing_option_error(env: Dict[str, str]) -> ValueError:
    return ValueError(
        "`adminBot.environment` sets "
        + ", ".join(sorted(env))
        + " but the k8s backend's `rctfAdminBotEnvironment` option is not set"
    )


class RCTFV2AdminBotEnvSync:
    _options: Dict[str, Any]
    _core: Optional[Any]
    _apps: Optional[Any]

    def __init__(self, options: Dict[str, Any]):
        """
        :param options: the k8s backend's ``rctfAdminBotEnvironment`` options
        """
        self._options = options
        self._core = None
        self._apps = None

    def _clients(self) -> Tuple[Any, Any]:
        if self._core is None or self._apps is None:
            from kubernetes import client  # type: ignore

            # the k8s backend has already loaded the kubeconfig (and kubeContext)
            self._core = client.CoreV1Api()
            self._apps = client.AppsV1Api()
        return self._core, self._apps

    def sync(self, env: Dict[str, str], partial: bool) -> None:
        """
        Write ``env`` to the Secret, then restart the worker Deployment (if
        configured) when the Secret's contents changed.

        A full deploy replaces the Secret's contents, removing variables no
        challenge sets any more. A partial deploy only adds or updates the
        given variables, leaving those of challenges not being deployed alone.
        """
        from kubernetes.client.exceptions import ApiException  # type: ignore

        if partial and not env:
            return

        core, apps = self._clients()
        namespace = self._options["namespace"]
        name = self._options["secret"]
        metadata = {
            "name": name,
            "namespace": namespace,
            "labels": {"app.kubernetes.io/managed-by": "rcds"},
        }
        manifest = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": metadata,
            "type": "Opaque",
            "stringData": env,
        }

        try:
            core.read_namespaced_secret(name, namespace)
            exists = True
        except ApiException as e:
            if e.status != 404:
                raise
            exists = False

        # variable names only: the values are secret
        names = ", ".join(sorted(env)) or "(none)"
        if not exists:
            print(f"CREATE Secret {namespace}/{name}: {names}")
            secret = core.create_namespaced_secret(namespace, manifest)
        elif partial:
            print(f"PATCH Secret {namespace}/{name}: {names}")
            secret = core.patch_namespaced_secret(
                name, namespace, {"metadata": metadata, "stringData": env}
            )
        else:
            print(f"REPLACE Secret {namespace}/{name}: {names}")
            secret = core.replace_namespaced_secret(name, namespace, manifest)

        deployment_name = self._options.get("deployment", None)
        if deployment_name is not None:
            self._restart_if_changed(
                apps, namespace, deployment_name, secret_hash(secret.data)
            )

    @staticmethod
    def _restart_if_changed(
        apps: Any, namespace: str, deployment_name: str, env_hash: str
    ) -> None:
        # the worker only reads its environment at startup; changing a pod
        # template annotation makes Kubernetes roll out new pods
        deployment = apps.read_namespaced_deployment(deployment_name, namespace)
        template_metadata = deployment.spec.template.metadata
        annotations = (
            template_metadata.annotations if template_metadata is not None else None
        ) or {}
        if annotations.get(ENV_HASH_ANNOTATION) == env_hash:
            return
        print(f"PATCH Deployment {namespace}/{deployment_name} (restart worker)")
        apps.patch_namespaced_deployment(
            deployment_name,
            namespace,
            {
                "spec": {
                    "template": {
                        "metadata": {"annotations": {ENV_HASH_ANNOTATION: env_hash}}
                    }
                }
            },
        )


def secret_hash(data: Optional[Dict[str, str]]) -> str:
    return hashlib.sha256(
        json.dumps(data or {}, sort_keys=True).encode("utf-8")
    ).hexdigest()
