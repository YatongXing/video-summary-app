"""Provider-expiring DashScope temporary OSS uploads for audio via httpx."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import logging
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree

import httpx

from app.ai.contracts import AdapterError

logger = logging.getLogger(__name__)
UPLOAD_SECONDS = 300
POLICY_FIELDS = {
    "OSSAccessKeyId": "oss_access_key_id",
    "policy": "policy",
    "Signature": "signature",
    "x-oss-object-acl": "x_oss_object_acl",
    "x-oss-forbid-overwrite": "x_oss_forbid_overwrite",
}


def _upload_policy(reply: dict):
    try:
        data = reply["data"]
        host = urlsplit(data["upload_host"])
        if (
            host.scheme != "https"
            or not re.fullmatch(r"dashscope-file(?:-[a-z0-9-]+)?\.oss-cn-[a-z0-9-]+\.aliyuncs\.com", host.netloc)
            or host.path not in ("", "/")
            or host.query
            or host.fragment
        ):
            raise ValueError
        directory = data["upload_dir"]
        if not re.fullmatch(r"dashscope-instant(?:/[A-Za-z0-9_-]+)+", directory):
            raise ValueError
        fields = {name: data[source] for name, source in POLICY_FIELDS.items()}
        if (
            any(not isinstance(v, str) or not re.fullmatch(r"[!-~]{1,16384}", v) for v in fields.values())
            or fields["x-oss-object-acl"] != "private"
            or fields["x-oss-forbid-overwrite"] != "true"
        ):
            raise ValueError
        limit, seconds = data["max_file_size_mb"], data["expire_in_seconds"]
        if type(limit) is not int or limit <= 0 or type(seconds) is not int or seconds <= 0:
            raise ValueError
        policy = json.loads(base64.b64decode(fields["policy"], validate=True))
        expires = datetime.fromisoformat(policy["expiration"].replace("Z", "+00:00"))
        if expires.tzinfo is None:
            raise ValueError
        (minimum, maximum), = [c[1:] for c in policy["conditions"] if isinstance(c, list) and c[:1] == ["content-length-range"]]
        if type(minimum) is not int or type(maximum) is not int or not 0 <= minimum < maximum:
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
        raise AdapterError("invalid_response") from None
    return f"https://{host.netloc}/", directory, fields, seconds, expires, minimum, maximum, limit * 1024**2


def _policy_expired(response: httpx.Response) -> bool:
    if response.status_code not in (400, 403):
        return False
    try:
        error = ElementTree.fromstring(response.content[:4096])
    except ElementTree.ParseError:
        return False
    return error.findtext("Message", "").strip() == "Invalid according to Policy: Policy expired."


def upload_audio(path, get_policy, checkpoint, *, upload_seconds: float = UPLOAD_SECONDS) -> str:
    deadline = time.monotonic() + upload_seconds

    def check():
        if checkpoint is not None and checkpoint() is False:
            raise AdapterError("cancelled")
        if time.monotonic() >= deadline:
            raise AdapterError("timeout")

    size = path.stat().st_size
    for attempt in range(2):
        check()
        issued = time.monotonic()
        upload_url, directory, fields, seconds, expires, minimum, maximum, file_limit = _upload_policy(get_policy(check))
        policy_deadline = min(issued + seconds, time.monotonic() + (expires - datetime.now(timezone.utc)).total_seconds()) - 2
        check()
        if time.monotonic() >= policy_deadline:
            continue
        if not 0 < size <= file_limit or size > maximum:
            raise AdapterError("evidence_budget")

        key = f"{directory}/{uuid4().hex}.m4a"
        form_data = {**fields, "key": key, "success_action_status": "200"}
        remaining = max(1.0, policy_deadline - time.monotonic())
        timeout = httpx.Timeout(min(remaining, 120.0), connect=min(remaining, 15.0))
        try:
            with path.open("rb") as media:
                with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                    response = client.post(
                        upload_url,
                        data=form_data,
                        files={"file": ("audio.m4a", media, "audio/mp4")},
                    )
            if response.status_code in (200, 201, 204):
                check()
                return "oss://" + key
            if _policy_expired(response):
                continue
            if response.status_code == 429:
                raise AdapterError("rate_limit")
            if response.status_code in (408, 504):
                raise AdapterError("timeout")
            raise AdapterError("unavailable")
        except AdapterError:
            raise
        except httpx.TimeoutException:
            if attempt == 0 and time.monotonic() < deadline:
                logger.warning("Retrying temporary audio upload after timeout")
                continue
            raise AdapterError("timeout") from None
        except httpx.HTTPError as error:
            if attempt == 0 and time.monotonic() < deadline:
                logger.warning("Retrying temporary audio upload after transient error: %s", type(error).__name__)
                continue
            raise AdapterError("unavailable") from None
    raise AdapterError("timeout")
