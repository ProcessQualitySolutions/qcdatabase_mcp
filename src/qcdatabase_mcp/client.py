"""Thin HTTP client around the QC Database public API.

Handles the things every tool would otherwise repeat: attaching the bearer
token, refreshing it once on a 401, turning the documented 400/403/404 errors
into clear messages, and following pagination so a tool can just get a full list
back.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any, BinaryIO
from urllib.parse import parse_qs, urlsplit

import httpx

from . import BASE_URL
from .auth import DEFAULT_CALLBACK_PORT, AuthError, ensure_access_token, refresh
from .config import Store


class APIError(RuntimeError):
    """A request reached the server but came back with an error status."""


class InvalidPageError(APIError):
    """The requested page is outside the available range."""


# Ids are f-string-interpolated into request paths throughout the tool layer, and
# some of those ids echo other project members' content (an indirect prompt-
# injection channel). A well-formed API path is a run of url-safe segments; this
# guard rejects anything else (path traversal, an injected query/fragment, or an
# empty segment from a missing id like ``/api/documents//``) before it is sent -
# defense in depth so a crafted id can never re-target the request off the tool
# surface. Query parameters travel via ``params=``, never in the path string.
_SAFE_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")


def _check_api_path(path: str) -> None:
    if not isinstance(path, str) or not path.startswith("/"):
        raise APIError(f"Refused to send a request to a malformed path: {path!r}")
    if any(c in path for c in "?#\\") or " " in path:
        raise APIError(f"Refused a request path with a query, fragment, or space: {path!r}")
    segments = path.split("/")[1:]  # drop the leading empty from the leading '/'
    if segments and segments[-1] == "":
        segments = segments[:-1]  # a single trailing slash is fine
    for seg in segments:
        if seg in ("", ".", "..") or not _SAFE_SEGMENT.fullmatch(seg):
            raise APIError(
                f"Refused an unsafe or empty segment in request path {path!r} "
                "(a required id may be missing or malformed)."
            )


def _sent_token(resp: httpx.Response) -> str:
    """The bearer token the request behind ``resp`` was sent with."""
    return resp.request.headers.get("Authorization", "").removeprefix("Bearer ")


def _rewind_files(files: Any) -> None:
    """Seek every upload file handle back to the start before a retry.

    httpx does not rewind file objects between sends, so a retried multipart
    upload would otherwise transmit zero bytes.
    """
    if not files:
        return
    for item in files:
        value = item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else item
        fileobj = value[1] if isinstance(value, (list, tuple)) and len(value) > 1 else value
        try:
            fileobj.seek(0)
        except (AttributeError, OSError, ValueError):
            pass  # not a seekable stream; nothing we can do


# 2FA sign-offs (qcdatabase.ai docs/signoff_2fa_plan.md): a project can require
# a fresh authenticator code for chosen buy-off actions. The code travels in
# this header so it works for every method and body type (JSON, multipart,
# DELETE). It is sent once and never logged, stored, or echoed in an error.
TOTP_HEADER = "X-TOTP-Code"
_TOTP_SHAPE = re.compile(r"\d{6,8}")

SIGNOFF_2FA_POLICY = (
    "Policy: the code must come from the user's own authenticator app on a device "
    "they hold. Never guess, reuse, or generate a code, and never ask for or store "
    "the authenticator secret."
)


def clean_totp_code(code: str | None) -> str | None:
    """The code as it will be sent, or None when none was given.

    Spaces and dashes a person may type ("123 456") are dropped. Anything that
    is not 6-8 digits is refused locally, so a typo costs no rate-limit attempt
    and no odd value reaches a request header. The message never repeats the
    value."""
    if code is None:
        return None
    text = re.sub(r"[\s-]", "", str(code))
    if not text:
        return None
    if not _TOTP_SHAPE.fullmatch(text):
        raise ValueError(
            "totp_code must be the six-digit code shown in the user's authenticator "
            "app (digits only). Ask the user for the current code. " + SIGNOFF_2FA_POLICY
        )
    return text


def _redact(text: str, secret: str | None) -> str:
    return text.replace(secret, "[redacted]") if secret and text else text


def callback_port() -> int:
    raw = os.environ.get("QCDB_CALLBACK_PORT")
    if not raw:
        return DEFAULT_CALLBACK_PORT
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_CALLBACK_PORT


# Cap on how many pages we will auto-follow, so a huge project can never hang a
# tool call indefinitely. On reaching it, get_all sets `last_truncated` so a
# caller presenting counts can say so instead of understating silently.
_MAX_PAGES = 100


class QCClient:
    """HTTP client for the QC Database API.

    Two credential modes:

    * **stdio / local** (default) - ``store`` holds the on-disk token and this
      client silently refreshes it via the OAuth refresh token.
    * **hosted** - ``access_token`` is the bearer token from the current
      authenticated request. There is no refresh: the token's lifetime is the
      MCP client's problem, so a 401 simply surfaces as "re-authenticate".

    In hosted mode a shared ``http`` connection pool is passed in and this client
    does not own (or close) it.
    """

    def __init__(
        self,
        store: Any = None,
        *,
        access_token: str | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self.store = store if store is not None else Store()
        self.port = callback_port()
        self._access_token = access_token
        # Set by get_all() when it stops at the page cap; callers that present
        # counts (e.g. turnover_report) can check it and flag "at least N".
        self.last_truncated = False
        # Headers of the last response request() received, for the few routes
        # that report extra detail there (e.g. X-Changed-Items on shipper
        # batch receive). Never holds request headers.
        self.last_response_headers: httpx.Headers = httpx.Headers()
        if http is not None:
            self._http = http
            self._owns_http = False
        else:
            self._http = httpx.Client(base_url=BASE_URL, timeout=60.0, follow_redirects=True)
            self._owns_http = True

    # ----- core request --------------------------------------------------
    def _headers(self) -> dict[str, str]:
        if self._access_token is not None:
            return {"Authorization": f"Bearer {self._access_token}"}
        token = ensure_access_token(self.store, self.port)
        return {"Authorization": f"Bearer {token}"}

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        data: dict[str, Any] | None = None,
        files: Any | None = None,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
        totp_code: str | None = None,
    ) -> Any:
        """Make one authenticated request and return parsed JSON (or None).

        ``headers`` adds request headers (e.g. ``Idempotency-Key``) on top of auth.

        ``timeout`` overrides the client default for this call - for endpoints
        that do a lot of work in one round trip (the zipmap ingest builds a
        drawing and all of its map items in a single transaction).

        ``totp_code`` is the user's authenticator code for a 2FA-gated sign-off;
        it is sent as the ``X-TOTP-Code`` header and kept nowhere else.
        """
        _check_api_path(path)
        code = clean_totp_code(totp_code)
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
        step_up = {TOTP_HEADER: code} if code else {}

        def _send() -> httpx.Response:
            return self._http.request(
                method,
                path,
                params=clean_params or None,
                json=json,
                data=data,
                files=files,
                headers={**(headers or {}), **step_up, **self._headers()},
                **extra,
            )

        try:
            resp = _send()
            if resp.status_code == 401 and self._access_token is None:
                # stdio only: the token may have just expired server-side; force
                # one refresh and retry. In hosted mode we cannot refresh someone
                # else's token, so a 401 falls straight through to _handle.
                refresh(self.store, self.port, rejected=_sent_token(resp))
                # The first send read any upload file handles to EOF; rewind them
                # so the retry does not silently upload zero bytes.
                _rewind_files(files)
                resp = _send()
        except httpx.HTTPError as exc:
            # With a code attached, do not chain the httpx error: it holds the
            # request (and so the header) for anything that logs the traceback.
            raise APIError(
                f"Could not reach QC Database: {_redact(str(exc), code)}"
            ) from (None if code else exc)

        self.last_response_headers = resp.headers
        if not code:
            return self._handle(resp)
        try:
            return self._handle(resp)
        except (APIError, AuthError) as exc:
            # Defense in depth: an error body must never carry the code back.
            text = str(exc)
            if code in text:
                clean = type(exc)(_redact(text, code))
                clean.__dict__.update(exc.__dict__)
                raise clean from None
            raise

    def _handle(self, resp: httpx.Response) -> Any:
        if resp.is_success:
            if resp.status_code == 204 or not resp.content:
                return None
            try:
                return resp.json()
            except ValueError:
                return resp.text

        detail = self._detail(resp)
        code = resp.status_code
        missing_scope: str | None = None
        if code == 401:
            if self._access_token is None:
                # stdio: another session may have stored a newer token since.
                self.store.clear_token(if_access_token=_sent_token(resp))
            exc: Exception = AuthError(
                "Your session is no longer valid. Run 'login' again."
            )
        elif code in (403, 429) and self._code(resp) == "signoff_2fa_required":
            exc = APIError(self._signoff_2fa_required(resp))
        elif code == 403 and self._code(resp) == "training_required":
            exc = APIError(self._training_required(resp))
        elif code == 403 and self._missing_scope(resp) is not None:
            scope = self._missing_scope(resp)
            missing_scope = scope
            if scope:
                exc = APIError(
                    f"Access denied (403): missing OAuth scope {scope}. Your sign-in "
                    f"does not include the '{scope}' permission this action needs. "
                    "Reconnecting the connector (or signing in again) and approving "
                    f"the '{scope}' scope will fix this; retrying as-is will not. "
                    f"{detail}".rstrip()
                )
            else:
                exc = APIError(
                    "Access denied (403): your sign-in does not include the permission "
                    "(OAuth scope) this action needs. Reconnecting the connector (or "
                    "signing in again) and approving the requested permissions will "
                    f"fix this. {detail}".rstrip()
                )
        elif code == 403:
            exc = APIError(
                "Access denied (403). You are signed in, but your account is not a "
                "member of this project or lacks the role/permission for this "
                "action (this is not a missing OAuth scope, so reconnecting will "
                f"not help - a project admin has to grant access). {detail}"
            )
        elif code == 404 and detail.strip().removesuffix(".").casefold() == "invalid page":
            exc = InvalidPageError("Invalid page (404).")
        elif code == 404 and not detail:
            exc = APIError("Not found (404). Check that the ID is a valid UUID and the record exists.")
        elif code == 404:
            exc = APIError(
                "Not found (404). That id does not exist inside the organization "
                f"your login is pinned to. {detail}"
            )
        elif code == 400:
            hint = (
                " This usually means an id is wrong or belongs to a different "
                "project or organization."
                if self._mentions_unknown_id(detail) else ""
            )
            exc = APIError(f"The request was rejected (400).{hint} {detail}")
        else:
            exc = APIError(f"QC Database returned an error ({code}). {detail}")
        # Expose the HTTP status so callers can react to specific codes (e.g. a
        # download falling back from the base64 route to the raw export on 413).
        exc.status_code = code  # type: ignore[attr-defined]
        # For a 403 caused by a missing OAuth scope: the scope QC Database named
        # ("" when it named none). None for every other error.
        exc.missing_scope = missing_scope  # type: ignore[attr-defined]
        raise exc

    # Phrases the API uses when a 400 is about an id it can't resolve (DRF's
    # "Invalid pk ... does not exist", bulk-update's "no map item ... on this
    # drawing", cross-project checks). Only then is the "wrong/foreign id" hint
    # useful; for a bad value or a lock it sends agents looking in the wrong place.
    _UNKNOWN_ID_PHRASES = (
        "does not exist", "not found", "invalid pk", "no map item", "no such",
        "different project", "another project", "other project",
        "different organization", "another organization", "belongs to",
        "not in this project", "not part of this project",
    )

    @classmethod
    def _mentions_unknown_id(cls, detail: str) -> bool:
        text = (detail or "").lower()
        return any(p in text for p in cls._UNKNOWN_ID_PHRASES)

    @staticmethod
    def _code(resp: httpx.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            return ""
        return body.get("code", "") if isinstance(body, dict) and isinstance(body.get("code"), str) else ""

    @staticmethod
    def _missing_scope(resp: httpx.Response) -> str | None:
        """For a 403 caused by a token lacking a scope, the scope(s) needed ("" if
        the server didn't say which); None for any other 403."""
        challenge = resp.headers.get("WWW-Authenticate", "")
        if "insufficient_scope" in challenge:
            m = re.search(r'scope="([^"]*)"', challenge)
            return m.group(1) if m else ""
        try:
            body = resp.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        for key in ("required_scope", "required_scopes", "scope"):
            value = body.get(key)
            if isinstance(value, list):
                value = " ".join(str(v) for v in value)
            if isinstance(value, str) and value and (
                key != "scope" or body.get("error") == "insufficient_scope"
            ):
                return value
        text = " ".join(str(body.get(k) or "") for k in ("detail", "error", "error_description"))
        if "insufficient_scope" in text or "grant the scope" in text:
            return ""
        return None

    @staticmethod
    def _training_required(resp: httpx.Response) -> str:
        """A gated action refused for a missing or expired training: name the
        training, the expiry and the link, so the assistant can tell the user
        what to do (QCDATABASE_CHANGES 6a)."""
        body = resp.json()
        lines = [f"Training required (403) [code: training_required]. {body.get('detail') or ''}".rstrip()]
        trainings = body.get("trainings") or ([body["training"]] if body.get("training") else [])
        for t in trainings:
            if not isinstance(t, dict):
                continue
            when = f"expired {str(t['expired_at'])[:10]}" if t.get("expired_at") else "not completed"
            url = str(t.get("play_url") or "")
            if url.startswith("/"):
                url = BASE_URL + url
            lines.append(f"- {t.get('title')} ({when}): take it at {url}")
        lines.append("Tell the user which training to take; don't retry until they have completed it.")
        return "\n".join(lines)

    @staticmethod
    def _signoff_2fa_required(resp: httpx.Response) -> str:
        """A sign-off refused by the project's 2FA requirement: say, by reason,
        what the assistant must ask the user for, then the policy line."""
        body = resp.json()
        reason = str(body.get("reason") or "missing")
        status = resp.status_code
        detail = str(body.get("detail") or "").strip()
        actions = [str(a) for a in (body.get("actions") or []) if a]
        head = f"2FA sign-off required ({status}) [code: signoff_2fa_required, reason: {reason}]."
        if reason == "invalid":
            what = (
                "The authenticator code was not accepted (wrong or expired). Ask the user "
                "for the NEXT code shown in their authenticator app (codes change every 30 "
                "seconds and each can be used once), then call the tool again with it as "
                "totp_code."
            )
        elif reason == "used":
            what = (
                "That authenticator code was already used (a code authorises one request; "
                "signing in may have used the current one). Ask the user for the NEXT code "
                "(codes change every 30 seconds and each can be used once), then call the "
                "tool again with it as totp_code."
            )
        elif reason == "not_enrolled":
            url = str(body.get("enroll_url") or "")
            if url.startswith("/"):
                url = BASE_URL + url
            where = f" at {url}" if url else " (account security settings)"
            what = (
                "The user has no authenticator app set up, so they cannot perform this "
                f"sign-off yet. They must set one up in QC Database{where} first; retrying "
                "will not help until they have."
            )
        elif reason == "authenticator_too_new":
            when = str(body.get("usable_at") or "").strip()
            what = (
                "The user's authenticator was set up or replaced recently and cannot be "
                f"used for sign-offs until {when or 'the waiting period ends'}. A project "
                "administrator can waive the wait. Do not retry before then."
            )
        elif reason == "rate_limited":
            what = (
                "Too many authenticator code attempts. Wait a few minutes, then ask the "
                "user for a fresh code and try once more."
            )
        else:  # "missing" and anything new
            what = (
                "This sign-off requires a new code from the user's authenticator app. Ask "
                "the user for the current six-digit code and call the tool again with it as "
                "totp_code (one code per call; a bulk tool signs a whole batch with one code)."
            )
        lines = [head]
        if detail:
            lines.append(detail)
        lines.append(what)
        if actions:
            lines.append("Sign-offs that need the code:")
            lines.extend(f"- {a}" for a in actions[:20])
            if len(actions) > 20:
                lines.append(f"- ... and {len(actions) - 20} more")
        lines.append(SIGNOFF_2FA_POLICY)
        return "\n".join(lines)

    @staticmethod
    def _detail(resp: httpx.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            # Unmatched UUID routes and proxy errors can return entire web pages.
            # Never pass their markup through to the caller, even if mislabelled.
            media_type = resp.headers.get("content-type", "").partition(";")[0].strip().lower()
            text = resp.text.lstrip("\ufeff \t\r\n")
            if media_type in ("text/html", "application/xhtml+xml") or text.startswith("<"):
                return ""
            return text.rstrip()[:300]
        if isinstance(body, dict):
            for key in ("detail", "error_description", "error", "message"):
                if key in body:
                    # A stable machine code (e.g. training_required, owner_only,
                    # insufficient_ai_credits) tells the assistant what to do next.
                    code = body.get("code")
                    tag = f" [code: {code}]" if isinstance(code, str) and code and code != body[key] else ""
                    # DRF may wrap a message in a list (["..."]); show it as text.
                    value = body[key]
                    text = QCClient._flatten(value) if isinstance(value, list) else str(value)
                    return text + tag + QCClient._itemized(body)
            return "; ".join(f"{k}: {QCClient._flatten(v)}" for k, v in body.items())[:800]
        return str(body)[:300]

    @staticmethod
    def _itemized(body: dict[str, Any]) -> str:
        """Append a per-field/per-item error list, when the body carries one.

        Validation-heavy endpoints (the zipmap ingest most of all) answer with a
        summary ``error`` plus an ``errors`` array that says *which* item or field
        failed - RFC 6901 JSON pointers, codes, and messages. Dropping that array
        would leave the assistant with "validation failed" and nothing to fix.
        """
        # Different endpoints name the list differently: ``errors`` (zipmap
        # ingest), ``details`` (map-item bulk create/update/delete - the lock and
        # per-item enum messages live here), ``validation_errors`` (extracted
        # data) and ``field_errors`` (a {field: message} dict).
        errors: Any = None
        # ``skipped`` is the ITP batch sign-off's list when nothing could change.
        for key in ("errors", "details", "validation_errors", "field_errors", "skipped"):
            value = body.get(key)
            if isinstance(value, dict) and value:
                errors = [{"field": k, "message": QCClient._flatten(v)} for k, v in value.items()]
                break
            if isinstance(value, list) and value:
                errors = value
                break
            if isinstance(value, str) and value and key != "errors":
                errors = [value]
                break
        if not errors:
            return ""
        lines = []
        for item in errors[:20]:
            if isinstance(item, dict):
                where = (item.get("pointer") or item.get("field") or item.get("item_id")
                         or item.get("label") or item.get("id") or "")
                msg = item.get("message") or item.get("detail") or item.get("error") or str(item)
                lines.append(f"  - {where}: {msg}" if where else f"  - {msg}")
            else:
                lines.append(f"  - {item}")
        if len(errors) > 20:
            lines.append(f"  - ... and {len(errors) - 20} more")
        return "\n" + "\n".join(lines)

    @staticmethod
    def _flatten(value: Any) -> str:
        """DRF field errors are usually ``["msg", ...]``; show them as text."""
        if isinstance(value, list):
            return " ".join(QCClient._flatten(v) for v in value)
        if isinstance(value, dict):
            return "; ".join(f"{k}: {QCClient._flatten(v)}" for k, v in value.items())
        return str(value)

    # ----- convenience verbs --------------------------------------------
    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params=params)

    # ``totp_code`` is keyword-only on every write verb, so it can never be
    # mistaken for (and sent as) a query parameter.
    def post(
        self, path: str, json: Any | None = None, *, timeout: float | None = None,
        totp_code: str | None = None, **params: Any
    ) -> Any:
        return self.request(
            "POST", path, json=json, params=params, timeout=timeout, totp_code=totp_code
        )

    def patch(
        self, path: str, json: Any | None = None, *, totp_code: str | None = None, **params: Any
    ) -> Any:
        return self.request("PATCH", path, json=json, params=params, totp_code=totp_code)

    def put(
        self, path: str, json: Any | None = None, *, totp_code: str | None = None, **params: Any
    ) -> Any:
        return self.request("PUT", path, json=json, params=params, totp_code=totp_code)

    def delete(
        self, path: str, json: Any | None = None, *, totp_code: str | None = None, **params: Any
    ) -> Any:
        # A few routes read a JSON body on DELETE (notification preferences).
        return self.request("DELETE", path, json=json, params=params, totp_code=totp_code)

    def download(self, path: str, **params: Any) -> bytes:
        """GET a binary file (a rendered PDF, an original upload) and return its
        raw bytes. Uses the same auth + one-shot-refresh handling as request(),
        but does not try to parse the body as JSON."""
        _check_api_path(path)
        clean_params = {k: v for k, v in params.items() if v is not None}

        def _send() -> httpx.Response:
            return self._http.get(path, params=clean_params or None, headers=self._headers())

        try:
            resp = _send()
            if resp.status_code == 401 and self._access_token is None:
                refresh(self.store, self.port, rejected=_sent_token(resp))
                resp = _send()
        except httpx.HTTPError as exc:
            raise APIError(f"Could not reach QC Database: {exc}") from exc

        if not resp.is_success:
            # _handle turns the documented error statuses into clear messages;
            # on any non-success status it always raises.
            self._handle(resp)
        return resp.content

    def upload(
        self,
        path: str,
        files: list[tuple[str, tuple[str, BinaryIO, str]]],
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        *,
        totp_code: str | None = None,
    ) -> Any:
        """POST a multipart/form-data body (file uploads)."""
        clean = {k: v for k, v in (data or {}).items() if v is not None}
        return self.request(
            "POST", path, files=files, data=clean or None, headers=headers, totp_code=totp_code
        )

    # ----- pagination ----------------------------------------------------
    def get_all(self, path: str, **params: Any) -> list[Any]:
        """GET a list endpoint, following DRF pagination up to a sane cap.

        Follows the server's ``next`` link by reusing *its* query parameters on
        the same (trusted, relative) path, so this works for page-number and
        cursor/offset pagination alike. Sets ``self.last_truncated`` if the page
        cap is hit before the list is exhausted.
        """
        self.last_truncated = False
        results: list[Any] = []
        next_params: dict[str, Any] | None = None

        for _ in range(_MAX_PAGES):
            call_params = params if next_params is None else {**params, **next_params}
            payload = self.get(path, **call_params)

            if isinstance(payload, list):
                return payload
            if not isinstance(payload, dict):
                return results if results else ([] if payload is None else [payload])

            if "results" in payload and isinstance(payload["results"], list):
                results.extend(payload["results"])
                nxt = payload.get("next")
                if not nxt:
                    return results
                # Keep repeated parameters (e.g. ?tag=a&tag=b) as lists so
                # later pages are filtered exactly like the first one.
                next_params = {
                    k: v[0] if len(v) == 1 else v
                    for k, v in parse_qs(urlsplit(str(nxt)).query).items()
                }
                if not next_params:
                    return results  # malformed 'next' - stop rather than loop
                continue

            # Non-paginated custom shapes (e.g. {"items": [...]}, {"lists": [...]},
            # {"notes": [...]}, {"schemas": [...]}, {"photos": [...]},
            # {"subsections": [...]}).
            for key in ("items", "lists", "notes", "data", "schemas", "photos", "subsections"):
                if key in payload and isinstance(payload[key], list):
                    return payload[key]
            # Fallback for an unrecognized single-key envelope like {"widgets": [...]}:
            # return the inner list rather than treating the whole wrapper as one
            # opaque row (which silently hides every real item and its id).
            if len(payload) == 1:
                (only_value,) = payload.values()
                if isinstance(only_value, list):
                    return only_value
            return [payload]

        # Fell out of the loop => still had a 'next' at the cap.
        self.last_truncated = True
        print(
            f"[qcdatabase-mcp] warning: '{path}' returned more than {_MAX_PAGES} "
            "pages; result list truncated, counts may be incomplete.",
            file=sys.stderr,
        )
        return results

    def close(self) -> None:
        if self._owns_http:
            self._http.close()
