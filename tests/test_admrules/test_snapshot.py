"""Regression coverage for source-current selection and publication history."""

import json
import subprocess
from pathlib import Path

import pytest

from admrules import cache, fetch_cache, snapshot, update
from admrules.converter import is_repeal_revision
from admrules.import_admrules import import_from_cache
from admrules.validate import validate_current_snapshot, validate_frontmatter


def detail(serial, *, name="금융감독원 규정", kind="세칙", status="Y", issue="20240101", effective="", amendment="제정", code="200401"):
    return f"""<AdmRulService><행정규칙ID>123</행정규칙ID>
<행정규칙일련번호>{serial}</행정규칙일련번호><행정규칙명>{name}</행정규칙명>
<행정규칙종류>{kind}</행정규칙종류><소관부처명>금융감독원</소관부처명>
<발령일자>{issue}</발령일자><시행일자>{effective}</시행일자><현행여부>{status}</현행여부>
<제개정구분명>{amendment}</제개정구분명><제개정구분코드>{code}</제개정구분코드>
<조문내용>제1조 본문 {serial}</조문내용></AdmRulService>""".encode()


def source_row(serial, **overrides):
    return {"행정규칙ID": "123", "행정규칙일련번호": serial,
            "현행연혁구분": "현행", "제개정구분명": "제정", **overrides}


def init_repo(path):
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)


def rebuild_repo(repo, monkeypatch):
    import sys

    from admrules import rebuild

    init_repo(repo)
    monkeypatch.setattr(sys, "argv", ["admrules.rebuild", "--repo", str(repo), "--commit"])
    rebuild.main()


@pytest.mark.parametrize("kind", ["세칙", "규정", "등기예규", "가족관계등록예규", "매뉴얼"])
def test_nonstandard_rule_survives_import_and_validation(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1", kind=kind))
    repo = tmp_path / "out"
    assert import_from_cache(repo)["written"] == 1
    files = list(repo.rglob("본문.md"))
    assert len(files) == 1 and validate_frontmatter(files[0]) == []


@pytest.mark.parametrize("name,code,expected", [
    ("폐지제정", "200407", False), ("폐지제정", "", False),
    ("폐지", "200404", True), ("타법폐지", "200410", True),
    ("폐지", "", True), ("타법폐지", "", True),
])
def test_repeal_codes_are_exact(name, code, expected):
    assert is_repeal_revision({"제개정구분": name, "제개정구분코드": code}) is expected


def test_repeal_reenact_writes_body(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1", amendment="폐지제정", code="200407"))
    assert import_from_cache(tmp_path / "out")["written"] == 1
    assert len(list((tmp_path / "out").rglob("본문.md"))) == 1


def test_repeal_without_predecessor_preserves_publication_in_git(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1", status="N", amendment="폐지", code="200404"))
    repo = tmp_path / "out"
    init_repo(repo)

    assert import_from_cache(repo, commit=True)["committed"] == 1
    assert import_from_cache(repo, commit=True)["committed"] == 0
    assert not list(repo.rglob("본문.md"))
    message = subprocess.check_output(["git", "-C", str(repo), "log", "-1", "--format=%B"], text=True)
    assert "행정규칙일련번호: 1" in message


def test_future_revision_stays_in_history_and_current_body_is_restored(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *args, **kwargs: None)
    monkeypatch.setattr(fetch_cache.checkpoint, "mark_detail_processed", lambda *args: None)
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2", name="새 규정", status="N", issue="20260201", effective="20990101"))
    snapshot.write_current_snapshot([source_row("1"), source_row("2", 현행연혁구분="연혁")])
    repo = tmp_path / "out"
    init_repo(repo)
    assert import_from_cache(repo, commit=True)["errors"] == 0
    assert "본문 2" in next(repo.rglob("본문.md")).read_text()
    assert subprocess.check_output(["git", "-C", str(repo), "rev-list", "--count", "HEAD"], text=True).strip() == "2"
    snapshot.reconcile_current_snapshot(repo, commit=True)
    files = list(repo.rglob("본문.md"))
    assert len(files) == 1 and "본문 1" in files[0].read_text()
    log = subprocess.check_output(["git", "-C", str(repo), "log", "--format=%B"], text=True)
    assert "행정규칙일련번호: 2" in log
    future_commit = subprocess.check_output(["git", "-C", str(repo), "log", "--format=%H", "--grep=^세칙: 새 규정"], text=True).strip()
    assert "본문 2" in subprocess.check_output(["git", "-C", str(repo), "show", f"{future_commit}:국무총리/금융위원회/금융감독원/세칙/새 규정/본문.md"], text=True)
    assert snapshot.reconcile_current_snapshot(repo, commit=True)["snapshot_committed"] == 0

    # Activation must work after the publication lookback and after deduplication.
    from admrules import api_client
    monkeypatch.setattr(api_client, "get_admrule_detail", lambda serial, **kwargs: cache.get_detail(serial))
    monkeypatch.setattr(update, "fetch_all_current", lambda **kwargs: [source_row("2")] if kwargs.get("history") is False else [])
    monkeypatch.setattr(fetch_cache, "get_admrule_detail", lambda serial, **kwargs: cache.get_detail(serial))
    with pytest.raises(snapshot.RebuildRequired, match="rebuild required"):
        update.run(repo=repo, commit=True)
    assert "본문 1" in files[0].read_text()
    rebuilt = tmp_path / "rebuilt"
    rebuild_repo(rebuilt, monkeypatch)
    files = list(rebuilt.rglob("본문.md"))
    assert len(files) == 1 and "본문 2" in files[0].read_text()


@pytest.mark.parametrize("scenario,expected", [
    ("stale_current_list", "2"),
    ("outside_lookback", "2"),
    ("withdrawn", "1"),
    ("newer_noncurrent", "1"),
    ("future_effective", "1"),
    ("multiple_live_current", None),
    ("unknown_live_status", None),
    ("no_live_current", None),
    ("noncurrent_and_withdrawn", None),
    ("listed_repeal", None),
])
def test_daily_rechecks_older_snapshot_selection(tmp_path, monkeypatch, scenario, expected):
    from types import SimpleNamespace

    from admrules import api_client

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *args, **kwargs: None)
    older = detail("1")
    newer = detail("2", issue="20240201", effective="20240201")
    cache.put_detail("1", older)
    snapshot.write_current_snapshot([source_row("1")], history_entries=[])
    if scenario == "future_effective":
        newer = detail("2", issue="20240201", effective="20990101", status="N")
    cache.put_detail("2", newer)
    repo = tmp_path / "out"
    init_repo(repo)
    published = ["1"] if scenario == "future_effective" else ["1", "2"]
    if scenario == "noncurrent_and_withdrawn":
        cache.put_detail("3", detail("3", issue="20240301"))
        published.append("3")
    assert import_from_cache(repo, serials=published, commit=True)["committed"] == len(published)
    path = next(repo.rglob("본문.md"))
    before = path.read_bytes()
    manifest = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    before_manifest = manifest.read_bytes()
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"])
    history = [source_row("2", 발령일자="20240201", 시행일자="20240201")]
    if scenario in {"outside_lookback", "withdrawn", "listed_repeal"}:
        history = []
    if scenario == "future_effective":
        history = [source_row("2", 발령일자="20240201", 시행일자="20990101", 현행연혁구분="연혁")]

    if expected == "2" or scenario in {"no_live_current", "noncurrent_and_withdrawn"}:
        older = detail("1", status="N")
    if scenario == "listed_repeal":
        older = detail("1", status="N", amendment="폐지", code="200404")
    responses = {
        "1": older,
        "2": {
            "withdrawn": "<Law>일치하는 행정규칙이 없습니다.</Law>".encode(),
            "listed_repeal": "<Law>일치하는 행정규칙이 없습니다.</Law>".encode(),
            "unknown_live_status": detail("2", issue="20240201", effective="20240201", status=""),
            "newer_noncurrent": detail("2", issue="20240201", effective="20240201", status="N"),
            "no_live_current": detail("2", issue="20240201", effective="20240201", status="N"),
            "noncurrent_and_withdrawn": detail("2", issue="20240201", effective="20240201", status="N"),
        }.get(scenario, newer),
        "3": "<Law>일치하는 행정규칙이 없습니다.</Law>".encode(),
    }
    requests = []

    def request(url, params):
        assert url.endswith("/lawService.do")
        serial = params["ID"]
        requests.append(serial)
        return SimpleNamespace(content=responses[serial])

    monkeypatch.setattr(api_client, "_request", request)
    monkeypatch.setattr(update, "fetch_all_current", lambda **kwargs: history if "date_range" in kwargs else [source_row("1")])

    if expected is None:
        with pytest.raises(RuntimeError, match="Current admrule revision conflict"):
            update.run(repo=repo, workers=1, commit=True)
        assert manifest.read_bytes() == before_manifest
        assert path.read_bytes() == before
        assert subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]) == head
        return

    if expected == "1":
        with pytest.raises(snapshot.RebuildRequired, match="rebuild required"):
            update.run(repo=repo, workers=1, commit=True)
        assert path.read_bytes() == before
        assert subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]) == head
        repo = tmp_path / "rebuilt"
        rebuild_repo(repo, monkeypatch)
        path = next(repo.rglob("본문.md"))
    else:
        update.run(repo=repo, workers=1, commit=True)
    selection = snapshot.load_current_snapshot()
    assert selection["rules"] == {"123": expected}
    assert f"본문 {expected}" in path.read_text()
    assert validate_current_snapshot(repo, manifest) == []
    if expected == "2":
        assert {"1", "2"} <= set(requests)
        assert selection["conflicts"] == [{"id": "123", "serial": "2", "listed_serial": "1",
                                           "reason": "older_current_list_revision"}]
        assert subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]) == head
    elif scenario == "withdrawn":
        assert {"1", "2"} <= set(requests)
        assert selection["excluded"] == [{"id": "123", "serial": "2", "reason": "live_detail_no_result"}]
        assert cache.get_detail("2") == newer
        update.run(repo=repo, workers=1, commit=True)
        assert snapshot.load_current_snapshot()["excluded"] == selection["excluded"]


@pytest.mark.parametrize("entrypoint", ["update", "fetch_cache"])
def test_withdrawn_later_revision_does_not_override_current_list(tmp_path, monkeypatch, entrypoint):
    """Replay the 58424 source transition observed on December 16 and 17."""
    from types import SimpleNamespace

    from admrules import api_client, checkpoint, weekend

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(checkpoint, "CHECKPOINT_FILE", tmp_path / "checkpoint.json")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *args, **kwargs: None)
    listed, withdrawn, replacement = "2100000281328", "2100000289334", "2100000289642"
    cache.put_detail(listed, detail(listed, issue="20260608"))
    issued = detail(withdrawn, issue="20261207")
    cache.put_detail(withdrawn, issued)
    snapshot.write_current_snapshot([source_row(withdrawn)], history_entries=[])
    repo = tmp_path / "repo"
    init_repo(repo)
    assert import_from_cache(repo, commit=True)["committed"] == 2
    base = weekend.git(repo, "rev-parse", "HEAD")
    responses = {
        listed: detail(listed, issue="20260608", status="N"),
        withdrawn: "<Law>일치하는 행정규칙이 없습니다.</Law>".encode(),
        replacement: detail(replacement, issue="20261207"),
    }
    monkeypatch.setattr(api_client, "_request", lambda url, params: SimpleNamespace(content=responses[params["ID"]]))
    rows = [source_row(listed)]
    monkeypatch.setattr(fetch_cache, "fetch_all_current", lambda **kw: rows)
    monkeypatch.setattr(update, "fetch_all_current", lambda **kw: rows)

    if entrypoint == "update":
        with pytest.raises(snapshot.RebuildRequired):
            update.run(repo=repo, workers=1, commit=True)
    else:
        fetch_cache.refresh(published_repo=repo, workers=1)
        assert (cache.CACHE_DIR / "retired" / f"{withdrawn}.xml").read_bytes() == issued
    selection = snapshot.load_current_snapshot()
    assert selection["rules"] == {"123": listed}
    assert selection["conflicts"] == [{"id": "123", "serial": listed, "reason": "current_list_detail_disagreement"}]
    assert selection["excluded"] == [{"id": "123", "serial": withdrawn, "reason": "live_detail_no_result"}]
    assert cache.get_detail(listed) == responses[listed]
    assert cache.get_detail(withdrawn) == issued
    assert weekend.git(repo, "rev-parse", "HEAD") == base
    assert not weekend.git(repo, "status", "--porcelain")

    rows[:] = [source_row(replacement)]
    update.run(repo=repo, workers=1, commit=True)
    assert snapshot.load_current_snapshot()["rules"] == {"123": replacement}
    assert snapshot.load_current_snapshot()["conflicts"] == []
    assert weekend.git(repo, "rev-parse", "HEAD^") == base
    assert validate_current_snapshot(repo, cache.CACHE_DIR / snapshot.SNAPSHOT_NAME) == []


def test_missing_detail_does_not_replace_snapshot_or_modify_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    original = (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes()
    with pytest.raises(RuntimeError, match="Missing current"):
        snapshot.write_current_snapshot([source_row("2")])
    assert (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes() == original
    repo = tmp_path / "out"
    import_from_cache(repo)
    before = {str(p): p.read_bytes() for p in repo.rglob("본문.md")}
    data = json.loads(original)
    data["rules"]["123"] = "2"
    (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).write_text(json.dumps(data))
    with pytest.raises(RuntimeError, match="Missing snapshot"):
        snapshot.reconcile_current_snapshot(repo)
    assert {str(p): p.read_bytes() for p in repo.rglob("본문.md")} == before


def test_snapshot_validator_detects_missing_and_wrong_revision(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    manifest = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    repo = tmp_path / "out"
    import_from_cache(repo)
    assert validate_current_snapshot(repo, manifest) == []
    path = next(repo.rglob("본문.md"))
    path.write_text(path.read_text().replace("행정규칙일련번호: '1'", "행정규칙일련번호: '2'"))
    assert any("Incorrect current revisions" in e for e in validate_current_snapshot(repo, manifest))
    path.unlink()
    assert any("Missing current rules" in e for e in validate_current_snapshot(repo, manifest))


def test_live_current_detail_is_retained_when_search_omits_it(tmp_path, monkeypatch):
    from admrules import api_client
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    supplemental = detail("2").replace(b">123<", b">456<")
    cache.put_detail("2", supplemental)
    probes = []
    def live_detail(serial, *, refresh):
        assert refresh is True
        probes.append(serial)
        return supplemental
    monkeypatch.setattr(api_client, "get_admrule_detail", live_detail)
    result = snapshot.write_current_snapshot([source_row("1")], history_entries=[])
    assert result["rules"] == {"123": "1", "456": "2"}
    assert probes == ["2"]
    assert result["supplemental"][0]["id"] == "456"

    # A later daily run rechecks the retained rule even without a recent issue date.
    retired = supplemental.replace(b">Y<", b">N<")
    monkeypatch.setattr(api_client, "get_admrule_detail", lambda *args, **kwargs: retired)
    result = snapshot.write_current_snapshot([source_row("1")], history_entries=[])
    assert result["rules"] == {"123": "1"}
    assert result["excluded"][0]["reason"] == "live_detail_non_current"


def test_current_identity_change_refreshes_detail_before_selection(tmp_path, monkeypatch):
    from admrules import api_client
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1").replace(b">123<", b">456<"))
    calls = []
    def refreshed(serial, *, refresh):
        calls.append((serial, refresh))
        cache.put_detail(serial, detail(serial))
        return detail(serial)
    monkeypatch.setattr(api_client, "get_admrule_detail", refreshed)
    assert snapshot.write_current_snapshot([source_row("1")])["rules"] == {"123": "1"}
    assert calls == [("1", True)]
    original = (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes()
    cache.put_detail("1", detail("1").replace(b">123<", b">456<"))
    monkeypatch.setattr(api_client, "get_admrule_detail", lambda *args, **kwargs: cache.get_detail("1"))
    with pytest.raises(RuntimeError, match="Current admrule identity mismatch"):
        snapshot.write_current_snapshot([source_row("1")])
    assert (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes() == original


@pytest.mark.parametrize("response, message", [
    ("<Law><result>사용자 정보 검증에 실패</result><msg>bad key</msg></Law>", "API error"),
    ("<Law><result>사용자 정보 검증에 실패</result><msg>일치하는 행정규칙이 없습니다</msg></Law>", "API error"),
    ("<html><body>일치하는 행정규칙이 없습니다</body></html>", "unexpected admrule detail root"),
    ("<Law>일시적인 서버 오류입니다.</Law>", "unexpected admrule detail root"),
    ("<Law/>", "unexpected admrule detail root"),
])
def test_api_failure_during_absent_rule_probe_preserves_selection(tmp_path, monkeypatch, response, message):
    from admrules import api_client
    from types import SimpleNamespace
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2").replace(b">123<", b">456<"))
    original = {"schema_version": 1, "observed_on": "2026-10-09", "rules": {"123": "1", "456": "2"}}
    path = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    path.write_text(json.dumps(original))
    before = path.read_bytes()
    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=response.encode()))
    with pytest.raises(RuntimeError, match=message):
        snapshot.write_current_snapshot([source_row("1")], history_entries=[])
    assert path.read_bytes() == before
    assert cache.get_detail("2") == detail("2").replace(b">123<", b">456<")


@pytest.mark.parametrize("entrypoint", ["update", "fetch_cache"])
def test_absent_rule_no_result_excludes_current_but_preserves_history(tmp_path, monkeypatch, caplog, entrypoint):
    import sys
    from types import SimpleNamespace
    from admrules import api_client
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *args, **kwargs: None)
    cache.put_detail("1", detail("1"))
    withdrawn = detail("2", name="목록에서 제외된 규정").replace(b">123<", b">456<")
    cache.put_detail("2", withdrawn)
    snapshot.write_current_snapshot([source_row("1"), source_row("2", 행정규칙ID="456")])
    repo = tmp_path / "out"
    init_repo(repo)
    assert import_from_cache(repo, commit=True)["committed"] == 2

    response = "<Law>일치하는 행정규칙이 없습니다. 행정규칙명을 확인하여 주십시오.</Law>".encode()
    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=response))
    rows = [source_row("1")]
    monkeypatch.setattr(fetch_cache, "fetch_all_current", lambda **kwargs: rows)
    monkeypatch.setattr(update, "fetch_all_current", lambda **kwargs: rows)
    if entrypoint == "update":
        with pytest.raises(snapshot.RebuildRequired, match="rebuild required"):
            update.run(repo=repo, commit=True)
        assert len(list(repo.rglob("본문.md"))) == 2
        repo = tmp_path / "rebuilt"
        rebuild_repo(repo, monkeypatch)
    else:
        monkeypatch.setattr(sys, "argv", ["admrules.fetch_cache", "--skip-quota-check"])
        fetch_cache.main()
        snapshot.reconcile_current_snapshot(repo, commit=True)

    selection = snapshot.load_current_snapshot()
    assert selection["rules"] == {"123": "1"}
    assert selection["excluded"] == [{"id": "456", "serial": "2", "reason": "live_detail_no_result"}]
    assert "456/2" in caplog.text
    assert cache.get_detail("2") == withdrawn
    files = list(repo.rglob("본문.md"))
    assert len(files) == 1 and "본문 1" in files[0].read_text()
    history = subprocess.check_output(["git", "-C", str(repo), "log", "--format=%B"], text=True)
    assert "행정규칙일련번호: 2" in history
    assert validate_current_snapshot(repo, cache.CACHE_DIR / snapshot.SNAPSHOT_NAME) == []

    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"])
    repeated = snapshot.write_current_snapshot(rows, history_entries=[])
    assert repeated["rules"] == selection["rules"]
    assert repeated["excluded"] == selection["excluded"]
    assert snapshot.reconcile_current_snapshot(repo, commit=True)["snapshot_committed"] == 0
    assert subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]) == head
    assert cache.get_detail("2") == withdrawn

    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=withdrawn))
    recovered = snapshot.write_current_snapshot(rows, history_entries=[])
    assert recovered["rules"] == {"123": "1", "456": "2"}
    assert recovered["excluded"] == []
    snapshot.reconcile_current_snapshot(repo)
    assert len(list(repo.rglob("본문.md"))) == 2


def test_current_list_no_result_still_preserves_previous_snapshot(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from admrules import api_client
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    path = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    before = path.read_bytes()
    wrong_identity = detail("1").replace(b">123<", b">456<")
    cache.put_detail("1", wrong_identity)
    response = "<Law>일치하는 행정규칙이 없습니다.</Law>".encode()
    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=response))

    with pytest.raises(RuntimeError):
        snapshot.write_current_snapshot([source_row("1")])

    assert path.read_bytes() == before
    assert cache.get_detail("1") == wrong_identity


@pytest.mark.parametrize("corroborated", [False, True])
def test_missing_id_is_excluded_only_when_live_detail_has_a_supported_reassignment(tmp_path, monkeypatch, corroborated):
    from types import SimpleNamespace

    from admrules import api_client

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2").replace(b">123<", b">456<"))
    snapshot.write_current_snapshot([source_row("1"), source_row("2", 행정규칙ID="456")])
    manifest = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    before = manifest.read_bytes()
    new_identity = b"123" if corroborated else b"789"
    live = detail("2", status="N").replace(b">123<", b">" + new_identity + b"<")
    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=live))
    if not corroborated:
        with pytest.raises(RuntimeError, match="Supplemental admrule identity mismatch"):
            snapshot.write_current_snapshot([source_row("1")], history_entries=[])
        assert manifest.read_bytes() == before
        return
    selection = snapshot.write_current_snapshot([source_row("1")], history_entries=[])
    assert selection["rules"] == {"123": "1"}
    assert selection["excluded"] == [{"id": "456", "serial": "2", "reason": "live_detail_identity_reassigned",
                                      "live_id": "123"}]
    assert cache.get_detail("2") == live


@pytest.mark.parametrize("entrypoint", ["update", "import"])
def test_archive_only_revision_does_not_skip_main_import(tmp_path, monkeypatch, entrypoint):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *args, **kwargs: None)
    cache.put_detail("1", detail("1"))
    repo = tmp_path / "out"
    init_repo(repo)
    (repo / "README.md").write_text("test")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "switch", "-c", "archive"], check=True, capture_output=True)
    import_from_cache(repo, commit=True)
    subprocess.run(["git", "-C", str(repo), "switch", "main"], check=True, capture_output=True)
    row = source_row("1", 현행연혁구분="연혁")
    monkeypatch.setattr(update, "fetch_all_current", lambda **kwargs: [row])
    stats = (update.run(repo=repo, commit=True, knd=["3"]) if entrypoint == "update"
             else import_from_cache(repo, commit=True))
    assert stats["committed"] == 1
    assert list(repo.rglob("본문.md"))
    log = subprocess.check_output(["git", "-C", str(repo), "log", "HEAD", "--format=%B"], text=True)
    assert "행정규칙일련번호: 1" in log


def test_full_import_cli_rejects_bad_snapshot_before_writing(tmp_path, monkeypatch):
    from admrules import import_admrules
    import sys
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    path = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    path.write_text(json.dumps({"schema_version": 1, "observed_on": "2026-10-09", "rules": {"123": "2"}}))
    repo = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["admrules.import_admrules", "--repo", str(repo)])
    with pytest.raises(RuntimeError, match="Missing snapshot"):
        import_admrules.main()
    assert not repo.exists()


def test_full_git_rebuild_requires_selection_before_recording_history(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1", status="N"))
    repo = tmp_path / "rebuilt"
    with pytest.raises(RuntimeError, match="current_snapshot.json"):
        rebuild_repo(repo, monkeypatch)
    assert not list(repo.rglob("본문.md"))
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"], capture_output=True).returncode


def test_full_import_cli_refuses_existing_history(tmp_path, monkeypatch):
    import sys

    from admrules import rebuild

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    repo = tmp_path / "out"
    init_repo(repo)
    import_from_cache(repo, commit=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"])
    monkeypatch.setattr(sys, "argv", ["admrules.rebuild", "--repo", str(repo), "--commit"])
    with pytest.raises(SystemExit, match="2"):
        rebuild.main()
    assert subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]) == head
    assert not subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"])


@pytest.mark.parametrize("rows", [[], [source_row("1"), source_row("1")]])
def test_empty_or_duplicate_selection_does_not_replace_snapshot(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    path = cache.CACHE_DIR / snapshot.SNAPSHOT_NAME
    before = path.read_bytes()
    with pytest.raises(RuntimeError):
        snapshot.write_current_snapshot(rows)
    assert path.read_bytes() == before


def test_current_cached_non_current_detail_is_refetched_through_api(tmp_path, monkeypatch):
    from admrules import api_client
    from types import SimpleNamespace
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *args, **kwargs: None)
    monkeypatch.setattr(fetch_cache.checkpoint, "mark_detail_processed", lambda *args: None)
    cache.put_detail("1", detail("1", status="N"))
    calls = []
    monkeypatch.setattr(api_client, "_request", lambda url, params: calls.append(params) or SimpleNamespace(content=detail("1")))
    result = fetch_cache.fetch_details([source_row("1")], workers=1, refresh_current=True)
    assert result.snapshot() == (0, 1, 0)
    assert len(calls) == 1 and cache.get_detail("1") == detail("1")
    assert snapshot.write_current_snapshot([source_row("1")])["conflicts"] == []


def test_daily_unknown_fetch_failure_preserves_tree_and_snapshot(tmp_path, monkeypatch):
    from core.counter import Counter
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    repo = tmp_path / "out"
    import_from_cache(repo)
    before = {str(p): p.read_bytes() for p in repo.rglob("본문.md")}
    selection = (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes()
    errors = Counter()
    errors.inc("errors")
    monkeypatch.setattr(update, "fetch_all_current", lambda **kwargs: [source_row("2")])
    monkeypatch.setattr(update, "fetch_details", lambda *args, **kwargs: errors)
    with pytest.raises(RuntimeError, match="Incomplete administrative rule update"):
        update.run(repo=repo)
    assert {str(p): p.read_bytes() for p in repo.rglob("본문.md")} == before
    assert (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes() == selection


@pytest.mark.parametrize("limit", [0, 1])
def test_partial_import_does_not_apply_global_selection(tmp_path, monkeypatch, limit):
    from admrules import import_admrules
    import sys
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).write_text('{"schema_version":999}')
    repo = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["admrules.import_admrules", "--repo", str(repo), "--limit", str(limit)])
    import_admrules.main()
    assert len(list(repo.rglob("본문.md"))) == limit


def test_snapshot_path_swap_preserves_both_identities(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1", name="규칙 A"))
    cache.put_detail("2", detail("2", name="규칙 B").replace(b">123<", b">456<"))
    repo = tmp_path / "out"
    init_repo(repo)
    import_from_cache(repo, commit=True)
    cache.put_detail("3", detail("3", name="규칙 B", issue="20250101"))
    cache.put_detail("4", detail("4", name="규칙 A", issue="20250101").replace(b">123<", b">456<"))
    snapshot.write_current_snapshot([source_row("3"), source_row("4", 행정규칙ID="456")])
    result = snapshot.reconcile_current_snapshot(repo, commit=True)
    assert result == {"snapshot_written": 2, "snapshot_deleted": 2, "snapshot_committed": 1}
    assert subprocess.check_output(["git", "-C", str(repo), "log", "-1", "--format=%s"], text=True).strip() == "build(admrules): 현행 트리 생성"
    assert validate_current_snapshot(repo, cache.CACHE_DIR / snapshot.SNAPSHOT_NAME) == []
    assert snapshot.reconcile_current_snapshot(repo, commit=True)["snapshot_committed"] == 0


@pytest.mark.parametrize('stale_kind', ['name', 'body', 'empty'])
def test_daily_rechecks_changed_cached_y_against_live_detail(tmp_path, monkeypatch, stale_kind):
    from admrules import api_client
    from types import SimpleNamespace
    monkeypatch.setattr(cache, 'CACHE_DIR', tmp_path / 'cache')
    fresh = detail('1')
    cache.put_detail('1', fresh)
    snapshot.write_current_snapshot([source_row('1')])
    repo = tmp_path / 'repo'
    init_repo(repo)
    import_from_cache(repo, commit=True)
    before = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'])
    stale = fresh.replace('금융감독원 규정'.encode(), '오래된 규정'.encode()) if stale_kind == 'name' else fresh.replace('제1조 본문 1'.encode(), b'' if stale_kind == 'empty' else '오래된 본문'.encode())
    cache.put_detail('1', stale)
    monkeypatch.setattr(update, 'fetch_all_current', lambda **kw: [source_row('1')] if kw.get('history') is False else [])
    calls = []
    monkeypatch.setattr(api_client, '_request', lambda url, params: calls.append(params) or SimpleNamespace(content=fresh))
    result = update.run(repo=repo, commit=True, workers=1)
    assert len(calls) == 1
    assert cache.get_detail('1') == fresh
    assert result['committed'] == 0
    assert subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD']) == before


@pytest.mark.parametrize('failure', ['empty', 'network', 'wrong_identity'])
def test_daily_refetch_failure_preserves_published_tree_and_selection(tmp_path, monkeypatch, failure):
    from admrules import api_client
    from types import SimpleNamespace
    monkeypatch.setattr(cache, 'CACHE_DIR', tmp_path / 'cache')
    fresh = detail('1')
    cache.put_detail('1', fresh)
    snapshot.write_current_snapshot([source_row('1')])
    repo = tmp_path / 'repo'
    init_repo(repo)
    import_from_cache(repo, commit=True)
    before = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'])
    files = {str(p): p.read_bytes() for p in repo.rglob('본문.md')}
    selection = (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes()
    cache.put_detail('1', fresh.replace('제1조 본문 1'.encode(), b''))
    monkeypatch.setattr(update, 'fetch_all_current', lambda **kw: [source_row('1')] if kw.get('history') is False else [])
    def request(url, params):
        if failure == 'network':
            raise RuntimeError('network unavailable')
        raw = fresh.replace('제1조 본문 1'.encode(), b'') if failure == 'empty' else fresh.replace('<행정규칙ID>123</행정규칙ID>'.encode(), b'')
        return SimpleNamespace(content=raw)
    monkeypatch.setattr(api_client, '_request', request)
    with pytest.raises(RuntimeError):
        update.run(repo=repo, commit=True, workers=1)
    assert subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD']) == before
    assert {str(p): p.read_bytes() for p in repo.rglob('본문.md')} == files
    assert (cache.CACHE_DIR / snapshot.SNAPSHOT_NAME).read_bytes() == selection


def test_live_same_serial_correction_requires_rebuild(tmp_path, monkeypatch):
    from admrules import api_client
    from types import SimpleNamespace
    monkeypatch.setattr(cache, 'CACHE_DIR', tmp_path / 'cache')
    old = detail('1')
    cache.put_detail('1', old)
    snapshot.write_current_snapshot([source_row('1')])
    repo = tmp_path / 'repo'
    init_repo(repo)
    import_from_cache(repo, commit=True)
    fresh = detail('1', name='정정된 규정').replace('본문 1'.encode(), '정정 본문'.encode())
    cache.put_detail('1', fresh)
    monkeypatch.setattr(update, 'fetch_all_current', lambda **kw: [source_row('1')] if kw.get('history') is False else [])
    calls = []
    monkeypatch.setattr(api_client, '_request', lambda url, params: calls.append(params) or SimpleNamespace(content=fresh))
    with pytest.raises(snapshot.RebuildRequired, match="rebuild required"):
        update.run(repo=repo, commit=True)
    assert '본문 1' in next(repo.rglob('본문.md')).read_text()
    repo = tmp_path / "rebuilt"
    rebuild_repo(repo, monkeypatch)
    assert '정정 본문' in next(repo.rglob('본문.md')).read_text()
    second = update.run(repo=repo, commit=True)
    assert second['committed'] == 0
    assert second['snapshot_refetched'] == 0 and len(calls) == 1


def test_required_body_is_checked_before_any_snapshot_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, 'CACHE_DIR', tmp_path / 'cache')
    cache.put_detail('1', detail('1'))
    snapshot.write_current_snapshot([source_row('1')])
    repo = tmp_path / 'repo'
    import_from_cache(repo)
    before = {str(p): p.read_bytes() for p in repo.rglob('본문.md')}
    cache.put_detail('1', detail('1', name='잘못된 새 경로').replace('제1조 본문 1'.encode(), b''))
    with pytest.raises(RuntimeError, match='body regression'):
        snapshot.reconcile_current_snapshot(repo)
    assert {str(p): p.read_bytes() for p in repo.rglob('본문.md')} == before
    # The publication validator also rejects a previously valid body lost later.
    path = next(repo.rglob('본문.md'))
    path.write_text(path.read_text().replace("본문출처: 'api-text'", "본문출처: 'parsing-failed'"))
    assert any('body regression' in error for error in validate_current_snapshot(repo, cache.CACHE_DIR / snapshot.SNAPSHOT_NAME))


@pytest.mark.parametrize("body", [
    "",
    '<![CDATA[「금융감독원 규정」의 자세한 내용은 상단 메뉴 "<img id="40425753">\n</img>"버튼을 이용하십시오.]]>',
    "금융감독원 규정 자세한 내용은 상단 메뉴 ‘첨부파일’을 이용하십시오.",
])
def test_live_attachment_only_rule_preserves_original_file_links(tmp_path, monkeypatch, body):
    from admrules import api_client, converter
    from types import SimpleNamespace
    monkeypatch.setattr(cache, 'CACHE_DIR', tmp_path / 'cache')
    old = detail('1')
    cache.put_detail('1', old)
    snapshot.write_current_snapshot([source_row('1')])
    repo = tmp_path / 'repo'
    init_repo(repo)
    import_from_cache(repo, commit=True)
    notice = old.replace('제1조 본문 1'.encode(), body.encode())
    assert not converter.has_current_content(notice)
    with_article = notice.replace(b'</AdmRulService>', '<조문내용>제1조 목적</조문내용></AdmRulService>'.encode())
    assert '제1조' in converter.xml_to_markdown(with_article)
    fresh = notice.replace(b'</AdmRulService>', '''<첨부파일>
<첨부파일명>원문.pdf</첨부파일명><첨부파일링크>http://law.go.kr/flDownload.do?flSeq=1</첨부파일링크>
<첨부파일명>원문.hwpx</첨부파일명><첨부파일링크>/LSW/flDownload.do?flSeq=2</첨부파일링크>
</첨부파일></AdmRulService>'''.encode())
    cache.put_detail('1', fresh)
    monkeypatch.setattr(update, 'fetch_all_current', lambda **kw: [source_row('1')] if kw.get('history') is False else [])
    monkeypatch.setattr(api_client, '_request', lambda url, params: SimpleNamespace(content=fresh))
    with pytest.raises(snapshot.RebuildRequired, match="rebuild required"):
        update.run(repo=repo, workers=1, commit=True)
    repo = tmp_path / "rebuilt"
    rebuild_repo(repo, monkeypatch)
    path = next(repo.rglob('본문.md'))
    text = path.read_text()
    assert "본문출처: 'attachment-only'" in text and 'parsing-failed' not in text
    assert '<http://law.go.kr/flDownload.do?flSeq=1>' in text
    assert '<https://www.law.go.kr/LSW/flDownload.do?flSeq=2>' in text
    assert converter.has_current_content(fresh)
    assert validate_frontmatter(path) == []
    assert validate_current_snapshot(repo, cache.CACHE_DIR / snapshot.SNAPSHOT_NAME) == []


def test_weekend_preserves_issued_blobs_backfills_and_projects_once(tmp_path, monkeypatch):
    from admrules.weekend import build_candidate

    def git(repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    published = tmp_path / "published"
    init_repo(published)
    git(published, "commit", "--allow-empty", "-m", "initial commit")
    cache.put_detail("2", detail("2"))
    selection = snapshot.write_current_snapshot([source_row("2")], history_entries=[])
    cache.put_detail("3", detail("3", issue="20250101", status="N"))
    assert import_from_cache(published, commit=True)["committed"] == 2
    snapshot.reconcile_current_snapshot(published, commit=True)
    base = git(published, "rev-parse", "HEAD")
    historical = git(published, "rev-parse", "HEAD~2^{tree}")
    cache.put_detail("2", detail("2", name="정정된 규정"))
    cache.put_detail("1", detail("1", issue="20230101"))
    cache.put_detail("4", detail("4", issue="20260101", code="200404"))
    cache.put_detail("5", detail("5", issue="20260201", code="200404"))
    candidate = tmp_path / "candidate"
    listed = {"1", "4", "5"}
    report = build_candidate(published, candidate, listed)
    assert report["unlisted_unpublished_serials"] == []
    assert git(published, "rev-parse", "HEAD") == base == report["base"]
    assert git(candidate, "rev-parse", "HEAD~4^{tree}") == historical
    assert git(candidate, "log", "--format=%B").count("현행 트리 생성") == 1
    assert git(candidate, "rev-list", "--count", "HEAD") == "7"
    assert "정정된 규정" in next(candidate.rglob("본문.md")).read_text()
    snapshot.require_current_snapshot(candidate, selection)
    again = build_candidate(candidate, tmp_path / "rerun", listed)
    assert again["candidate"] == report["candidate"]
    assert not again["new_serials"]


def test_weekend_rejects_unclassified_history(tmp_path):
    from admrules.weekend import read_history
    init_repo(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "--allow-empty", "-m", "initial commit"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "--allow-empty", "-m", "unknown edit"], check=True)
    with pytest.raises(RuntimeError, match="Unexpected"):
        read_history(tmp_path)


def test_retry_cannot_forget_previous_identity_after_refresh(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from admrules import api_client
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2").replace(b">123<", b">456<"))
    before = snapshot.write_current_snapshot([source_row("1"), source_row("2", 행정규칙ID="456")])
    live = detail("2", status="N").replace(b">123<", b">789<")
    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=live))
    attempt = fetch_cache.retry_source_change(snapshot.write_current_snapshot)
    with pytest.raises(RuntimeError, match="Supplemental admrule identity mismatch"):
        attempt([source_row("1")], history_entries=[])
    assert snapshot.load_current_snapshot() == before


def test_same_serial_list_correction_refreshes_even_when_tree_matches_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from admrules import api_client
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    cache.put_detail("1", detail("1"))
    repo = tmp_path / "repo"
    init_repo(repo)
    import_from_cache(repo, commit=True)
    corrected = detail("1", name="새 명칭")
    monkeypatch.setattr(api_client, "_request", lambda *args: SimpleNamespace(content=corrected))
    selection = snapshot.write_current_snapshot([source_row("1", 행정규칙명="새 명칭")], repo=repo)
    assert cache.get_detail("1") == corrected
    with pytest.raises(snapshot.RebuildRequired):
        snapshot.require_current_snapshot(repo, selection)


@pytest.mark.parametrize("weekend_run", [False, True])
def test_review_uses_verified_inventory_and_never_moves_main(tmp_path, monkeypatch, weekend_run):
    import sys
    from admrules import weekend

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    repo = tmp_path / "repo"
    init_repo(repo)
    weekend.git(repo, "commit", "--allow-empty", "-m", "initial commit")
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot([source_row("1")])
    import_from_cache(repo, commit=True)
    base = weekend.git(repo, "rev-parse", "HEAD")
    cache.put_detail("1", detail("1", name="정정"))
    monkeypatch.setattr(update, "fetch_all_current", lambda **kw: [source_row("1")])
    monkeypatch.setattr("admrules.api_client.get_admrule_detail", lambda serial, **kw: cache.get_detail(serial))
    monkeypatch.setattr(weekend, "is_weekend", lambda: weekend_run)
    calls = []

    def refresh(**kwargs):
        calls.append(kwargs)
        cache.put_detail("1", detail("1", name="원천 재확인"))
        snapshot.write_current_snapshot([source_row("1")])
        return {"1"}

    monkeypatch.setattr(fetch_cache, "refresh", refresh)
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setattr(sys, "argv", ["admrules.update", "--repo", str(repo), "--commit", "--review-dir", str(out)])
    update.main()
    report = json.loads((out / "review/report.json").read_text())
    assert report["status"] == "candidate"
    assert report["writes"] and report["removals"]
    assert "원천 재확인" in report["writes"][0]
    assert len(calls) == 1 and calls[0]["verify_current"] and calls[0]["published_repo"] == repo
    assert (out / "review/candidate.bundle").exists()
    assert (tmp_path / "outputs").read_text().strip() == f"review={report['status']}"
    assert weekend.git(repo, "rev-parse", "HEAD") == base
    assert not weekend.git(repo, "status", "--porcelain")
    weekend.git(repo, "bundle", "verify", str(out / "review/candidate.bundle"))
    assert validate_current_snapshot(out / "candidate", cache.CACHE_DIR / snapshot.SNAPSHOT_NAME) == []


def test_weekday_review_only_expands_a_rebuild_and_propagates_failed_refresh(tmp_path, monkeypatch):
    from admrules import weekend

    repo, review = tmp_path / "repo", tmp_path / "review"
    monkeypatch.setattr(weekend, "is_weekend", lambda: False)
    monkeypatch.setattr(update, "run", lambda **kwargs: {"committed": 1})

    def failed_refresh(**kwargs):
        raise RuntimeError("Incomplete inventory")

    monkeypatch.setattr(fetch_cache, "refresh", failed_refresh)
    assert update._run_with_review(repo, review, workers=1, days=14) == {"committed": 1}

    def needs_rebuild(**kwargs):
        raise snapshot.RebuildRequired("changed current tree")

    monkeypatch.setattr(update, "run", needs_rebuild)
    with pytest.raises(RuntimeError, match="Incomplete inventory"):
        update._run_with_review(repo, review, workers=1, days=14)
    assert not review.exists()


def test_korean_weekend_boundaries(monkeypatch):
    from datetime import datetime, timezone
    from admrules import weekend

    for instant, expected in [("2026-12-11T14:59", False), ("2026-12-11T15:00", True),
                              ("2026-12-13T14:59", True), ("2026-12-13T15:00", False)]:
        class Clock:
            @staticmethod
            def now(zone):
                return datetime.fromisoformat(instant).replace(tzinfo=timezone.utc).astimezone(zone)
        monkeypatch.setattr(weekend, "datetime", Clock)
        assert weekend.is_weekend() is expected


def test_replay_keeps_case_only_renames_on_case_insensitive_hosts(tmp_path):
    from admrules.weekend import Revision, _replay, git, read_history
    init_repo(tmp_path)
    git(tmp_path, "config", "core.ignorecase", "true")
    git(tmp_path, "commit", "--allow-empty", "-m", "initial commit")
    root = git(tmp_path, "rev-parse", "HEAD")
    events = [
        Revision(10800, serial, "123", f"훈령\n\n행정규칙일련번호: {serial}\n행정규칙ID: 123",
                 f"기관/훈령/{name}/본문.md", git(tmp_path, "hash-object", "-w", "--stdin", data=serial.encode()))
        for serial, name in [("1", "ip-desk"), ("2", "IP-DESK")]
    ]
    _replay(tmp_path, root, events)
    assert read_history(tmp_path) == (root, events)


def test_weekend_discovers_old_revision_even_if_current_tree_matches(tmp_path, monkeypatch):
    import sys
    from admrules import weekend

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    repo = tmp_path / "repo"
    init_repo(repo)
    weekend.git(repo, "commit", "--allow-empty", "-m", "initial commit")
    cache.put_detail("2", detail("2"))
    snapshot.write_current_snapshot([source_row("2")])
    import_from_cache(repo, commit=True)
    base = weekend.git(repo, "rev-parse", "HEAD")
    cache.put_detail("1", detail("1", issue="20210101", status="N"))
    # A reused runner may also have a withdrawn, never-published version of
    # the same issue. It must not change the history built from this inventory.
    cache.put_detail("9", detail("9"))
    cache.prune_details({"1", "2"})
    monkeypatch.setattr(weekend, "is_weekend", lambda: True)
    monkeypatch.setattr(fetch_cache, "refresh", lambda **kw: {"1", "2"})
    monkeypatch.setattr(update, "fetch_all_current", lambda **kw: pytest.fail("unexpected second inventory"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    out = tmp_path / "result"
    monkeypatch.setattr(sys, "argv", ["admrules.update", "--repo", str(repo), "--commit", "--review-dir", str(out)])
    update.main()
    report = json.loads((out / "review/report.json").read_text())
    assert report["new_serials"] == ["1"]
    assert report["unlisted_unpublished_serials"] == ["9"]
    assert cache.get_detail("9") == detail("9")
    assert weekend.git(out / "candidate", "rev-list", "--count", "HEAD") == "3"
    assert report["changes"] == []
    assert report["snapshot_committed"] == 0
    assert weekend.git(repo, "rev-parse", "HEAD") == base


def test_weekend_recovers_unchecked_out_history_from_partial_clone(tmp_path, monkeypatch):
    from admrules.weekend import build_candidate, git

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    source = tmp_path / "source"
    init_repo(source)
    git(source, "config", "uploadpack.allowFilter", "true")
    git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(source, "commit", "--allow-empty", "-m", "initial commit")
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2", issue="20250101"))
    snapshot.write_current_snapshot([source_row("2")], history_entries=[])
    import_from_cache(source, commit=True)
    published = tmp_path / "published"
    git(source, "clone", "--filter=blob:none", source.as_uri(), str(published))
    # A subsequent checkout with fetch-depth=0 still lacks old, unmodified blobs.
    git(published, "fetch", "--no-tags", "origin")
    missing = ("rev-list", "--objects", "--no-object-names", "--missing=print", "HEAD")
    assert "?" in git(published, *missing)
    base = git(published, "rev-parse", "HEAD")
    cache.put_detail("2", detail("2", name="정정", issue="20250101"))
    candidate = tmp_path / "candidate"
    report = build_candidate(published, candidate, {"2"})
    assert report["base"] == git(published, "rev-parse", "HEAD") == base
    assert not git(published, "status", "--porcelain")
    assert "?" not in git(candidate, *missing)
    assert git(candidate, "rev-parse", "HEAD~2^{tree}") == git(source, "rev-parse", "HEAD~1^{tree}")
    assert "정정" in next(candidate.rglob("본문.md")).read_text()


def test_weekend_rechecks_current_body_even_without_changed_metadata(tmp_path, monkeypatch):
    from admrules import api_client
    from types import SimpleNamespace

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    repo = tmp_path / "repo"
    init_repo(repo)
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2", issue="20230101", status="N"))
    import_from_cache(repo, commit=True)
    corrected = detail("1", status="N").replace("본문 1".encode(), "정정된 본문".encode())
    quota = []
    monkeypatch.setattr(api_client, "record_requests", lambda count, **kw: quota.append(count))
    headroom = []
    monkeypatch.setattr(fetch_cache, "ensure_headroom", lambda expected_requests, **kw: headroom.append(expected_requests))
    calls = []
    monkeypatch.setattr(api_client.requests, "get", lambda url, params, timeout: calls.append(params["ID"]) or
                        SimpleNamespace(content=corrected, status_code=200, raise_for_status=lambda: None))
    monkeypatch.setattr(fetch_cache, "fetch_all_current", lambda **kw: [source_row("1")] if kw.get("history") is False
                        else [source_row("1"), source_row("2", 현행연혁구분="연혁")])
    fetch_cache.refresh(published_repo=repo, workers=1, skip_quota_check=True)
    assert not calls
    fetch_cache.refresh(published_repo=repo, workers=1, verify_current=True)
    assert headroom == [1, 1]
    assert quota == [1]
    assert snapshot.load_current_snapshot()["conflicts"] == [
        {"id": "123", "serial": "1", "reason": "current_list_detail_disagreement"}]
    assert calls == ["1"]
    assert cache.get_detail("1") == corrected
    with pytest.raises(snapshot.RebuildRequired):
        snapshot.require_current_snapshot(repo, snapshot.load_current_snapshot())


@pytest.mark.parametrize("full_check", [False, True])
def test_recheck_unpublished_future_revision_before_import(tmp_path, monkeypatch, full_check):
    from types import SimpleNamespace

    from admrules import api_client, checkpoint, weekend

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(checkpoint, "CHECKPOINT_FILE", tmp_path / "checkpoint.json")
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *a, **kw: None)
    repo = tmp_path / "repo"
    init_repo(repo)
    weekend.git(repo, "commit", "--allow-empty", "-m", "initial commit")
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2", issue="20230101", status="N"))
    import_from_cache(repo, commit=True)
    base = weekend.git(repo, "rev-parse", "HEAD")
    # nw=1 also includes future revisions classified as history.
    rows = [source_row("1"), source_row("2", 현행연혁구분="연혁"),
            source_row("3", 현행연혁구분="연혁", 발령일자="20241201", 시행일자="20990101")]
    stale = detail("3", issue="20241201", effective="20990101", status="N")
    cache.put_detail("3", stale)
    fresh = stale.replace("본문 3".encode(), "정정된 본문".encode())
    calls = []

    def request(url, params):
        serial = params["ID"]
        calls.append(serial)
        return SimpleNamespace(content={"1": detail("1"), "3": fresh}[serial])

    monkeypatch.setattr(api_client, "_request", request)
    monkeypatch.setattr(fetch_cache, "fetch_all_current", lambda **kw: rows)
    monkeypatch.setattr(update, "fetch_all_current", lambda **kw: rows)
    if full_check:
        monkeypatch.setattr(weekend, "is_weekend", lambda: True)
        update._run_with_review(repo, tmp_path / "review", workers=1, days=14)
        candidate = tmp_path / "review/candidate"
        path = next(candidate.rglob("본문.md")).relative_to(candidate).as_posix()
        assert "정정된 본문" in weekend.git(candidate, "show", f"HEAD^:{path}")
    else:
        with pytest.raises(snapshot.RebuildRequired):
            update.run(repo=repo, commit=True, workers=1)
    assert calls.count("3") == 1 and "2" not in calls
    assert cache.get_detail("3") == fresh
    assert snapshot.load_current_snapshot()["rules"] == {"123": "1"}
    assert weekend.git(repo, "rev-parse", "HEAD") == base


@pytest.mark.parametrize("entrypoint", ["fetch", "update"])
@pytest.mark.parametrize("second", ["recovered", "unavailable", "timeout", "wrong_serial", "malformed", "api_error"])
def test_omitted_current_rule_needs_two_explicit_no_results(tmp_path, monkeypatch, entrypoint, second):
    from types import SimpleNamespace
    from xml.etree import ElementTree

    from admrules import api_client

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    rows = [source_row("1")]
    cache.put_detail("1", detail("1"))
    original = detail("2", name="두번째 규정").replace(b">123<", b">456<")
    cache.put_detail("2", original)
    previous = snapshot.write_current_snapshot(rows + [source_row("2", 행정규칙ID="456")])
    module = fetch_cache if entrypoint == "fetch" else update
    monkeypatch.setattr(module, "fetch_all_current", lambda **kwargs: rows)
    missing = "<Law>일치하는 행정규칙이 없습니다.</Law>".encode()
    responses = iter([missing, {"recovered": original, "unavailable": missing, "timeout": TimeoutError(),
                                "wrong_serial": detail("3"), "malformed": b"<Law>",
                                "api_error": "<Law><result>실패</result></Law>".encode()}[second]])
    calls = []

    def request(url, params):
        if params["ID"] == "1":
            return SimpleNamespace(content=detail("1"))
        calls.append(params["ID"])
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return SimpleNamespace(content=response)

    monkeypatch.setattr(api_client, "_request", request)
    monkeypatch.setattr(api_client, "BACKOFF_BASE_SECONDS", 0)
    run = (lambda: fetch_cache.refresh(skip_quota_check=True)) if entrypoint == "fetch" else (
        lambda: update.run(repo=tmp_path / "out", workers=1))
    if second in {"recovered", "unavailable"}:
        run()
        selection = snapshot.load_current_snapshot()
        if second == "recovered":
            assert selection["rules"] == previous["rules"]
            assert not selection["excluded"]
            assert (cache.CACHE_DIR / "2.xml").read_bytes() == original
        else:
            assert selection["rules"] == {"123": "1"}
            assert selection["excluded"] == [{"id": "456", "serial": "2", "reason": "live_detail_no_result"}]
    else:
        with pytest.raises({"timeout": TimeoutError, "malformed": ElementTree.ParseError}.get(second, RuntimeError)):
            run()
        assert snapshot.load_current_snapshot() == previous
        assert not (cache.CACHE_DIR / "retired").exists()
    assert calls == ["2", "2"]
    assert cache.get_detail("2") == original


@pytest.mark.parametrize("same_identity", [True, False])
def test_history_listing_blocks_exclusion_even_if_omitted_from_current(tmp_path, monkeypatch, same_identity):
    from types import SimpleNamespace
    from admrules import api_client

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(api_client, "BACKOFF_BASE_SECONDS", 0)
    rows = [source_row("1")]
    cache.put_detail("1", detail("1"))
    previous = snapshot.write_current_snapshot(rows)
    identity = "123" if same_identity else "456"
    xml = detail("2", issue="20240201").replace(b">123<", f">{identity}<".encode())
    cache.put_detail("2", xml)
    history = [source_row("2", 행정규칙ID=identity, 발령일자="20240201", 현행연혁구분="연혁")]
    missing = "<Law>일치하는 행정규칙이 없습니다.</Law>".encode()
    monkeypatch.setattr(api_client, "_request", lambda url, params: SimpleNamespace(
        content=missing if params["ID"] == "2" else detail("1")))
    with pytest.raises(api_client.NoResultError):
        snapshot.write_current_snapshot(rows, history_entries=history)
    assert snapshot.load_current_snapshot() == previous
    assert cache.get_detail("2") == xml


def test_different_withdrawals_on_consecutive_inventories(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from admrules import api_client, checkpoint

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(checkpoint, "CHECKPOINT_FILE", tmp_path / "checkpoint.json")
    monkeypatch.setattr(api_client, "BACKOFF_BASE_SECONDS", 0)
    monkeypatch.setattr(fetch_cache, "record_requests", lambda *a, **kw: None)
    waits = []
    monkeypatch.setattr(fetch_cache, "sleep", waits.append)
    monkeypatch.setattr(fetch_cache, "committed_serials", lambda repo: {"1"})
    rows = [source_row("1")]
    cache.put_detail("1", detail("1"))
    snapshot.write_current_snapshot(rows)
    for serial in ("2", "3"):
        cache.put_detail(serial, detail(serial, status="N"))
    history = iter([rows + [source_row(s, 현행연혁구분="연혁")] for s in ("2", "3")] + [rows])

    def inventory(**kwargs):
        assert not (cache.CACHE_DIR / "retired").exists()
        return next(history) if kwargs.get("history", True) else rows

    monkeypatch.setattr(fetch_cache, "fetch_all_current", inventory)
    missing = "<Law>일치하는 행정규칙이 없습니다.</Law>".encode()
    monkeypatch.setattr(api_client, "_request", lambda url, params: SimpleNamespace(
        content=detail("1") if params["ID"] == "1" else missing))
    assert fetch_cache.refresh(published_repo=tmp_path / "repo", workers=1, skip_quota_check=True) == {"1"}
    assert len(waits) == 2 and 0 < waits[0] < waits[1]
    assert checkpoint.get_processed_serials() == set()
    assert snapshot.load_current_snapshot()["rules"] == {"123": "1"}
    for serial in ("2", "3"):
        assert (cache.CACHE_DIR / "retired" / f"{serial}.xml").read_bytes() == detail(serial, status="N")


def test_daily_window_cannot_hide_listed_history(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from admrules import api_client

    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(api_client, "BACKOFF_BASE_SECONDS", 0)
    monkeypatch.setattr(fetch_cache, "sleep", lambda _: None)
    rows = [source_row("1")]
    older = source_row("2", 행정규칙ID="456")
    cache.put_detail("1", detail("1"))
    cache.put_detail("2", detail("2", issue="20210101").replace(b">123<", b">456<"))
    previous = snapshot.write_current_snapshot(rows + [older])
    history_checks = []

    def inventory(**kwargs):
        if "date_range" in kwargs:
            return []
        if not kwargs.get("history", True):
            return rows
        history_checks.append(True)
        return rows + [{**older, "현행연혁구분": "연혁"}]

    monkeypatch.setattr(update, "fetch_all_current", inventory)
    monkeypatch.setattr(api_client, "_request", lambda url, params: SimpleNamespace(
        content="<Law>일치하는 행정규칙이 없습니다.</Law>".encode()))
    with pytest.raises(api_client.NoResultError, match="still listed"):
        update.run(repo=tmp_path / "out", workers=1)
    assert len(history_checks) == 2
    assert snapshot.load_current_snapshot() == previous
    assert not (tmp_path / "out").exists()
