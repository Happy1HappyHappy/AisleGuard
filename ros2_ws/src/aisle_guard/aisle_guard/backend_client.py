"""HTTP uploads from the robot to the Aisle Guard backend. No ROS imports.

Every call returns the decoded JSON response, or None on failure. Nothing here raises
into the patrol loop: network trouble must never stop the robot from finishing a run.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, Optional

try:
    import requests
except ImportError:  # pragma: no cover - python3-requests is a package dependency
    requests = None


class BackendClient:
    def __init__(self, base_url: str, timeout: float = 5.0, retries: int = 3,
                 backoff_s: float = 1.0, log: Any = None):
        self.base_url = (base_url or '').rstrip('/')
        self.timeout = float(timeout)
        self.retries = max(1, int(retries))
        self.backoff_s = float(backoff_s)
        self.log = log if log is not None else logging.getLogger('aisle_guard.backend')

    def set_base_url(self, base_url: str) -> None:
        if base_url:
            self.base_url = base_url.rstrip('/')

    # ---- public API ------------------------------------------------------------------
    def post_event(self, meta: Dict[str, Any], photo: Optional[bytes] = None
                   ) -> Optional[Dict[str, Any]]:
        """POST /api/events with `meta` (JSON) and an optional JPEG photo."""
        data = {'meta': json.dumps(meta)}
        files = {'photo': ('event.jpg', photo, 'image/jpeg')} if photo else None
        return self._post('/api/events', data, files)

    def post_reference_photo(self, checkpoint_id: int, photo: bytes,
                             run_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """POST /api/checkpoints/{id}/reference_photo."""
        data = {'run_id': str(run_id)} if run_id is not None else {}
        files = {'photo': ('reference.jpg', photo, 'image/jpeg')}
        return self._post(f'/api/checkpoints/{int(checkpoint_id)}/reference_photo', data, files)

    def post_observation_photo(self, run_id: int, checkpoint_id: int, photo: bytes
                               ) -> Optional[Dict[str, Any]]:
        """POST /api/runs/{run}/checkpoints/{cp}/photo: the photo taken at a checkpoint."""
        files = {'photo': ('observation.jpg', photo, 'image/jpeg')}
        return self._post(f'/api/runs/{int(run_id)}/checkpoints/{int(checkpoint_id)}/photo',
                          {}, files)

    # ---- internals -------------------------------------------------------------------
    def _warn(self, msg: str) -> None:
        fn = getattr(self.log, 'warning', None) or getattr(self.log, 'warn', None)
        if fn:
            fn(msg)

    def _error(self, msg: str) -> None:
        fn = getattr(self.log, 'error', None)
        if fn:
            fn(msg)

    def _post(self, path: str, data: Dict[str, str], files) -> Optional[Dict[str, Any]]:
        if requests is None:
            self._error('python requests is not installed; cannot reach the backend')
            return None
        if not self.base_url:
            self._error('backend_url is empty; cannot upload')
            return None
        url = self.base_url + path
        for attempt in range(1, self.retries + 1):
            try:
                resp = requests.post(url, data=data, files=files, timeout=self.timeout)
                if resp.status_code < 300:
                    try:
                        return resp.json()
                    except ValueError:
                        return {}
                if 400 <= resp.status_code < 500:
                    self._error(f'POST {url} rejected ({resp.status_code}): {resp.text[:200]}')
                    return None
                self._warn(f'POST {url} failed ({resp.status_code}), attempt {attempt}')
            except requests.RequestException as exc:
                self._warn(f'POST {url} error: {exc} (attempt {attempt}/{self.retries})')
            except Exception as exc:  # never raise into the patrol loop
                self._error(f'POST {url} unexpected error: {exc}')
                return None
            if attempt < self.retries:
                time.sleep(self.backoff_s * attempt)
        self._error(f'POST {url} gave up after {self.retries} attempts')
        return None
