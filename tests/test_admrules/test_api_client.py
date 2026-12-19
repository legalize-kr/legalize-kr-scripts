"""Tests for admrules/api_client.py."""

from admrules import api_client


class Response:
    def __init__(self, content: bytes):
        self.content = content


def test_search_admrules_parses_list(monkeypatch):
    xml = """
    <AdmRulSearch>
      <totalCnt>1</totalCnt>
      <page>1</page>
      <admrul>
        <행정규칙일련번호>123</행정규칙일련번호>
        <행정규칙명>공공데이터 관리지침</행정규칙명>
        <행정규칙종류>고시</행정규칙종류>
        <발령일자>20240504</발령일자>
        <소관부처명>행정안전부</소관부처명>
      </admrul>
    </AdmRulSearch>
    """

    def fake_request(url, params):
        assert url.endswith("/lawSearch.do")
        assert params["target"] == "admrul"
        assert params["nw"] == "1"
        return Response(xml.encode("utf-8"))

    monkeypatch.setattr(api_client, "_request", fake_request)
    result = api_client.search_admrules(knd="3")
    assert result["totalCnt"] == 1
    assert result["admrules"][0]["행정규칙명"] == "공공데이터 관리지침"


def test_search_admrules_sends_date_range(monkeypatch):
    def fake_request(url, params):
        assert params["prmlYd"] == "20260501~20260511"
        return Response(b"<AdmRulSearch><totalCnt>0</totalCnt><page>1</page></AdmRulSearch>")

    monkeypatch.setattr(api_client, "_request", fake_request)
    api_client.search_admrules(date_range="20260501~20260511")


def test_search_admrules_history_uses_nw_2(monkeypatch):
    def fake_request(url, params):
        assert params["nw"] == "2"
        return Response(b"<AdmRulSearch><totalCnt>0</totalCnt><page>1</page></AdmRulSearch>")

    monkeypatch.setattr(api_client, "_request", fake_request)
    api_client.search_admrules(history=True)


def test_get_admrule_detail_uses_cache(monkeypatch):
    monkeypatch.setattr(api_client.cache, "get_detail", lambda serial: b"<cached />")
    assert api_client.get_admrule_detail("123") == b"<cached />"


def test_get_admrule_detail_fetches_and_caches(monkeypatch):
    calls = []

    def fake_request(url, params):
        assert url.endswith("/lawService.do")
        assert params["target"] == "admrul"
        return Response(b"<AdmRulService><ID>123</ID></AdmRulService>")

    monkeypatch.setattr(api_client, "_request", fake_request)
    monkeypatch.setattr(api_client.cache, "get_detail", lambda serial: None)
    monkeypatch.setattr(api_client.cache, "put_detail", lambda serial, raw: calls.append((serial, raw)))

    assert api_client.get_admrule_detail("123") == b"<AdmRulService><ID>123</ID></AdmRulService>"
    assert calls == [("123", b"<AdmRulService><ID>123</ID></AdmRulService>")]


def test_get_admrule_detail_rejects_html_error_page(monkeypatch):
    def fake_request(url, params):
        return Response(b"<html><head><title>Error</title></head></html>")

    monkeypatch.setattr(api_client, "_request", fake_request)
    monkeypatch.setattr(api_client.cache, "get_detail", lambda serial: None)

    try:
        api_client.get_admrule_detail("123")
    except RuntimeError as e:
        assert "unexpected admrule detail root tag" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_search_admrules_raises_api_error(monkeypatch):
    def fake_request(url, params):
        return Response("<AdmRulSearch><result>사용자 정보 검증에 실패</result><msg>bad key</msg></AdmRulSearch>".encode())

    monkeypatch.setattr(api_client, "_request", fake_request)
    try:
        api_client.search_admrules()
    except RuntimeError as e:
        assert "API error" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_search_rejects_wrong_root_and_page(monkeypatch):
    import pytest
    for content in [b"<html />", b"<AdmRulSearch><totalCnt>1</totalCnt><page>2</page></AdmRulSearch>"]:
        monkeypatch.setattr(api_client, "_request", lambda *args: Response(content))
        with pytest.raises(RuntimeError):
            api_client.search_admrules()


def test_refresh_fetches_new_detail_instead_of_stale_status(monkeypatch):
    monkeypatch.setattr(api_client.cache, "get_detail", lambda serial: b"<cached />")
    monkeypatch.setattr(api_client, "_request", lambda *args: Response(b"<AdmRulService><ID>123</ID></AdmRulService>"))
    stored = []
    monkeypatch.setattr(api_client.cache, "put_detail", lambda *args: stored.append(args))
    assert api_client.get_admrule_detail("123", refresh=True) == b"<AdmRulService><ID>123</ID></AdmRulService>"
    assert stored == [("123", b"<AdmRulService><ID>123</ID></AdmRulService>")]


def test_wrong_serial_response_does_not_overwrite_cached_revision(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(api_client.cache, "CACHE_DIR", tmp_path)
    previous = b'<AdmRulService><ID>123</ID></AdmRulService>'
    api_client.cache.put_detail("123", previous)
    for response in [b'<AdmRulService/>', b'<AdmRulService><ID>456</ID></AdmRulService>']:
        monkeypatch.setattr(api_client, "_request", lambda *args: Response(response))
        with pytest.raises(RuntimeError, match="detail serial mismatch"):
            api_client.get_admrule_detail("123", refresh=True)
        assert api_client.cache.get_detail("123") == previous


def test_no_result_response_preserves_cached_revision(tmp_path, monkeypatch, fixtures_dir):
    import pytest
    monkeypatch.setattr(api_client.cache, "CACHE_DIR", tmp_path)
    previous = b'<AdmRulService><ID>123</ID></AdmRulService>'
    api_client.cache.put_detail("123", previous)
    response = (fixtures_dir / "admrule_no_result.xml").read_bytes()
    monkeypatch.setattr(api_client, "_request", lambda *args: Response(response))

    with pytest.raises(api_client.NoResultError, match="123"):
        api_client.get_admrule_detail("123", refresh=True)

    assert api_client.cache.get_detail("123") == previous


def test_unexpected_response_cannot_confirm_a_missing_detail(monkeypatch, tmp_path):
    import pytest
    from unittest.mock import Mock

    monkeypatch.setattr(api_client.cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(api_client, "sleep", lambda _: None)
    missing = "<Law>일치하는 행정규칙이 없습니다.</Law>".encode()
    original = b"<AdmRulService><ID>1</ID></AdmRulService>"
    api_client.cache.put_detail("1", original)
    for status, body in [(206, missing), (200, "<Law><msg>일치하는 행정규칙이 없습니다.</msg></Law>".encode()),
                         (200, "<Law>일치하는 행정규칙이 없습니다. 시스템 오류</Law>".encode())]:
        response = Response(body)
        response.status_code = status
        request = Mock(side_effect=[Response(missing), response])
        monkeypatch.setattr(api_client, "_request", request)
        with pytest.raises(RuntimeError) as exc:
            api_client.get_admrule_detail("1", refresh=True)
        assert not isinstance(exc.value, api_client.NoResultError)
        assert request.call_count == 2
        assert api_client.cache.get_detail("1") == original
