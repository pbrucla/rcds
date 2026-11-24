from base64 import b64encode
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urljoin

import requests
from requests_toolbelt.sessions import BaseUrlSession  # type: ignore


class RCTFAdminV1:

    session: requests.Session
    # rCTF v2 admin API, used for fields the v1 API cannot carry (admin bot)
    session_v2: requests.Session

    def __init__(self, endpoint: str, login_token: Optional[str]):
        self.session = BaseUrlSession(urljoin(endpoint, "api/v1/admin/"))
        self.session_v2 = BaseUrlSession(urljoin(endpoint, "api/v2/admin/"))

        if login_token is not None:
            login_resp = requests.post(
                urljoin(endpoint, "api/v1/auth/login"), json={"teamToken": login_token}
            ).json()
            if login_resp["kind"] == "goodLogin":
                auth_token = login_resp["data"]["authToken"]
                self.session.headers["Authorization"] = f"Bearer {auth_token}"
                self.session_v2.headers["Authorization"] = f"Bearer {auth_token}"
            else:
                raise ValueError(
                    f"Invalid login_token provided (reason: {login_resp['kind']})"
                )

    @staticmethod
    def assertResponseKind(response: Any, *kinds: str) -> None:
        if response["kind"] not in kinds:
            raise RuntimeError(f"Server error: {response['kind']}")

    def list_challenges(self) -> List[Dict[str, Any]]:
        r = self.session.get("challs").json()
        # rCTF v1 returns goodChallenges; rCTF v2's v1-compat route returns goodAdminChallenges
        self.assertResponseKind(r, "goodChallenges", "goodAdminChallenges")
        return r["data"]

    def put_challenge(self, chall_id: str, data: Dict[str, Any]) -> None:
        r = self.session.put("challs/" + quote(chall_id), json={"data": data}).json()
        self.assertResponseKind(r, "goodChallengeUpdate")

    def put_challenge_admin_bot(self, chall_id: str, code: Optional[str]) -> None:
        """
        Set (or with code=None, remove) a challenge's admin bot handler.
        Requires rCTF v2; rCTF validates the handler with the admin bot worker.
        """
        admin_bot_config = None if code is None else {"code": code}
        resp = self.session_v2.put(
            "challs/" + quote(chall_id),
            json={"data": {"adminBotConfig": admin_bot_config}},
        )
        try:
            r = resp.json()
        except ValueError:
            raise RuntimeError(
                f"{chall_id}: admin bot upload failed (HTTP {resp.status_code});"
                " adminBot requires rCTF v2"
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

    def delete_challenge(self, chall_id: str) -> None:
        r = self.session.delete("challs/" + quote(chall_id)).json()
        self.assertResponseKind(r, "goodChallengeDelete")

    def create_upload(self, uploads: Dict[str, bytes]) -> Dict[str, str]:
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
        r = self.session.post("upload", json={"files": payload}).json()
        self.assertResponseKind(r, "goodFilesUpload")
        return {f["name"]: f["url"] for f in r["data"]}

    def get_url_for_files(self, files: Dict[str, str]) -> Dict[str, Optional[str]]:
        """
        :param files: files to get {name: sha256}
        :return: urls {name: url}
        """
        payload = [{"name": name, "sha256": sha256} for name, sha256 in files.items()]
        r = self.session.post("upload/query", json={"uploads": payload}).json()
        self.assertResponseKind(r, "goodUploadsQuery")
        return {f["name"]: f["url"] for f in r["data"]}
