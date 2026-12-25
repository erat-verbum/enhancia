"""Async HTTP client for enhancia worker containers."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx


class WorkerError(Exception):
    pass


class WorkerUnreachable(WorkerError):
    """Network failure, timeout or 5xx response; retry later."""

    def __init__(self, message: str, *, fallback_allowed: bool = False):
        super().__init__(message)
        self.fallback_allowed = fallback_allowed


class WorkerRejected(WorkerError):
    """The worker answered with a 4xx validation/conflict error."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class WorkerCapabilityMissing(WorkerError):
    """The worker does not implement the required preemption extension."""


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("error", "detail", "message"):
            if body.get(key):
                return str(body[key])
    text = response.text.strip()
    return text[:300] if text else f"HTTP {response.status_code}"


class WorkerClient:
    """Thin wrapper around the shared enhancia worker HTTP API.

    Preemption extension assumed by the server:
      POST /jobs/{id}/suspend  -> suspend at next safe checkpoint and release the slot;
                                  job state becomes "suspended" (non-terminal)
      POST /jobs/{id}/resume   -> resume the same job from its checkpoint
    """

    def __init__(self, http: httpx.AsyncClient, timeout: float = 5.0):
        self.http = http
        self.timeout = timeout
        # Suspend/resume/cancel may legitimately block until the worker reaches a
        # checkpoint, so only connection/readiness timeouts apply to them.
        self.control_timeout = httpx.Timeout(timeout, read=None)

    async def _request(
        self, method: str, url: str, *, timeout: Any = None, **kwargs: Any
    ) -> httpx.Response:
        try:
            return await self.http.request(
                method, url, timeout=self.timeout if timeout is None else timeout, **kwargs
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise WorkerUnreachable(
                f"worker unreachable: {exc}", fallback_allowed=True
            ) from exc
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            raise WorkerUnreachable(f"worker unreachable: {exc}") from exc

    @staticmethod
    def _retryable_status(status_code: int) -> bool:
        return status_code >= 500 or status_code in (408, 429)

    async def _missing_job_or_capability(
        self, base_url: str, job_id: str, action: str
    ) -> None:
        record = await self.get_job(base_url, job_id)
        if record is None:
            raise WorkerRejected("job not found on worker", 404)
        raise WorkerCapabilityMissing(
            f"worker does not support {action} (POST /jobs/{{id}}/{action})"
        )

    @staticmethod
    def _url(base_url: str, path: str) -> str:
        return base_url.rstrip("/") + path

    async def health(self, base_url: str) -> bool:
        if not base_url:
            return False
        try:
            response = await self._request(
                "GET", self._url(base_url, "/health"), timeout=min(self.timeout, 1.5)
            )
            return response.status_code == 200
        except (WorkerUnreachable, httpx.HTTPError):
            return False

    async def submit(self, base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self._request("POST", self._url(base_url, "/jobs"), json=payload)
        if response.status_code in (200, 201):
            try:
                record = response.json()
            except ValueError as exc:
                raise WorkerUnreachable("worker returned invalid JSON for a job record") from exc
            if not isinstance(record, dict):
                raise WorkerUnreachable("worker returned an invalid job record")
            job_id = record.get("id")
            if not isinstance(job_id, str) or not job_id:
                raise WorkerUnreachable("worker returned a job record without an id")
            return record
        message = _error_message(response)
        if self._retryable_status(response.status_code):
            raise WorkerUnreachable(message)
        raise WorkerRejected(message, response.status_code)

    async def get_job(self, base_url: str, job_id: str) -> dict[str, Any] | None:
        response = await self._request(
            "GET", self._url(base_url, f"/jobs/{quote(job_id, safe='')}")
        )
        if response.status_code == 200:
            try:
                record = response.json()
            except ValueError as exc:
                raise WorkerUnreachable("worker returned invalid JSON for a job record") from exc
            if not isinstance(record, dict):
                raise WorkerUnreachable("worker returned an invalid job record")
            job_id = record.get("id")
            if not isinstance(job_id, str) or not job_id:
                raise WorkerUnreachable("worker returned a job record without an id")
            return record
        if response.status_code == 404:
            return None
        message = _error_message(response)
        if self._retryable_status(response.status_code):
            raise WorkerUnreachable(message)
        raise WorkerRejected(message, response.status_code)

    async def list_jobs(self, base_url: str) -> list[dict[str, Any]]:
        response = await self._request("GET", self._url(base_url, "/jobs"))
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError as exc:
                raise WorkerUnreachable("worker returned invalid JSON for the job list") from exc
            if not isinstance(data, list):
                raise WorkerUnreachable("worker returned an invalid job list")
            return [item for item in data if isinstance(item, dict)]
        message = _error_message(response)
        if self._retryable_status(response.status_code):
            raise WorkerUnreachable(message)
        raise WorkerRejected(message, response.status_code)

    @staticmethod
    def _optional_record(response: httpx.Response) -> dict[str, Any] | None:
        if not response.content:
            return None
        try:
            body = response.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    async def suspend_job(self, base_url: str, job_id: str) -> dict[str, Any] | None:
        response = await self._request(
            "POST",
            self._url(base_url, f"/jobs/{quote(job_id, safe='')}/suspend"),
            timeout=self.control_timeout,
        )
        if response.status_code in (200, 202, 204):
            return self._optional_record(response)
        if response.status_code == 404:
            await self._missing_job_or_capability(base_url, job_id, "suspend")
        if response.status_code in (405, 501):
            raise WorkerCapabilityMissing(
                "worker does not support suspend/yield (POST /jobs/{id}/suspend)"
            )
        message = _error_message(response)
        if self._retryable_status(response.status_code):
            raise WorkerUnreachable(message)
        raise WorkerRejected(message, response.status_code)

    async def resume_job(self, base_url: str, job_id: str) -> dict[str, Any] | None:
        response = await self._request(
            "POST",
            self._url(base_url, f"/jobs/{quote(job_id, safe='')}/resume"),
            timeout=self.control_timeout,
        )
        if response.status_code in (200, 202, 204):
            return self._optional_record(response)
        if response.status_code == 404:
            await self._missing_job_or_capability(base_url, job_id, "resume")
        if response.status_code in (405, 501):
            raise WorkerCapabilityMissing(
                "worker does not support suspend/resume (POST /jobs/{id}/resume)"
            )
        message = _error_message(response)
        if self._retryable_status(response.status_code):
            raise WorkerUnreachable(message)
        raise WorkerRejected(message, response.status_code)

    async def cancel_job(self, base_url: str, job_id: str) -> dict[str, Any] | None:
        response = await self._request(
            "POST",
            self._url(base_url, f"/jobs/{quote(job_id, safe='')}/cancel"),
            timeout=self.control_timeout,
        )
        if response.status_code in (200, 202, 204) or response.status_code == 404:
            return self._optional_record(response)
        if response.status_code in (405, 501):
            raise WorkerCapabilityMissing(
                "worker does not support cancel (POST /jobs/{id}/cancel)"
            )
        message = _error_message(response)
        if self._retryable_status(response.status_code):
            raise WorkerUnreachable(message)
        raise WorkerRejected(message, response.status_code)


def record_state(record: dict[str, Any]) -> str:
    return str(record.get("state") or "")


def record_progress(record: dict[str, Any]) -> tuple[float, int | None]:
    progress = record.get("progress")
    percent = 0.0
    eta: int | None = None
    if isinstance(progress, dict):
        raw_percent = progress.get("percent")
        if isinstance(raw_percent, (int, float)) and not isinstance(raw_percent, bool):
            percent = float(raw_percent)
        raw_eta = progress.get("eta_seconds")
        if isinstance(raw_eta, (int, float)) and not isinstance(raw_eta, bool):
            eta = int(raw_eta)
    return max(0.0, min(100.0, percent)), eta


def record_error(record: dict[str, Any]) -> str | None:
    error = record.get("error")
    return str(error) if error else None
