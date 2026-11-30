import gzip
import multiprocessing
import os
import tracemalloc
from datetime import UTC, datetime, timedelta

import pytest

from app.logstore.maintenance import Maintenance
from app.logstore.query import LogFilter, QueryError, parse_query
from app.logstore.reader import Budget, CursorError, LogReader, full
from app.logstore.redact import redact
from app.logstore.schema import MAX_LINE_BYTES, build_record, encode
from app.logstore.sections import Kind, Level, Section, section_for_action, section_for_module
from app.logstore.segments import INDEX, PLAIN, SEALED, list_segments, load_index, stream_dir
from app.logstore.writer import StreamWriter, WriteFailed

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
RETENTION = {Kind.AUDIT: 365, Kind.APP: 90, Kind.ACCESS: 90}


def record(message, *, section=Section.AUTH, kind=Kind.AUDIT, ts=NOW, level=Level.INFO, **fields):
    return build_record(section, kind, level, message, ts=ts, **fields)


def writer(root, *, section=Section.AUTH, kind=Kind.AUDIT, max_bytes=10_000, at=NOW):
    return StreamWriter(stream_dir(root, section, kind), max_bytes, fsync=False, clock=lambda: at)


def everything(root, flt=None, *, limit=7, **budget):
    reader = LogReader(root)
    flt = flt or LogFilter.build()
    items, cursor = [], None
    for _ in range(10_000):
        page = reader.search(flt, limit=limit, cursor=cursor, budget=Budget(**budget))
        items += page.items
        if not (cursor := page.next_cursor):
            return items
    raise AssertionError("paging does not terminate")


def messages(items):
    return [item["message"] for item in items]


def test_sections_resolve_by_longest_prefix():
    assert section_for_module("app.modules.api_keys.service") is Section.API_KEYS
    assert section_for_module("voice_ollama.llm.api") is Section.LLM
    assert section_for_module("voice_ollama.core.runtime") is Section.OLLAMA
    assert section_for_module("app.runtime.monitor") is Section.OLLAMA
    assert section_for_module("httpx") is Section.CORE
    assert section_for_action("api_key.created") is Section.API_KEYS
    assert section_for_action("nonsense.thing") is Section.CORE


def test_rolls_by_size_and_day_with_strictly_increasing_timestamps(tmp_path):
    out = writer(tmp_path, max_bytes=600)
    out.append([record(f"m{i}") for i in range(10)])
    tomorrow = NOW + timedelta(days=1)
    writer(tmp_path, max_bytes=600, at=tomorrow).append([record("next", ts=tomorrow)])
    segments = list_segments(out.directory)
    assert len({s.day for s in segments}) == 2 and len(segments) > 2
    assert all((out.directory / f"{s.stem}{PLAIN}").stat().st_size <= 600 for s in segments)
    items = everything(tmp_path)
    assert messages(items) == ["next", *(f"m{i}" for i in reversed(range(10)))]
    stamps = [item["ts"] for item in items]
    assert stamps == sorted(set(stamps), reverse=True)


def test_files_and_directories_are_private(tmp_path):
    out = writer(tmp_path)
    out.append([record("a")])
    assert out.directory.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in out.directory.iterdir())


def _write_many(root, worker):
    out = writer(root, max_bytes=4000)
    for i in range(150):
        out.append([record(f"{worker}-{i}", details={"pad": "x" * 50})])


def test_concurrent_processes_never_lose_or_mix_lines(tmp_path):
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_write_many, args=(tmp_path, n)) for n in range(4)]
    for process in workers:
        process.start()
    for process in workers:
        process.join(60)
        assert process.exitcode == 0
    items = everything(tmp_path, limit=200)
    assert len(items) == 600 and len(set(messages(items))) == 600
    assert len({item["ts"] for item in items}) == 600


def test_partial_and_corrupt_lines_are_isolated(tmp_path):
    out = writer(tmp_path)
    out.append([record("first")])
    path = out.directory / f"{list_segments(out.directory)[0].stem}{PLAIN}"
    with path.open("ab") as handle:
        handle.write(b"garbage\n")
        handle.write(encode({"message": "torn"}, 1)[:20])
    assert messages(everything(tmp_path)) == ["first"]
    out.append([record("second")])
    page = LogReader(tmp_path).search(LogFilter.build(), limit=10, budget=Budget())
    assert messages(page.items) == ["second", "first"] and page.skipped >= 1


def test_oversized_entries_are_capped_and_foreign_long_lines_skipped(tmp_path):
    out = writer(tmp_path, max_bytes=10_000_000)
    out.append([record("a"), record("big", details={str(i): "y" * 40_000 for i in range(20)}), record("c")])
    items = everything(tmp_path)
    assert messages(items) == ["c", "big", "a"] and items[1]["truncated"]
    path = out.directory / f"{list_segments(out.directory)[0].stem}{PLAIN}"
    assert max(len(line) for line in path.read_bytes().splitlines()) <= MAX_LINE_BYTES
    with path.open("ab") as handle:
        handle.write(b"z" * (MAX_LINE_BYTES * 3) + b"\n")
    out.append([record("d")])
    assert messages(everything(tmp_path)) == ["d", "c", "big", "a"]


def test_failed_write_leaves_no_partial_data(tmp_path, monkeypatch):
    out = writer(tmp_path)
    out.append([record("kept")])
    monkeypatch.setattr(os, "write", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left")))
    with pytest.raises(WriteFailed) as failure:
        out.append([record("lost")])
    monkeypatch.undo()
    assert failure.value.written == 0 and messages(everything(tmp_path)) == ["kept"]


def _fill(tmp_path, count=2000, **options):
    out = writer(tmp_path, max_bytes=300_000, **options)
    for start in range(0, count, 100):
        out.append([record(f"m{i}", details={"i": i, "pad": "p" * 200}) for i in range(start, start + 100)])
    return out


def test_sealing_compresses_without_changing_results(tmp_path):
    out = _fill(tmp_path)
    before = everything(tmp_path, limit=200)
    Maintenance(tmp_path, RETENTION).run_once(NOW)
    segments = list_segments(out.directory)
    assert [s.sealed for s in segments[:-1]] == [True] * (len(segments) - 1) and segments[-1].plain
    sealed = segments[0].stem
    assert len(load_index(out.directory, sealed).blocks) > 1
    assert gzip.decompress((out.directory / f"{sealed}{SEALED}").read_bytes()).startswith(b'{"ts":')
    assert everything(tmp_path, limit=200) == before
    assert everything(tmp_path, limit=33) == before
    (out.directory / f"{sealed}{INDEX}").unlink()
    assert everything(tmp_path, limit=200) == before


def test_cursor_survives_rotation_and_compression(tmp_path):
    out = _fill(tmp_path, 1000)
    reader = LogReader(tmp_path)
    first = reader.search(LogFilter.build(), limit=150, budget=Budget())
    out.append([record("late")])
    Maintenance(tmp_path, RETENTION).run_once(NOW + timedelta(days=2))
    assert all(s.sealed for s in list_segments(out.directory))
    cursor, seen = first.next_cursor, messages(first.items)
    while cursor:
        page = reader.search(LogFilter.build(), limit=150, cursor=cursor, budget=Budget())
        seen += messages(page.items)
        cursor = page.next_cursor
    assert seen == [f"m{i}" for i in reversed(range(1000))]


def test_scan_budget_returns_partial_pages_that_still_progress(tmp_path):
    _fill(tmp_path, 1500)
    Maintenance(tmp_path, RETENTION).run_once(NOW)
    flt = LogFilter.build(query="details.i:3")
    page = LogReader(tmp_path).search(flt, limit=10, budget=Budget(max_bytes=1))
    assert page.partial and page.next_cursor and page.searched_to
    assert messages(everything(tmp_path, flt, max_bytes=100_000)) == ["m3"]


def test_time_range_opens_only_relevant_segments(tmp_path):
    for days in range(5, 0, -1):
        at = NOW - timedelta(days=days)
        writer(tmp_path, at=at).append([record(f"d{days}", ts=at)])
    Maintenance(tmp_path, RETENTION).run_once(NOW)
    flt = LogFilter.build(start=NOW - timedelta(days=3, hours=1), end=NOW - timedelta(days=1, hours=1))
    assert messages(everything(tmp_path, flt)) == ["d2", "d3"]
    oldest = list_segments(stream_dir(tmp_path, Section.AUTH, Kind.AUDIT))[0]
    (stream_dir(tmp_path, Section.AUTH, Kind.AUDIT) / f"{oldest.stem}{SEALED}").chmod(0)
    assert messages(everything(tmp_path, flt)) == ["d2", "d3"]


def test_reading_large_files_uses_bounded_memory(tmp_path):
    _fill(tmp_path, 6000)
    tracemalloc.start()
    page = LogReader(tmp_path).search(LogFilter.build(query="details.i:1"), limit=5, budget=Budget())
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert messages(page.items) == ["m1"] and peak < 1_000_000


def test_streams_merge_newest_first(tmp_path):
    for i in range(30):
        section = (Section.AUTH, Section.USERS, Section.LLM)[i % 3]
        at = NOW + timedelta(seconds=i)
        writer(tmp_path, section=section).append([record(f"m{i}", section=section, ts=at)])
    assert messages(everything(tmp_path, limit=4)) == [f"m{i}" for i in reversed(range(30))]


def test_retention_depends_on_kind(tmp_path):
    old = NOW - timedelta(days=120)
    for kind in Kind:
        writer(tmp_path, kind=kind, at=old).append([record(kind.value, kind=kind, ts=old)])
    Maintenance(tmp_path, RETENTION).run_once(NOW)
    assert messages(everything(tmp_path)) == ["audit"]
    Maintenance(tmp_path, RETENTION).run_once(NOW + timedelta(days=300))
    assert everything(tmp_path) == []
    assert not list(tmp_path.rglob(f"*{INDEX}"))


def test_interrupted_sealing_is_completed_without_duplicates(tmp_path, monkeypatch):
    out = _fill(tmp_path, 300)
    expected = everything(tmp_path, limit=200)
    real = os.replace

    def crash_on_data(source, target):
        if str(target).endswith(SEALED):
            raise OSError("crash")
        real(source, target)

    monkeypatch.setattr(os, "replace", crash_on_data)
    with pytest.raises(ExceptionGroup):
        Maintenance(tmp_path, RETENTION).run_once(NOW + timedelta(days=1))
    monkeypatch.undo()
    assert everything(tmp_path, limit=200) == expected
    Maintenance(tmp_path, RETENTION).run_once(NOW + timedelta(days=1))
    assert everything(tmp_path, limit=200) == expected
    assert not list(out.directory.glob("*.tmp")) and all(s.sealed for s in list_segments(out.directory))


def test_tail_has_no_gaps_across_streams_limits_and_new_streams(tmp_path):
    auth = writer(tmp_path, max_bytes=500)
    auth.append([record("old")])
    reader = LogReader(tmp_path)
    flt = LogFilter.build()
    after = reader.search(flt, limit=5, budget=Budget()).tail_cursor
    auth.append([record(f"a{i}") for i in range(5)])
    late = NOW - timedelta(minutes=5)
    writer(tmp_path, section=Section.LLM).append([record("new-stream", section=Section.LLM, ts=late)])
    seen = []
    for _ in range(10):
        page = reader.tail(flt, after=after, limit=2, budget=Budget())
        after = page.tail_cursor
        seen += messages(page.items)
    assert sorted(seen) == sorted(["new-stream", *(f"a{i}" for i in range(5))])
    Maintenance(tmp_path, RETENTION).run_once(NOW + timedelta(days=2))
    auth.append([record("after-seal")])
    assert messages(reader.tail(flt, after=after, limit=10, budget=Budget()).items) == ["after-seal"]


def test_tail_ignores_a_segment_that_is_still_empty(tmp_path):
    out = writer(tmp_path)
    out.append([record("old")])
    (out.directory / f"20261126-0002{PLAIN}").touch()
    (out.directory / ".lock").write_bytes(b"not-a-number")
    reader = LogReader(tmp_path)
    after = reader.tail_cursor(LogFilter.build())
    assert reader.tail(LogFilter.build(), after=after, limit=10, budget=Budget()).items == []
    out.append([record("new")])
    assert messages(reader.tail(LogFilter.build(), after=after, limit=10, budget=Budget()).items) == ["new"]


def test_get_returns_full_entry_and_rejects_forged_ids(tmp_path):
    writer(tmp_path).append([record("x" * 1000, details={"k": "v"})])
    reader = LogReader(tmp_path)
    row = reader.search(LogFilter.build(), limit=1, budget=Budget()).items[0]
    assert len(row["message"]) == 300 and row["truncated"] and "details" not in row
    assert reader.get(row["id"])["details"] == {"k": "v"}
    for forged in ("", "!!!", "Li4vLi4vZXRjL3Bhc3N3ZA", "YXV0aC9hdWRpdC8x"):
        assert reader.get(forged) is None
    with pytest.raises(CursorError):
        reader.search(LogFilter.build(), limit=1, cursor="nope", budget=Budget())


def test_symlinked_segments_are_ignored(tmp_path):
    secret = tmp_path / "secret"
    secret.write_bytes(encode({"message": "secret"}, 1))
    directory = stream_dir(tmp_path / "logs", Section.AUTH, Kind.AUDIT)
    directory.mkdir(parents=True)
    (directory / f"20261126-0001{PLAIN}").symlink_to(secret)
    assert everything(tmp_path / "logs") == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("timeout", ["b"]),
        ('"was refused"', ["b"]),
        ("-refused", ["a"]),
        ("action:auth.login", ["a"]),
        ("action:auth.*", ["b", "a"]),
        ("action:auth.login,auth.login_failed", ["b", "a"]),
        ("status:500", ["b"]),
        ("details.email:A@B.com", ["a"]),
        ("details.nested.flag:true", ["b"]),
        ("target:user-1", ["a"]),
        ("level:warning action:auth.*", ["b"]),
        ('message:"a"', ["a"]),
        ("Ünïcode", ["a"]),
        ("action:auth.log", []),
    ],
)
def test_query_syntax(tmp_path, query, expected):
    writer(tmp_path).append(
        [
            record("a", action="auth.login", target_id="user-1", details={"email": "a@b.com", "note": "ÜNÏCODE"}),
            record(
                "b",
                action="auth.login_failed",
                level=Level.WARNING,
                status=500,
                details={"error": "Timeout: it was refused", "nested": {"flag": True}},
            ),
        ]
    )
    assert sorted(messages(everything(tmp_path, LogFilter.build(query=query)))) == sorted(expected)


@pytest.mark.parametrize("query", ['"open', "bogus:1", "action:", 'a"b', "x" * 501, "a " * 21])
def test_invalid_queries_are_rejected(query):
    with pytest.raises(QueryError):
        parse_query(query)


def test_secrets_are_redacted_but_counters_are_kept():
    cleaned = redact(
        {
            "password": "hunter2",
            "new_password": "x",
            "Authorization": "abc",
            "csrf_token": "abc",
            "must_change_password": True,
            "prompt_tokens": 5,
            "api_key_id": "id",
            "token_version": 2,
            "message": "key vk_abcd1234_SECRETPART and Bearer abcdefghijkl and postgres://u:pw@host/db",
            "query": "a=1&token=zzz",
        }
    )
    assert cleaned["password"] == cleaned["new_password"] == cleaned["Authorization"] == "[redacted]"
    assert cleaned["csrf_token"] == "[redacted]" and cleaned["must_change_password"] is True
    assert (cleaned["prompt_tokens"], cleaned["api_key_id"], cleaned["token_version"]) == (5, "id", 2)
    assert cleaned["query"] == "a=1&token=[redacted]"
    for secret in ("SECRETPART", "abcdefghijkl", ":pw@"):
        assert secret not in cleaned["message"]
    assert "vk_abcd1234_" in cleaned["message"]


def test_full_projection_keeps_every_field(tmp_path):
    writer(tmp_path).append([record("a", action="auth.login", details={"k": [1, 2]})])
    entry = LogReader(tmp_path).search(LogFilter.build(), limit=1, budget=Budget(), project=full).items[0]
    assert entry["action"] == "auth.login" and entry["details"] == {"k": [1, 2]} and entry["source"] == "system"
