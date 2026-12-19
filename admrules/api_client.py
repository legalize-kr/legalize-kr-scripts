"""Thin wrapper around law.go.kr OpenAPI for administrative rules."""

import logging
from threading import Lock
from time import sleep
from xml.etree import ElementTree

import requests

from core.http import make_request
from core.quota_budget import record_requests
from core.throttle import Throttle

from . import cache, detail_failure_allowlist
from .config import (
    BACKOFF_BASE_SECONDS,
    LAW_API_BASE,
    LAW_API_KEY,
    MAX_RETRIES,
    REQUEST_DELAY_SECONDS,
)

logger = logging.getLogger(__name__)

_throttle = Throttle(REQUEST_DELAY_SECONDS)
_quota_lock = Lock()


def _record_detail_attempt() -> None:
    # The shared ledger performs a read-modify-write. Serialize workers even
    # when a retry fails before it can produce a cache entry.
    with _quota_lock:
        record_requests(1, corpus="admrules")


class SourceChanged(RuntimeError):
    """List and detail observations may span two source versions."""


class NoResultError(SourceChanged):
    """Raised when the detail endpoint explicitly reports no matching rule."""

    def __init__(self, message: str = "", serials: set[str] | None = None):
        super().__init__(message)
        self.serials = serials or set()


def _request(url: str, params: dict) -> requests.Response:
    def known_detail_page(error: requests.RequestException) -> bool:
        # Preserve a verified error page before a later transport error masks it.
        return (error.response is not None and error.response.status_code == 200
                and detail_failure_allowlist.is_accepted(params.get("ID"), error))

    return make_request(
        url,
        params,
        throttle=_throttle,
        api_key=LAW_API_KEY,
        max_retries=MAX_RETRIES,
        backoff_base=BACKOFF_BASE_SECONDS,
        non_retry_error=known_detail_page,
        on_attempt=_record_detail_attempt if url.endswith("/lawService.do") else None,
    )


def _require_no_api_error(root: ElementTree.Element, context: str) -> None:
    result = root.findtext("result")
    if result and "실패" in result:
        raise RuntimeError(f"API error ({context}): {result} - {root.findtext('msg', '')}")


def _require_admrule_detail_root(root: ElementTree.Element, serial_no: str) -> None:
    if root.tag == "Law" and len(root) == 0 and " ".join((root.text or "").split()) in {
        "일치하는 행정규칙이 없습니다",
        "일치하는 행정규칙이 없습니다.",
        "일치하는 행정규칙이 없습니다. 행정규칙명을 확인하여 주십시오.",
    }:
        raise NoResultError(f"no admrule detail for ID={serial_no}", {serial_no})
    if root.tag != "AdmRulService":
        raise RuntimeError(f"unexpected admrule detail root tag for ID={serial_no}: {root.tag}")


def search_admrules(
    query: str = "",
    page: int = 1,
    display: int = 100,
    sort: str = "lasc",
    knd: str = "",
    org: str = "",
    date_range: str = "",
    history: bool = False,
) -> dict:
    """Search administrative rules via ``target=admrul``.

    Returns ``{"totalCnt": int, "page": int, "admrules": list[dict]}``.
    """
    params = {
        "target": "admrul",
        "type": "XML",
        "query": query,
        "page": str(page),
        "display": str(display),
        "sort": sort,
        "nw": "2" if history else "1",
    }
    if knd:
        params["knd"] = str(knd)
    if org:
        params["org"] = str(org)
    if date_range:
        params["prmlYd"] = date_range

    resp = _request(f"{LAW_API_BASE}/lawSearch.do", params)
    root = ElementTree.fromstring(resp.content)
    _require_no_api_error(root, f"admrul search page {page}")

    if root.tag != "AdmRulSearch" or root.findtext("totalCnt") is None:
        raise RuntimeError(f"Unexpected admrule search response: {root.tag}")
    if int(root.findtext("page", "0")) != page:
        raise RuntimeError(f"Unexpected admrule search page: requested={page}")

    admrules = []
    for item in root.findall(".//admrul"):
        admrules.append({
            "행정규칙일련번호": item.findtext("행정규칙일련번호", ""),
            "행정규칙명": item.findtext("행정규칙명", ""),
            "행정규칙종류": item.findtext("행정규칙종류", ""),
            "발령일자": item.findtext("발령일자", ""),
            "발령번호": item.findtext("발령번호", ""),
            "소관부처명": item.findtext("소관부처명", ""),
            "현행연혁구분": item.findtext("현행연혁구분", ""),
            "제개정구분코드": item.findtext("제개정구분코드", ""),
            "제개정구분명": item.findtext("제개정구분명", ""),
            "행정규칙ID": item.findtext("행정규칙ID", ""),
            "행정규칙상세링크": item.findtext("행정규칙상세링크", ""),
            "시행일자": item.findtext("시행일자", ""),
            "생성일자": item.findtext("생성일자", ""),
        })

    return {
        "totalCnt": int(root.findtext("totalCnt", "0")),
        "page": int(root.findtext("page", "1")),
        "admrules": admrules,
    }


def get_admrule_detail(serial_no: str | int, *, refresh: bool = False) -> bytes:
    """Fetch raw administrative rule detail XML by 행정규칙일련번호."""
    serial_no = str(serial_no)
    cached = cache.get_detail(serial_no)
    if cached and not refresh:
        logger.debug("Cache hit: admrule detail serial_no=%s", serial_no)
        return cached

    try:
        raw = _live_detail(serial_no)
    except NoResultError:
        # Even an explicit no-match can be transient during a source update.
        logger.warning("Rechecking empty admrule detail for ID=%s", serial_no)
        sleep(BACKOFF_BASE_SECONDS)
        raw = _live_detail(serial_no)
        logger.info("Recovered admrule detail on retry for ID=%s", serial_no)
    cache.put_detail(serial_no, raw)
    return raw


def _live_detail(serial_no: str) -> bytes:
    resp = _request(f"{LAW_API_BASE}/lawService.do", {
        "target": "admrul",
        "ID": serial_no,
        "type": "XML",
    })
    raw = resp.content
    root = ElementTree.fromstring(raw)
    _require_no_api_error(root, f"admrul detail ID={serial_no}")
    if getattr(resp, "status_code", 200) != 200:
        raise RuntimeError(f"Unexpected HTTP status for admrule detail ID={serial_no}: {resp.status_code}")
    _require_admrule_detail_root(root, serial_no)
    returned_serial = root.findtext(".//행정규칙일련번호") or root.findtext(".//ID")
    if returned_serial != serial_no:
        raise RuntimeError(f"admrule detail serial mismatch: requested={serial_no} returned={returned_serial}")
    return raw


def search_old_and_new(
    query: str = "",
    page: int = 1,
    display: int = 100,
    knd: str = "",
) -> dict:
    """Search the admrulOldAndNew supplementary endpoint."""
    params = {
        "target": "admrulOldAndNew",
        "type": "XML",
        "query": query,
        "page": str(page),
        "display": str(display),
    }
    if knd:
        params["knd"] = str(knd)

    resp = _request(f"{LAW_API_BASE}/lawSearch.do", params)
    root = ElementTree.fromstring(resp.content)
    _require_no_api_error(root, f"admrulOldAndNew search page {page}")
    return {
        "totalCnt": int(root.findtext("totalCnt", "0")),
        "page": int(root.findtext("page", "1")),
        "items": [
            {child.tag: (child.text or "") for child in item}
            for item in root.findall(".//admrulOldAndNew")
        ],
    }
