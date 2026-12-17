from __future__ import annotations

from pathlib import Path

import pytest

from conftest import make_source
from sie.errors import BusinessError
from sie.repositories import sources as sources_repo
from sie.sources.csv_import import import_csv


def test_csv_import_valid_invalid_duplicate(conn, clock, settings, tmp_path: Path):
    with pytest.raises(BusinessError):
        import_csv(conn, clock=clock, source_key="jd_csv", path=tmp_path / "x.csv")
    make_source(conn, clock, key="jd_csv", kind="csv")
    path = tmp_path / "jd.csv"
    path.write_text(
        "external_id,title,body,company,author_name,source_url\n"
        "jd1,Data Engineer,We need a data engineer to build pipelines.,Acme,Acme HR,https://jobs/1\n"
        "jd2,Missing body,,Acme,Acme HR,https://jobs/2\n"
        "jd3,Analyst,We need an analyst for reporting.,Acme,Acme HR,https://jobs/3\n"
        "jd1,Duplicate,We need a data engineer to build pipelines.,Acme,Acme HR,https://jobs/1\n",
        encoding="utf-8",
    )
    dry = import_csv(conn, clock=clock, source_key="jd_csv", path=path, settings=settings, dry_run=True)
    assert dry.status == "dry_run"
    assert sources_repo.list_raw_signals(conn) == []
    assert sources_repo.list_source_runs(conn) == []

    stats = import_csv(conn, clock=clock, source_key="jd_csv", path=path, settings=settings)
    assert stats.fetched == 4
    assert stats.inserted == 2
    assert stats.duplicate == 1
    assert stats.error_count == 1
    assert stats.status == "partial"
    errors = stats.errors
    assert errors and "line 3" in errors[0]
    assert len(sources_repo.list_source_runs(conn)) == 1


def test_csv_import_blocks_reserved_test_urls_in_production(conn, clock, settings, tmp_path: Path):
    from dataclasses import replace

    production = replace(settings, dataset="production")
    make_source(conn, clock, key="jd_csv", kind="csv")
    path = tmp_path / "mixed.csv"
    path.write_text(
        "external_id,title,body,source_url\n"
        "jd1,Fixture,We need a tool for fixture case 1.,https://jobs.example/jd/1\n"
        "jd2,Real buyer,We need an analyst to build a reporting dashboard.,https://jobs.acme.cn/2\n",
        encoding="utf-8",
    )
    stats = import_csv(conn, clock=clock, source_key="jd_csv", path=path, settings=production)
    assert stats.fetched == 2
    assert stats.inserted == 1
    assert stats.test_data_blocked == 1
    assert stats.error_count == 1
    assert stats.status == "partial"
    assert "test-data" in stats.errors[0]
    rows = sources_repo.list_raw_signals(conn)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://jobs.acme.cn/2"

    only_test = tmp_path / "fixture.csv"
    only_test.write_text(
        "external_id,title,body,source_url\n"
        "jd3,Fixture,We need a tool for fixture case 3.,https://jobs.example/jd/3\n",
        encoding="utf-8",
    )
    blocked = import_csv(conn, clock=clock, source_key="jd_csv", path=only_test, settings=production)
    assert blocked.inserted == 0
    assert blocked.test_data_blocked == 1
    assert blocked.status == "failed"


def test_csv_import_allows_reserved_test_urls_in_test_dataset(conn, clock, settings, tmp_path: Path):
    make_source(conn, clock, key="jd_csv", kind="csv")
    path = tmp_path / "fixture.csv"
    path.write_text(
        "external_id,title,body,source_url\n"
        "jd1,Fixture,We need a tool for fixture case 1.,https://jobs.example/jd/1\n",
        encoding="utf-8",
    )
    stats = import_csv(conn, clock=clock, source_key="jd_csv", path=path, settings=settings)
    assert stats.inserted == 1
    assert stats.test_data_blocked == 0
    assert stats.status == "ok"
