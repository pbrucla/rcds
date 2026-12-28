from typing import Any, Dict, Iterator

import rcds

IMAGE_KEY = "rcdsImage"

RCTF_V2_INSTANCER_CONFIG_SCHEMA: Dict[str, Any] = {
    # No "default" keywords in here: the default-filling validator would call
    # setdefault() on an explicit `instancerConfig: null`. Defaults are applied by
    # build_rctf_v2_instancer_config instead.
    "type": ["object", "null"],
    "description": (
        "rCTF v2 instancer configuration for this challenge. Set to null to remove"
        " it from rCTF; omit to leave whatever rCTF currently has untouched."
    ),
    "properties": {
        "instancer": {
            "type": "string",
            "description": "Name of the instancer, as configured in rCTF.",
        },
        "challengeIntegrationId": {
            "type": "string",
            "minLength": 1,
            "description": (
                "ID the instancer knows this challenge by. Defaults to the"
                " challenge's id."
            ),
        },
        "timeoutMilliseconds": {
            "type": "integer",
            "minimum": 1,
            "description": "Instance lifetime in milliseconds.",
        },
        "extendable": {
            "type": "boolean",
            "description": (
                "Whether players can extend an instance's lifetime. Defaults to true."
            ),
        },
        "config": {
            "type": "object",
            "description": (
                "Provider-specific config, validated by rCTF. Any"
                " `{rcdsImage: <name>}` object in it is replaced with the full image"
                " tag of that `extraBuilds` entry."
            ),
        },
        "expose": {
            "type": "array",
            "description": "Ports to expose to players. Defaults to none.",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"enum": ["tcp", "tcp-ssl", "http", "https", "raw"]},
                    "hostPrefix": {
                        "type": "string",
                        "pattern": "^[a-z0-9-]+$",
                        "maxLength": 63,
                    },
                    "containerName": {"type": "string"},
                    "containerPort": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 65535,
                    },
                    "shouldDisplay": {
                        "type": "boolean",
                        "description": (
                            "Whether players see this endpoint. Defaults to true."
                        ),
                    },
                    "title": {"type": "string"},
                },
                "required": ["kind", "hostPrefix", "containerName", "containerPort"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["instancer", "timeoutMilliseconds", "config"],
    "additionalProperties": False,
}


def _image_references(value: Any) -> Iterator[Dict[str, Any]]:
    if isinstance(value, dict):
        if IMAGE_KEY in value:
            yield value
        else:
            for v in value.values():
                yield from _image_references(v)
    elif isinstance(value, list):
        for v in value:
            yield from _image_references(v)


def has_image_references(challenge: rcds.Challenge) -> bool:
    instancer_config = challenge.config.get("instancerConfig") or {}
    return any(True for _ in _image_references(instancer_config.get("config")))


def validate_image_references(challenge: rcds.Challenge) -> None:
    """
    Raises ValueError if an `rcdsImage` is malformed or isn't in `extraBuilds`
    """
    instancer_config = challenge.config.get("instancerConfig") or {}
    extra_builds = challenge.config.get("extraBuilds", {})
    for ref in _image_references(instancer_config.get("config")):
        name = ref[IMAGE_KEY]
        if len(ref) != 1 or not isinstance(name, str):
            raise ValueError(
                f"{challenge.config['id']}: `{IMAGE_KEY}` in `instancerConfig` must"
                " be an object's only key, with the name of an `extraBuilds` entry"
                " as its value"
            )
        if name not in extra_builds:
            raise ValueError(
                f"{challenge.config['id']}: `instancerConfig` references image"
                f' "{name}" which is not defined in `extraBuilds`'
            )


def _resolve_images(value: Any, images: Dict[str, str]) -> Any:
    if isinstance(value, dict):
        if IMAGE_KEY in value:
            return images[value[IMAGE_KEY]]
        return {k: _resolve_images(v, images) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_images(v, images) for v in value]
    return value


def build_rctf_v2_instancer_config(challenge: rcds.Challenge) -> Dict[str, Any]:
    """
    Build the config to send to rCTF, with defaults filled in and images resolved.
    Every field is always included, since rCTF would otherwise keep the old value
    of one that was removed from the challenge config.
    """
    instancer_config = challenge.config["instancerConfig"]
    return {
        "challengeIntegrationId": challenge.config["id"],
        "extendable": True,
        **instancer_config,
        "config": _resolve_images(
            instancer_config["config"], challenge.extra_build_images or {}
        ),
        # rCTF hides endpoints that don't set shouldDisplay
        "expose": [
            {"shouldDisplay": True, **expose}
            for expose in instancer_config.get("expose", [])
        ],
    }
