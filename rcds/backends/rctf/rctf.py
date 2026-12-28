from base64 import b64encode
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urljoin

import requests
from requests_toolbelt.sessions import BaseUrlSession  # type: ignore


def send(
    session: requests.Session, method: str, path: str, action: str, **kwargs: Any
) -> Any:
    """
    Send a request and return its JSON body. Raises with `action`, the HTTP
    status and the start of the body if the connection fails or the reply isn't
    JSON (such as an HTML error page from a proxy in front of rCTF).
    """
    try:
        resp = session.request(method, path, **kwargs)
    except requests.RequestException as e:
        raise RuntimeError(f"{action} failed: {e}") from e
    try:
        return resp.json()
    except ValueError:
        status = f"HTTP {resp.status_code} {resp.reason or ''}".strip()
        body = " ".join(resp.text[:300].split())
        raise RuntimeError(
            f"{action} failed: {status}, and the response isn't JSON"
            + (f": {body}" if body else " (empty body)")
        ) from None


class RCTFAdmin:

    session_v1: requests.Session
    session_v2: requests.Session

    def __init__(self, endpoint: str, login_token: Optional[str]):
        self.session_v1 = BaseUrlSession(urljoin(endpoint, "api/v1/admin/"))
        self.session_v2 = BaseUrlSession(urljoin(endpoint, "api/v2/admin/"))

        if login_token is not None:
            login_resp = send(
                requests.Session(),
                "POST",
                urljoin(endpoint, "api/v1/auth/login"),
                "rCTF login",
                json={"teamToken": login_token},
            )
            if login_resp["kind"] == "goodLogin":
                auth_token = login_resp["data"]["authToken"]
                self.session_v1.headers["Authorization"] = f"Bearer {auth_token}"
                self.session_v2.headers["Authorization"] = f"Bearer {auth_token}"
            else:
                raise ValueError(
                    f"Invalid login_token provided (reason: {login_resp['kind']})"
                )

    @staticmethod
    def assertResponseKind(response: Any, *kinds: str) -> None:
        if response["kind"] not in kinds:
            raise RuntimeError(f"Server error: {response['kind']}")

    def list_challenges_v1(self) -> List[Dict[str, Any]]:
        r = send(self.session_v1, "GET", "challs", "listing rCTF challenges")
        # rCTF v1 returns goodChallenges; rCTF v2's v1-compat route returns goodAdminChallenges
        self.assertResponseKind(r, "goodChallenges", "goodAdminChallenges")
        return r["data"]

    def put_challenge_v1(self, chall_id: str, data: Dict[str, Any]) -> None:
        r = send(
            self.session_v1,
            "PUT",
            "challs/" + quote(chall_id),
            f"{chall_id}: uploading challenge",
            json={"data": data},
        )
        self.assertResponseKind(r, "goodChallengeUpdate")

    def put_challenge_admin_bot_v2(self, chall_id: str, code: Optional[str]) -> None:
        """
        Set (or with code=None, remove) a challenge's admin bot handler.
        Requires rCTF v2; rCTF validates the handler with the admin bot worker.
        """
        admin_bot_config = None if code is None else {"code": code}
        r = send(
            self.session_v2,
            "PUT",
            "challs/" + quote(chall_id),
            f"{chall_id}: admin bot upload (adminBot requires rCTF v2)",
            json={"data": {"adminBotConfig": admin_bot_config}},
        )
        if r.get("kind") == "badAdminBotConfig":
            raise RuntimeError(
                f"{chall_id}: rCTF rejected the admin bot handler:"
                f" {r['data']['error']}"
            )
        if r.get("kind") == "badEndpoint":
            raise RuntimeError(
                f"{chall_id}: admin bot upload failed; adminBot requires rCTF v2"
            )
        self.assertResponseKind(r, "goodChallengeUpdateV2")

    def put_challenge_instancer_config_v2(
        self, chall_id: str, instancer_config: Optional[Dict[str, Any]]
    ) -> None:
        """
        Set (or with instancer_config=None, remove) a challenge's instancer config.
        Requires rCTF v2. rCTF keeps the old value of any top-level field that is
        missing here, so always pass every field, including ones left at their
        default.
        """
        r = send(
            self.session_v2,
            "PUT",
            "challs/" + quote(chall_id),
            f"{chall_id}: instancer config upload (instancerConfig requires rCTF v2)",
            json={"data": {"instancerConfig": instancer_config}},
        )
        if r.get("kind") == "badInstancerConfig":
            raise RuntimeError(
                f"{chall_id}: rCTF rejected the instancer config: {r['data']['error']}"
            )
        if r.get("kind") == "badEndpoint":
            raise RuntimeError(
                f"{chall_id}: instancer config upload failed; instancerConfig"
                " requires rCTF v2"
            )
        self.assertResponseKind(r, "goodChallengeUpdateV2")

    def delete_challenge_v1(self, chall_id: str) -> None:
        r = send(
            self.session_v1,
            "DELETE",
            "challs/" + quote(chall_id),
            f"{chall_id}: deleting challenge",
        )
        self.assertResponseKind(r, "goodChallengeDelete")

    def create_upload_v1(self, uploads: Dict[str, bytes]) -> Dict[str, str]:
        """
        :param uploads: uploads {name: data}
        :return: urls {name: url}
        """
        if len(uploads) == 0:
            return {}
        payload = [
            {"name": name, "data": "data:;base64," + b64encode(data).decode()}
            for name, data in uploads.items()
        ]
        size_mb = sum(len(data) for data in uploads.values()) / 1e6
        r = send(
            self.session_v1,
            "POST",
            "upload",
            f"uploading {', '.join(uploads)} ({size_mb:.1f} MB)",
            json={"files": payload},
        )
        self.assertResponseKind(r, "goodFilesUpload")
        return {f["name"]: f["url"] for f in r["data"]}

    def get_url_for_files_v1(self, files: Dict[str, str]) -> Dict[str, Optional[str]]:
        """
        :param files: files to get {name: sha256}
        :return: urls {name: url}
        """
        payload = [{"name": name, "sha256": sha256} for name, sha256 in files.items()]
        r = send(
            self.session_v1,
            "POST",
            "upload/query",
            "looking up uploaded files",
            json={"uploads": payload},
        )
        self.assertResponseKind(r, "goodUploadsQuery")
        return {f["name"]: f["url"] for f in r["data"]}
