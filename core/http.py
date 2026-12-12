"""Shared HTTP request with throttle, retry, and exponential backoff."""

import hashlib
import logging
import random
import re
import time
from collections.abc import Callable, Collection

import requests

from .throttle import Throttle

logger = logging.getLogger(__name__)


def make_request(
    url: str,
    params: dict,
    *,
    throttle: Throttle,
    api_key: str,
    max_retries: int = 3,
    backoff_base: float = 2.0,
    non_retry_statuses: Collection[int] = (),
    non_retry_error: Callable[[requests.RequestException], bool] | None = None,
    on_attempt: Callable[[], None] | None = None,
    timeout: float = 30,
) -> requests.Response:
    """Make a throttled HTTP GET with retry and exponential backoff."""
    params["OC"] = api_key

    for attempt in range(max_retries + 1):
        throttle.wait()
        try:
            if on_attempt is not None:
                on_attempt()
            resp = requests.get(url, params=params, timeout=timeout)
            if resp.status_code == 429:
                wait = backoff_base * (2 ** attempt) + random.uniform(0, backoff_base)
                logger.warning(f"Rate limited (429). Waiting {wait}s before retry.")
                time.sleep(wait)
                continue
            resp.raise_for_status()
            if params.get("type") == "XML" and re.match(
                br"\s*(?:<\?xml[^>]*>\s*)?(?:<!doctype\s+html\b|<html\b)",
                resp.content.lstrip(b"\xef\xbb\xbf"),
                re.IGNORECASE,
            ):
                raise requests.RequestException(
                    "Upstream API returned HTML instead of XML (possible service maintenance); "
                    f"sha256={hashlib.sha256(resp.content).hexdigest()}",
                    response=resp,
                )
            return resp
        except requests.RequestException as e:
            status = e.response.status_code if e.response is not None else None
            if status in non_retry_statuses or (non_retry_error is not None and non_retry_error(e)):
                raise
            if attempt == max_retries:
                raise
            wait = backoff_base * (2 ** attempt) + random.uniform(0, backoff_base)
            logger.warning(f"Request failed: {e}. Retry {attempt + 1}/{max_retries} in {wait}s")
            time.sleep(wait)

    raise RuntimeError(f"Exceeded {max_retries} retries for {url}")
