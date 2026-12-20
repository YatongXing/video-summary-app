"""Unit tests for tasks._asr_used determination without requiring PostgreSQL."""

from app import tasks


class _Result:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows if rows is not None else []

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class _StubConnection:
    def __init__(self, *, asr_call=None, assets=None):
        self.asr_call = asr_call
        self.assets = assets if assets is not None else []
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append((sql, params))
        if "FROM model_calls" in sql:
            return _Result(row=self.asr_call)
        if "FROM media_assets" in sql:
            return _Result(rows=self.assets)
        raise AssertionError(f"Unexpected SQL: {sql}")


def _task(**overrides):
    base = {
        "id": "00000000-0000-0000-0000-000000000001",
        "input_kind": "LOCAL",
        "bilibili_evidence": "FULL_MEDIA",
        "bilibili_transcript": None,
    }
    base.update(overrides)
    return base


def test_platform_subtitles_returns_false_without_queries():
    conn = _StubConnection(asr_call={"1": 1}, assets=[{"asset_kind": "ORIGINAL", "has_audio": True}])
    assert tasks._asr_used(conn, _task(input_kind="BILIBILI", bilibili_evidence="PLATFORM_SUBTITLES")) is False
    assert conn.queries == []


def test_audio_only_returns_true_without_queries():
    conn = _StubConnection()
    assert tasks._asr_used(conn, _task(input_kind="BILIBILI", bilibili_evidence="AUDIO_ONLY")) is True
    assert conn.queries == []


def test_bilibili_transcript_present_returns_true_without_queries():
    conn = _StubConnection()
    assert tasks._asr_used(conn, _task(input_kind="BILIBILI", bilibili_transcript=[{"text": "hi"}])) is True
    assert conn.queries == []


def test_model_call_asr_record_returns_true_without_asset_query():
    conn = _StubConnection(asr_call={"1": 1})
    assert tasks._asr_used(conn, _task()) is True
    assert len(conn.queries) == 1
    assert "FROM model_calls" in conn.queries[0][0]


def test_bilibili_full_media_with_subtitle_asset_returns_false():
    conn = _StubConnection(
        assets=[
            {"asset_kind": "ORIGINAL", "has_audio": True},
            {"asset_kind": "BILIBILI_SUBTITLES", "has_audio": False},
        ]
    )
    assert tasks._asr_used(conn, _task(input_kind="BILIBILI", bilibili_evidence="FULL_MEDIA")) is False


def test_local_full_media_with_audio_returns_true():
    conn = _StubConnection(assets=[{"asset_kind": "ORIGINAL", "has_audio": True}])
    assert tasks._asr_used(conn, _task(input_kind="LOCAL")) is True


def test_local_full_media_without_audio_returns_false():
    conn = _StubConnection(assets=[{"asset_kind": "ORIGINAL", "has_audio": False}])
    assert tasks._asr_used(conn, _task(input_kind="LOCAL")) is False


def test_cleaned_up_assets_without_asr_call_returns_false():
    conn = _StubConnection(asr_call=None, assets=[])
    assert tasks._asr_used(conn, _task(input_kind="LOCAL")) is False
