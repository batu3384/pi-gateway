"""Local NetAlertX 26.8.5 adapter. Requires a separately authorized caller."""

from dataclasses import dataclass
from enum import Enum
from http.client import HTTPConnection, HTTPException
import json
import re
from threading import Lock
from typing import Callable
from uuid import UUID

from netalert_inventory import clean_name, unicast_mac


RESPONSE_LIMIT = 256 * 1024


class APIError(RuntimeError):
    """A sanitized upstream failure; never includes a request or response body."""


class ChangeConflict(RuntimeError):
    """The preview no longer matches the current device; no write was issued."""


class Outcome(Enum):
    VERIFIED = "verified"
    OBSERVED = "observed_without_acknowledgement"
    REJECTED = "rejected"
    MISMATCH = "readback_mismatch"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Device:
    mac: str
    guid: UUID
    name: str
    name_source: str | None
    archived: bool


def _unique_fields(items):
    fields = {}
    for key, value in items:
        if key in fields:
            raise ValueError("duplicate JSON field")
        fields[key] = value
    return fields


class NetAlertXControl:
    """Only the local API; the caller must hold the Pi-owned token and operation authorization."""

    def __init__(self, token: str, port: int = 20214):
        if (type(port) is not int or not 1 <= port <= 65535
                or not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token)):
            raise ValueError("invalid local API configuration")
        self._port = port
        self._token = token
        self._write_lock = Lock()

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        connection = HTTPConnection("127.0.0.1", self._port, timeout=2)
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._token}"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=None if payload is None else json.dumps(payload), headers=headers)
            with connection.getresponse() as response:
                if response.status == 404:
                    raise APIError("not_found")
                if response.status in (401, 403):
                    raise APIError("forbidden")
                if method == "POST" and response.status in (400, 422):
                    raise APIError("rejected")
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise APIError("unexpected_response")
                body = response.read(RESPONSE_LIMIT + 1)
                if len(body) > RESPONSE_LIMIT:
                    raise APIError("response_too_large")
            decoded = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
            if not isinstance(decoded, dict):
                raise APIError("invalid_response")
            return decoded
        except (OSError, HTTPException, ValueError, RecursionError):
            raise APIError("unreadable_response") from None
        finally:
            connection.close()

    def read(self, mac: str) -> Device:
        key = unicast_mac(mac)
        if not key:
            raise ValueError("invalid device MAC")
        item = self._request("GET", f"/device/{key}")
        name = item.get("devName")
        source = item.get("devNameSource")
        archive = item.get("devIsArchived")
        try:
            guid = UUID(item.get("devGUID", ""))
        except (ValueError, TypeError, AttributeError):
            raise APIError("unverified_device") from None
        if (guid.int == 0 or unicast_mac(item.get("devMac")) != key or not isinstance(name, str)
                or (source is not None and not isinstance(source, str)) or type(archive) is not int or archive not in (0, 1)):
            raise APIError("unverified_device")
        return Device(key, guid, name, source, bool(archive))

    def rename(self, before: Device, alias: str, *, before_write: Callable[[], None] | None = None) -> Outcome:
        name = clean_name(alias)
        if not name or name == before.name:
            raise ValueError("invalid or unchanged alias")
        return self._change(before, name=name, before_write=before_write)

    def set_archived(self, before: Device, archived: bool, *, before_write: Callable[[], None] | None = None) -> Outcome:
        if type(archived) is not bool or archived == before.archived:
            raise ValueError("invalid or unchanged archive state")
        return self._change(before, archived=archived, before_write=before_write)

    def _change(self, before: Device, *, name: str | None = None, archived: bool | None = None,
                before_write: Callable[[], None] | None = None) -> Outcome:
        with self._write_lock:
            try:
                current = self.read(before.mac)
            except APIError as error:
                if str(error) == "not_found":
                    raise ChangeConflict("device_no_longer_exists") from None
                raise
            if current != before:
                raise ChangeConflict("device_changed")

            path = f"/device/{current.mac}"
            if name is not None:
                path += "/set-alias"
                payload = {"alias": name}
            else:
                path += "/update-column"
                payload = {"columnName": "devIsArchived", "columnValue": 1 if archived else 0}

            if before_write is not None:
                before_write()
            # A lost acknowledgement can mean the write already committed; never send a second POST here.
            try:
                success = self._request("POST", path, payload).get("success")
                if success is False:
                    return Outcome.REJECTED
                acknowledged = success is True
            except APIError as error:
                if str(error) in ("forbidden", "not_found", "rejected"):
                    return Outcome.REJECTED
                acknowledged = False

            try:
                after = self.read(current.mac)
            except APIError:
                return Outcome.UNKNOWN
            if after.guid != current.guid:
                return Outcome.UNKNOWN
            matches = (after.name_source == current.name_source
                       and after.name == (current.name if name is None else name)
                       and after.archived == (current.archived if archived is None else archived))
            if matches:
                return Outcome.VERIFIED if acknowledged else Outcome.OBSERVED
            return Outcome.MISMATCH if acknowledged else Outcome.UNKNOWN
