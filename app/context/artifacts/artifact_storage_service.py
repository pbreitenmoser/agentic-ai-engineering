"""Artifact service on Google Cloud Storage, based on ADK's ``GcsArtifactService``.

Artifacts live in one of two places in the bucket ``GOOGLE_CLOUD_STORAGE_BUCKET``:

* session files  ``{app}/{user}/{session_id}/{filename}/{version}``
                 Working files of one chat session; a new session starts without them.
* saved files    ``{app}/{user}/user/user:{filename}/{version}``
                 Kept across sessions. ADK selects this place by the prefix ``user:``.

Saving a file under an existing name adds a new version; loading returns the latest one.
"""

import asyncio
import unicodedata
from urllib.parse import urlencode

from google.adk.artifacts import GcsArtifactService
from google.adk.artifacts.artifact_util import validate_path_segment

SAVED_PREFIX = "user:"


def strip_accents(text: str) -> str:
    """Return *text* without diacritics, e.g. "Säntis" -> "Santis"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def download_url(agent_id: str, filename: str, *, saved: bool = False) -> str:
    """Return the app's download link of a session file or a saved file."""
    params = {"agent_id": agent_id, "filename": filename, **({"saved": "true"} if saved else {})}
    return f"/api/v1/artifacts/download?{urlencode(params)}"


class ArtifactStorageService(GcsArtifactService):
    """``GcsArtifactService`` that keeps session files and saved files apart."""

    async def list_session_files(self, *, app_name: str, user_id: str, session_id: str) -> list[dict]:
        """Return the files of one session (without the saved files), newest first."""
        return await asyncio.to_thread(self._list_files, app_name, user_id, session_id)

    async def list_saved_files(self, *, app_name: str, user_id: str) -> list[dict]:
        """Return the files saved across sessions, newest first."""
        files = await asyncio.to_thread(self._list_files, app_name, user_id, "user")
        return [{**f, "filename": f["filename"].removeprefix(SAVED_PREFIX)} for f in files]

    async def save_session_file(
        self, *, app_name: str, user_id: str, session_id: str, filename: str
    ) -> int:
        """Copy the latest version of a session file to the saved files.

        Raises:
            FileNotFoundError: If the session has no such file.
        """
        scope = {"app_name": app_name, "user_id": user_id, "session_id": session_id}
        part = await self.load_artifact(**scope, filename=filename)
        if part is None:
            raise FileNotFoundError(f"The session has no file named '{filename}'.")
        return await self.save_artifact(**scope, filename=SAVED_PREFIX + filename, artifact=part)

    async def delete_saved_file(self, *, app_name: str, user_id: str, filename: str) -> None:
        """Delete a saved file with all its versions. Session files are not affected.

        Raises:
            FileNotFoundError: If there is no such saved file.
        """
        saved = {"app_name": app_name, "user_id": user_id, "filename": SAVED_PREFIX + filename}
        if not await self.list_versions(**saved):
            raise FileNotFoundError(f"There is no saved file named '{filename}'.")
        await self.delete_artifact(**saved)

    def _list_files(self, app_name: str, user_id: str, folder: str) -> list[dict]:
        for value, name in ((app_name, "app_name"), (user_id, "user_id"), (folder, "folder")):
            validate_path_segment(value, name)
        prefix = f"{app_name}/{user_id}/{folder}/"
        latest: dict[str, dict] = {}
        for blob in self.storage_client.list_blobs(self.bucket, prefix=prefix):
            filename, _, version = blob.name[len(prefix):].rpartition("/")
            if not filename or not version.isdigit():
                continue
            if filename not in latest or int(version) > latest[filename]["version"]:
                latest[filename] = {
                    "filename": filename,
                    "version": int(version),
                    "size_bytes": blob.size,
                    "created_at": blob.time_created.isoformat(),
                }
        return sorted(latest.values(), key=lambda f: f["created_at"], reverse=True)
