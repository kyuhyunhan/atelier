"""Regression tests for the PR #121 review findings (rounds 1 and 2)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from runtime.service.jobs import prepare as _prep
from runtime.util import clock as _clock
from scripts.migrate_source_content_hash import migrate as _mig

from .prepare_support import body_hash, key_blocks, mark_migrated, raw_body_hash, split

NOW = datetime(2026, 2, 2, 9, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _paris(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_clock, "_configured_tz", lambda: "Europe/Paris")
    monkeypatch.setattr(_clock, "_utcnow", lambda: NOW)


def _put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))
    return p


def _fm(p: Path) -> dict:
    return yaml.safe_load(split(p.read_text(encoding="utf-8"))[0])


def test_append_to_indented_edited_at_list_stays_valid(atelier_env):
    mark_migrated(atelier_env["wiki"])
    old = ("edited_at:\n  - value: '2026-01-01T00:00:00+01:00'\n"
           "    precision: second\n    timezone: Europe/Paris\n")
    p = _put(atelier_env["wiki"], "raw/a.md",
             f"---\n{old}content_hash: {body_hash('x')}\nkind: source\n"
             "word_count: 1\n---\ny\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert [e["value"] for e in fm["edited_at"]] == [
        "2026-01-01T00:00:00+01:00", "2026-02-02T10:00:00+01:00"]
    assert key_blocks(split(p.read_text(encoding="utf-8"))[0])[
        "edited_at"].startswith(old)


@pytest.mark.parametrize("gap", ["# interior comment\n", "\n"])
def test_rewriting_a_list_with_interior_gap_stays_valid(atelier_env, gap):
    p = _put(atelier_env["wiki"], "raw/b.md",
             "---\ncontent_hash: " + body_hash("no images") + "\n"
             f"embedded_assets:\n- a.png\n{gap}- b.png\nkind: source\n"
             "word_count: 2\n---\nno images\n")
    _prep.prepare_commit(paths=[str(p)])
    assert _fm(p)["embedded_assets"] == []


def test_empty_paths_is_a_noop(atelier_env):
    out = _prep.prepare_commit(paths=[])
    assert out["modified"] == [] and out["scanned"] == 0


def test_crlf_file_is_patched_and_keeps_crlf(atelier_env):
    body = "one two\r\nthree\r\n"
    text = ("---\r\ncontent_hash: " + body_hash(body) + "\r\nkind: source\r\n"
            "word_count: 99\r\n---\r\n" + body)
    p = _put(atelier_env["wiki"], "raw/crlf.md", text)
    out = _prep.prepare_commit(paths=[str(p)])
    data = p.read_bytes().decode("utf-8")
    assert out["modified"] and not out["skipped"]
    assert "word_count: 3\r\n" in data
    assert data.endswith("---\r\n" + body)
    assert "\n" not in data.replace("\r\n", "")


def test_fence_with_trailing_spaces_and_eof_close(atelier_env):
    p = _put(atelier_env["wiki"], "raw/fence.md",
             "---  \nkind: source\nword_count: 5\n---")
    _prep.prepare_commit(paths=[str(p)])
    text = p.read_text(encoding="utf-8")
    assert text.startswith("---  \n") and text.endswith("\n---")
    assert "word_count: 0" in text


def test_old_youtube_hash_is_a_silent_baseline(atelier_env):
    transcript = "[00:01] hello world\n"
    body = f"# A talk\n\n{transcript}"
    p = _put(atelier_env["wiki"], "raw/knowledge/talk.md",
             f"---\ncontent_hash: {raw_body_hash(transcript)}\nkind: source\n"
             "word_count: 3\n---\n" + body)
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["content_hash"] == body_hash(body)
    assert "edited_at" not in fm


@pytest.mark.parametrize("rel", ["raw/personal/diary/d.md",
                                 "raw/learning/notes/2026-01/n.md",
                                 "graph/x.md"])
def test_kindless_legacy_page_is_never_treated_as_a_source(atelier_env, rel):
    """The schema classes nodes by `kind` (rule 3): no path-based guess."""
    mark_migrated(atelier_env["wiki"])
    p = _put(atelier_env["wiki"], rel,
             "---\ncontent_hash: keep\ntitle: x\nword_count: 1\n---\nbody\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["content_hash"] == "keep" and "edited_at" not in fm


def test_new_doc_raw_is_a_valid_v7_source_tracked_by_prepare(atelier_env):
    from runtime.lint import validate_v4 as _v
    from runtime.service.jobs import new_doc as _nd
    vault = atelier_env["wiki"]
    mark_migrated(vault)
    out = _nd.new_doc(template="raw", name="synthetic-capture",
                      fields={"title": "가상 메모", "body": "first draft\n"})
    p = Path(out["path"])
    fm = _fm(p)
    assert fm["kind"] == "source" and fm["schema_version"] == 7
    assert fm["content_hash"] == body_hash("first draft\n")
    assert _v.validate_paths([p], vault_root=vault) == []
    _prep.prepare_commit(paths=[str(p)])          # word_count only
    assert "edited_at" not in _fm(p)
    p.write_text(p.read_text(encoding="utf-8").replace(
        "first draft", "second draft"), encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


def test_multiline_scalar_that_looks_like_a_key(atelier_env):
    p = _put(atelier_env["wiki"], "raw/m.md",
             '---\nkind: source\nsummary: "a long\nword_count: 99"\n'
             "word_count: 1\n---\nalpha beta\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["summary"] == "a long word_count: 99"
    assert fm["word_count"] == 2


def test_relative_paths_resolve_against_vault_and_missing_is_reported(
        atelier_env, monkeypatch, tmp_path):
    vault = atelier_env["wiki"]
    p = _put(vault, "raw/rel.md", "---\nkind: source\nword_count: 9\n---\nx\n")
    monkeypatch.chdir(tmp_path)   # cwd is NOT the vault
    out = _prep.prepare_commit(paths=["raw/rel.md", "raw/nope.md"])
    assert _fm(p)["word_count"] == 1
    assert out["missing"] == [str(vault / "raw/nope.md")]


def test_a_plan_that_would_not_round_trip_is_skipped_not_written(
        atelier_env, monkeypatch):
    p = _put(atelier_env["wiki"], "raw/guard.md",
             "---\nkind: source\nword_count: 9\n---\nx\n")
    before = p.read_bytes()
    monkeypatch.setattr(_prep, "_dump_key",
                        lambda key, value: f"{key}: [unclosed\n")
    out = _prep.prepare_commit(paths=[str(p)])
    assert p.read_bytes() == before
    assert out["skipped"] and out["skipped"][0]["path"] == str(p)
    assert out["modified"] == []


def test_migration_handles_crlf_one_line(tmp_path):
    body = "x\r\n"
    text = ("---\r\ncontent_hash: old\r\nkind: source\r\ntitle: c\r\n---\r\n"
            + body)
    p = tmp_path / "v" / "raw" / "c.md"
    p.parent.mkdir(parents=True)
    p.write_bytes(text.encode("utf-8"))
    report = _mig.migrate(tmp_path / "v", apply=True)
    assert report.errors == []
    assert p.read_bytes().decode("utf-8") == text.replace(
        "content_hash: old", f"content_hash: {body_hash(body)}")


def test_shadow_findings_key_on_page_slug(tmp_path):
    from scripts.shadow_prepare import run as _shadow
    p = tmp_path / "raw" / "bad.md"
    p.parent.mkdir(parents=True)
    p.write_text("---\nkind: source\n---\nno required fields\n",
                 encoding="utf-8")
    found = _shadow._findings(tmp_path, [Path("raw/bad.md")])
    assert found and all(k.startswith("raw/bad.md|") for k in found)


# ── round 2 ───────────────────────────────────────────────────────────────


def test_shadow_run_survives_plain_notes_and_checks_the_whole_vault(tmp_path):
    from scripts.shadow_prepare import run as _shadow
    v = tmp_path / "v"
    _put(v, "raw/k/plain.md", "plain note, no frontmatter\n")
    _put(v, "raw/k/fence.md", "---  \nkind: source\nword_count: 0\n---")
    _put(v, "raw/k/src.md",
         "---\ncontent_hash: old\nkind: source\nword_count: 1\n---\nbody\n")
    _put(v, "workshop/hr.md", "---\n\nnote that starts with a rule\n")
    result = _shadow.run(v)
    assert result["violations"] == []
    assert result["migration"]["marker"] is True
    assert result["migration"]["warnings"] == 1       # workshop/hr.md
    assert result["migration"]["changed"] == 1


def test_operational_source_writer_uses_the_body_hash(atelier_env):
    from runtime.service.learnings import claims_io as _cio
    out = _cio.write_operational_source(statement="A synthetic lesson",
                                        body="Some body text.\n",
                                        vault=atelier_env["wiki"])
    fm_text, body = split(Path(out["path"]).read_text(encoding="utf-8"))
    assert yaml.safe_load(fm_text)["content_hash"] == body_hash(body)


def test_path_outside_vault_is_never_written(atelier_env, tmp_path):
    outside = tmp_path / "elsewhere" / "x.md"
    outside.parent.mkdir()
    outside.write_text("---\nkind: source\nword_count: 9\n---\nx\n",
                       encoding="utf-8")
    before = outside.read_bytes()
    out = _prep.prepare_commit(paths=[str(outside)])
    assert outside.read_bytes() == before
    assert out["skipped"][0]["reason"] == "outside the vault"


def test_mixed_line_endings_are_skipped(atelier_env):
    text = "---\r\nkind: source\nword_count: 9\r\ntitle: t\n---\nx\n"
    p = _put(atelier_env["wiki"], "raw/mixed.md", text)
    out = _prep.prepare_commit(paths=[str(p)])
    assert p.read_bytes().decode("utf-8") == text
    assert out["skipped"][0]["reason"] == "mixed line endings in frontmatter"


def test_zone_directory_is_a_clean_config_error(tmp_path, monkeypatch):
    from runtime.util import config as _config
    monkeypatch.setattr(_config, "SECRETS_ENV", tmp_path / "none.env")
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump({"vault": {"local": str(tmp_path),
                                             "timezone": "Europe"}}))
    with pytest.raises(ValueError, match="timezone"):
        _config.load(cfg)


def test_migration_marker_only_after_a_clean_apply(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    _mig.migrate(v)                      # dry run
    assert not _sh.migrated(v)
    _put(v, "raw/bad.md", "---\ncontent_hash: a\ncontent_hash: b\n"
                          "kind: source\n---\nb\n")
    assert _mig.migrate(v, apply=True).errors
    assert not _sh.migrated(v)           # errors → no marker
    (v / "raw/bad.md").unlink()
    _mig.migrate(v, apply=True)
    assert _sh.migrated(v)


# ── round 3 ───────────────────────────────────────────────────────────────


def test_unrelated_broken_note_never_blocks_the_marker(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    _put(v, "workshop/hr.md", "---\n\nSome note that starts with a rule\n")
    (v / "workshop" / "latin1.md").write_bytes(b"caf\xe9\n")
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and len(report.warnings) == 2
    assert _sh.migrated(v)


def test_broken_source_still_blocks_the_marker(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\nkind: source\ncontent_hash: x\n  : bad [\n---\nb\n")
    assert _mig.migrate(v, apply=True).errors
    assert not _sh.migrated(v)


@pytest.mark.parametrize("line", ['"content_hash": sha256:old',
                                  "? content_hash\n: sha256:old"])
def test_hash_key_off_a_plain_line_is_an_error(tmp_path, line):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/q.md", f"---\n{line}\nkind: source\n---\nbody\n")
    report = _mig.migrate(v, apply=True)
    assert report.errors and report.missing_hash == []
    assert not _sh.migrated(v)


def test_marker_for_another_hash_version_is_not_migrated(tmp_path):
    from runtime.util import source_hash as _sh
    m = _sh.marker_path(tmp_path)
    m.parent.mkdir(parents=True)
    m.write_text(f"version: {_sh.HASH_VERSION + 1}\n", encoding="utf-8")
    assert not _sh.migrated(tmp_path)
    m.write_text(f"version: {_sh.HASH_VERSION}\n", encoding="utf-8")
    assert _sh.migrated(tmp_path)


def test_unreadable_file_is_skipped_and_the_batch_continues(atelier_env):
    vault = atelier_env["wiki"]
    a = _put(vault, "raw/a.md", "---\nkind: source\nword_count: 9\n---\na\n")
    bad = vault / "raw" / "latin1.md"
    bad.write_bytes(b"---\nkind: source\n---\ncaf\xe9\n")
    (vault / "raw" / "dir.md").mkdir()
    c = _put(vault, "raw/c.md", "---\nkind: source\nword_count: 9\n---\nc\n")
    out = _prep.prepare_commit(paths=[str(a), str(bad),
                                      str(vault / "raw" / "dir.md"), str(c)])
    assert {s["path"] for s in out["skipped"]} == {
        str(bad), str(vault / "raw" / "dir.md")}
    assert _fm(a)["word_count"] == 1 and _fm(c)["word_count"] == 1


def test_write_keeps_mode_and_updates_symlink_target(atelier_env):
    import os
    import stat
    vault = atelier_env["wiki"]
    target = _put(vault, "raw/real.md",
                  "---\nkind: source\nword_count: 9\n---\nx\n")
    os.chmod(target, 0o600)
    link = vault / "raw" / "link.md"
    link.symlink_to(target)
    _prep.prepare_commit(paths=[str(link)])
    assert link.is_symlink()
    assert _fm(target)["word_count"] == 1
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not list((vault / "raw").glob(".*.tmp"))


def test_file_changed_during_prepare_is_skipped_not_overwritten(
        atelier_env, monkeypatch):
    vault = atelier_env["wiki"]
    p = _put(vault, "raw/race.md", "---\nkind: source\nword_count: 9\n---\nx\n")
    real_plan = _prep._plan

    def plan_then_user_saves(path, text, *args):
        out = real_plan(path, text, *args)
        path.write_text("---\nkind: source\nword_count: 9\n---\nuser edit!\n",
                        encoding="utf-8")
        return out

    monkeypatch.setattr(_prep, "_plan", plan_then_user_saves)
    out = _prep.prepare_commit(paths=[str(p)])
    assert "user edit!" in p.read_text(encoding="utf-8")
    assert out["skipped"][0]["reason"] == "file changed while prepare was running"


def test_youtube_timestamps_share_one_zone(atelier_env, monkeypatch):
    from runtime.service.jobs import youtube as _yt

    from .test_prepare_and_youtube import _FAKE_METADATA, _FAKE_VTT
    meta = {**_FAKE_METADATA, "upload_date": None}
    out = _yt.youtube_ingest(url="https://youtube.com/watch?v=abc123",
                             metadata_runner=lambda url: meta,
                             text_fetcher=lambda url: _FAKE_VTT)
    fm = _fm(Path(out["path"]))
    assert fm["created_at"][0]["value"] == fm["collected_at"][0]["value"] \
        == "2026-02-02T10:00:00+01:00"


# ── round 4 ───────────────────────────────────────────────────────────────


def test_migration_keeps_mode_and_symlink(tmp_path):
    import os
    import stat
    v = tmp_path / "v"
    real = _put(v, "raw/real.md", "---\ncontent_hash: old\nkind: source\n---\nr\n")
    os.chmod(real, 0o600)
    link = v / "raw" / "link.md"
    link.symlink_to(real)
    report = _mig.migrate(v, apply=True)
    assert report.errors == []
    assert link.is_symlink()
    assert _fm(real)["content_hash"] == body_hash("r")
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
    assert not list((v / "raw").glob(".*.tmp"))


def test_migration_never_writes_through_a_link_leaving_the_vault(tmp_path):
    v = tmp_path / "v"
    outside = _put(tmp_path, "outside/o.md",
                   "---\ncontent_hash: old\nkind: source\n---\no\n")
    before = outside.read_bytes()
    (v / "raw").mkdir(parents=True)
    (v / "raw" / "out.md").symlink_to(outside)
    report = _mig.migrate(v, apply=True)
    assert outside.read_bytes() == before
    assert report.errors == []
    assert any("outside the vault" in w for w in report.warnings)
    assert report.marker            # never blocks edit detection


def test_migration_survives_unreadable_paths(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    (v / "workshop").mkdir()
    (v / "workshop" / "broken.md").symlink_to(v / "workshop" / "nowhere.md")
    (v / "raw" / "dir.md").mkdir()
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and len(report.warnings) == 2
    assert _sh.migrated(v)


def test_write_error_is_skipped_and_the_batch_continues(atelier_env,
                                                        monkeypatch):
    from runtime.util import atomic_write as _atomic
    vault = atelier_env["wiki"]
    a = _put(vault, "raw/a.md", "---\nkind: source\nword_count: 9\n---\na\n")
    b = _put(vault, "raw/b.md", "---\nkind: source\nword_count: 9\n---\nb\n")
    real = _atomic.replace_text

    def fail_on_a(path, text, expect):
        if path.name == "a.md":
            raise PermissionError("read-only")
        return real(path, text, expect)

    monkeypatch.setattr(_atomic, "replace_text", fail_on_a)
    out = _prep.prepare_commit(paths=[str(a), str(b)])
    assert out["skipped"] == [{"path": str(a),
                               "reason": "write failed: PermissionError"}]
    assert [m["path"] for m in out["modified"]] == [str(b)]
    assert _fm(b)["word_count"] == 1


def test_shadow_handles_non_utf8_and_lowercase_pending(tmp_path):
    from scripts.shadow_prepare import run as _shadow
    v = tmp_path / "v"
    (v / "workshop").mkdir(parents=True)
    (v / "workshop" / "latin1.md").write_bytes(b"caf\xe9\n")
    _put(v, "raw/p.md", "---\ncreated_at:\n- value: '2026-01-01'\n"
                        "entry_id: pending\nkind: source\ntitle: p\n"
                        "word_count: 1\n---\nbody\n")
    result = _shadow.run(v)
    assert result["violations"] == []


# ── round 5 ───────────────────────────────────────────────────────────────


def test_template_outside_content_root_never_gets_a_hash(atelier_env, tmp_path):
    vault = atelier_env["wiki"]
    mark_migrated(vault)
    tpl = _put(vault, "_templates/source.md",
               "---\nkind: source\ntitle: '{{title}}'\nword_count: 0\n---\n")
    out = _prep.prepare_commit(paths=[str(tpl)])
    fm = _fm(tpl)
    assert "content_hash" not in fm and "edited_at" not in fm
    assert all("content_hash" not in m["fields"] for m in out["modified"])
    # the migration leaves a hashed template elsewhere alone as well
    v = tmp_path / "v"
    t2 = _put(v, "_templates/s.md", "---\ncontent_hash: x\nkind: source\n---\n")
    before = t2.read_bytes()
    assert _mig.migrate(v, apply=True).would_change == []
    assert t2.read_bytes() == before


def test_hard_linked_file_is_skipped(atelier_env):
    import os
    vault = atelier_env["wiki"]
    p = _put(vault, "raw/h.md", "---\nkind: source\nword_count: 9\n---\nx\n")
    os.link(p, vault / "raw" / "h2.md")
    before = p.read_bytes()
    out = _prep.prepare_commit(paths=[str(p)])
    assert p.read_bytes() == before
    assert out["skipped"][0]["reason"] == "file has more than one hard link"


def test_broken_note_blocks_only_inside_the_content_root(tmp_path):
    from runtime.util import source_hash as _sh
    note = "---\n\nAn example:\n\n```yaml\nkind: source\n```\n"
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    _put(v, "workshop/schema-note.md", note)
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and len(report.warnings) == 1
    assert _sh.migrated(v)
    w = tmp_path / "w"
    _put(w, "raw/schema-note.md", note)
    assert _mig.migrate(w, apply=True).errors
    assert not _sh.migrated(w)


def test_temp_files_are_unique_per_write(atelier_env, monkeypatch):
    import tempfile as _tf

    from runtime.util import atomic_write as _atomic
    vault = atelier_env["wiki"]
    a = _put(vault, "raw/a.md", "---\nkind: source\nword_count: 9\n---\na\n")
    b = _put(vault, "raw/b.md", "---\nkind: source\nword_count: 9\n---\nb\n")
    names: list[str] = []
    real = _tf.mkstemp

    def spy(*args, **kw):
        fd, name = real(*args, **kw)
        names.append(name)
        return fd, name

    monkeypatch.setattr(_atomic.tempfile, "mkstemp", spy)
    _prep.prepare_commit(paths=[str(a), str(b), str(a)])
    assert len(names) == len(set(names)) == 2


# ── round 6 ───────────────────────────────────────────────────────────────


def test_near_limit_file_name_is_still_written(atelier_env):
    vault = atelier_env["wiki"]
    name = "a" * 240 + ".md"   # valid (243 < 255), but name + 22 is not
    p = _put(vault, f"raw/{name}", "---\nkind: source\nword_count: 9\n---\nx\n")
    out = _prep.prepare_commit(paths=[str(p)])
    assert out["skipped"] == [] and _fm(p)["word_count"] == 1


def test_unreadable_source_in_content_root_blocks_the_marker(tmp_path):
    import os

    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    p = _put(v, "raw/x.md", "---\ncontent_hash: old\nkind: source\n---\nx\n")
    os.chmod(p, 0)
    try:
        report = _mig.migrate(v, apply=True)
    finally:
        os.chmod(p, 0o644)
    assert any("unreadable" in e for e in report.errors)
    assert not _sh.migrated(v)


def test_migration_scope_follows_the_resolved_path(tmp_path):
    v = tmp_path / "v"
    tpl = _put(v, "templates/source.md",
               "---\ncontent_hash: old\nkind: source\n---\nt\n")
    before = tpl.read_bytes()
    (v / "raw").mkdir()
    (v / "raw" / "tpl.md").symlink_to(tpl)
    report = _mig.migrate(v, apply=True)
    assert tpl.read_bytes() == before and report.would_change == []


def test_broken_outside_link_is_only_a_warning(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    other = _put(tmp_path, "other/notes.md",
                 "---\nkind: source\ncontent_hash: a\ncontent_hash: b\n---\nx\n")
    (v / "raw").mkdir(parents=True)
    (v / "raw" / "ext.md").symlink_to(other)
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and _sh.migrated(v)


def test_bad_config_does_not_stop_the_migration_halfway(tmp_path, monkeypatch):
    from runtime.util import clock as _clk
    from runtime.util import source_hash as _sh

    def broken():
        raise ValueError("placeholder in config")

    monkeypatch.setattr(_clk, "_configured_tz", broken)
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and _sh.migrated(v)


def test_read_only_file_is_skipped_not_replaced(atelier_env):
    import os
    vault = atelier_env["wiki"]
    p = _put(vault, "raw/ro.md", "---\nkind: source\nword_count: 9\n---\nx\n")
    os.chmod(p, 0o444)
    try:
        out = _prep.prepare_commit(paths=[str(p)])
        assert _fm(p)["word_count"] == 9
        assert out["skipped"][0]["reason"] == "file is read-only"
    finally:
        os.chmod(p, 0o644)


# ── round 7 ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind_line", ["kind: source  # L1",
                                       '"kind": source', "kind: !!str source"])
def test_any_broken_yaml_in_content_root_blocks_the_marker(tmp_path,
                                                           kind_line):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/a.md",
         f"---\n{kind_line}\ncontent_hash: sha256:old\ntitle: [broken\n---\nb\n")
    report = _mig.migrate(v, apply=True)
    assert report.errors and not _sh.migrated(v)


def test_shadow_gives_a_dangling_link_the_real_verdict(tmp_path):
    from scripts.shadow_prepare import run as _shadow
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    (v / "raw" / "dangling.md").symlink_to(v / "raw" / "missing.md")
    real = _mig.migrate(v)                      # dry run: the real verdict
    assert real.errors
    result = _shadow.run(v)
    assert any("unreadable" in x for x in result["violations"])
    assert result["migration"]["marker"] is False


def test_verify_reports_a_patch_that_breaks_an_anchor(tmp_path):
    v = tmp_path / "v"
    p = _put(v, "raw/a.md", "---\ncontent_hash: &h sha256:old\nalias_of: *h\n"
                            "kind: source\n---\nbody\n")
    before = p.read_bytes()
    report = _mig.migrate(v, apply=True)
    assert p.read_bytes() == before
    assert report.errors


# ── round 8 ───────────────────────────────────────────────────────────────


def test_thematic_break_and_empty_frontmatter_are_not_errors(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "v"
    _put(v, "raw/personal/hr.md", "-----\nJust a note\n")
    _put(v, "raw/personal/empty.md", "---\n---\nbody\n")
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and _sh.migrated(v)


def test_bom_source_is_migrated_and_prepared_with_bom_kept(atelier_env,
                                                           tmp_path):
    text = "﻿---\ncontent_hash: old\nkind: source\nword_count: 9\n---\nx\n"
    v = tmp_path / "v"
    p = _put(v, "raw/bom.md", text)
    assert _mig.migrate(v, apply=True).would_change == [str(p)]
    assert p.read_text(encoding="utf-8").startswith("﻿---\n")
    q = _put(atelier_env["wiki"], "raw/bom.md", text)
    out = _prep.prepare_commit(paths=[str(q)])
    data = q.read_text(encoding="utf-8")
    assert out["modified"] and data.startswith("﻿---\n")
    assert "word_count: 1" in data


def test_shadow_link_to_a_non_markdown_target_is_not_a_false_error(tmp_path):
    from scripts.shadow_prepare import run as _shadow
    v = tmp_path / "v"
    _put(v, "raw/a.md", "---\ncontent_hash: old\nkind: source\n---\na\n")
    snip = _put(v, ".obsidian/snippets/a.md", "plain snippet\n")
    (v / "raw" / "snip.md").symlink_to(snip)
    assert _mig.migrate(v).errors == []          # the real verdict
    result = _shadow.run(v)
    assert result["violations"] == [] and result["migration"]["marker"]


# ── round 9 ───────────────────────────────────────────────────────────────


def test_filling_a_blank_scaffold_is_authoring_not_an_edit(atelier_env):
    from runtime.service.jobs import new_doc as _nd
    vault = atelier_env["wiki"]
    mark_migrated(vault)
    p = Path(_nd.new_doc(template="raw", name="scaffold",
                         fields={"title": "t"})["path"])
    p.write_text(p.read_text(encoding="utf-8")
                 + "First real paragraph written by the author.\n",
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert "edited_at" not in fm
    assert fm["content_hash"] == body_hash(
        "First real paragraph written by the author.\n")
    # the next change to that body IS an edit
    p.write_text(p.read_text(encoding="utf-8").replace("First", "Revised"),
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


# ── round 10 ──────────────────────────────────────────────────────────────


def test_refilling_a_body_an_edit_cleared_is_an_edit(atelier_env):
    vault = atelier_env["wiki"]
    mark_migrated(vault)
    p = _put(vault, "raw/r.md",
             f"---\ncontent_hash: {body_hash('old text')}\nkind: source\n"
             "word_count: 2\n---\nold text\n")
    p.write_text(p.read_text(encoding="utf-8").replace("old text\n", ""),
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])            # clearing: an edit
    assert len(_fm(p)["edited_at"]) == 1
    p.write_text(p.read_text(encoding="utf-8") + "brand new rewrite\n",
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])            # refill: also an edit
    assert len(_fm(p)["edited_at"]) == 2


def test_migration_on_an_empty_vault_writes_the_marker(tmp_path):
    from runtime.util import source_hash as _sh
    v = tmp_path / "fresh"
    v.mkdir()
    report = _mig.migrate(v, apply=True)
    assert report.errors == [] and _sh.migrated(v)


# ── round 11: git history decides whether a mismatch is an edit ──────────


def _git(vault: Path, *args: str) -> None:
    import subprocess
    subprocess.run(["git", "-C", str(vault), *args], check=True,
                   capture_output=True)


@pytest.fixture
def git_vault(atelier_env):
    vault = atelier_env["wiki"]
    vault.mkdir(parents=True, exist_ok=True)
    _git(vault, "init", "-q")
    _git(vault, "config", "user.email", "t@example.invalid")
    _git(vault, "config", "user.name", "t")
    _put(vault, "README.md", "seed\n")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "seed")
    mark_migrated(vault)
    return vault


def _commit(vault: Path, msg: str = "c") -> None:
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", msg)


def test_new_file_with_a_foreign_hash_is_a_baseline(git_vault):
    body = "> verse\n\nnew reflection written today\n"
    p = _put(git_vault, "raw/personal/n.md",
             f"---\ncontent_hash: {raw_body_hash(body)}\nkind: source\n"
             f"word_count: 4\n---\n{body}")
    _commit(git_vault)                      # autosync got there first
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert "edited_at" not in fm and fm["content_hash"] == body_hash(body)


def test_copy_of_a_note_is_a_baseline(git_vault):
    a = _put(git_vault, "raw/personal/a.md",
             f"---\ncontent_hash: {body_hash('first note')}\nkind: source\n"
             "word_count: 2\n---\nfirst note\n")
    _commit(git_vault)
    b = git_vault / "raw" / "personal" / "b.md"
    b.write_text(a.read_text(encoding="utf-8").replace("first note",
                                                       "second note"),
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(b)])
    assert "edited_at" not in _fm(b)


def test_edit_committed_by_autosync_is_still_an_edit(git_vault):
    p = _put(git_vault, "raw/personal/e.md",
             f"---\ncontent_hash: {body_hash('before')}\nkind: source\n"
             "word_count: 1\n---\nbefore\n")
    _commit(git_vault, "original")
    p.write_text(p.read_text(encoding="utf-8").replace("before\n", "after\n"),
                 encoding="utf-8")
    _commit(git_vault, "autosync")          # HEAD already has the edit
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


def test_uncommitted_edit_is_an_edit(git_vault):
    p = _put(git_vault, "raw/personal/u.md",
             f"---\ncontent_hash: {body_hash('v1')}\nkind: source\n"
             "word_count: 1\n---\nv1\n")
    _commit(git_vault)
    p.write_text(p.read_text(encoding="utf-8").replace("v1\n", "v2\n"),
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


# ── round 12 ──────────────────────────────────────────────────────────────


def test_edit_older_than_many_autosync_commits_is_found(git_vault):
    p = _put(git_vault, "raw/personal/long.md",
             f"---\ncontent_hash: {body_hash('v0')}\nkind: source\n"
             "word_count: 1\n---\nv0\n")
    _commit(git_vault, "v0")
    for i in range(1, 61):                  # 60 autosync commits
        p.write_text(p.read_text(encoding="utf-8").replace(
            f"v{i - 1}\n", f"v{i}\n"), encoding="utf-8")
        _commit(git_vault, f"autosync {i}")
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


def test_edit_made_with_a_rename_is_found(git_vault):
    a = _put(git_vault, "raw/personal/a.md",
             f"---\ncontent_hash: {body_hash('orig')}\nkind: source\n"
             "word_count: 1\n---\norig\n")
    _commit(git_vault)
    b = git_vault / "raw" / "personal" / "b.md"
    b.write_text(a.read_text(encoding="utf-8").replace("orig\n",
                                                       "orig, edited\n"),
                 encoding="utf-8")
    a.unlink()
    _commit(git_vault, "rename + edit")
    _prep.prepare_commit(paths=[str(b)])
    assert len(_fm(b)["edited_at"]) == 1


def test_vault_in_a_repo_subfolder(atelier_env, tmp_path):
    from runtime.service.jobs import prepare as _p
    repo = tmp_path / "repo"
    vault = repo / "vault"
    vault.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    p = _put(vault, "raw/personal/a.md",
             f"---\ncontent_hash: {body_hash('x')}\nkind: source\n---\nx\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")
    p.write_text(p.read_text(encoding="utf-8").replace("x\n", "y\n"),
                 encoding="utf-8")
    _git(repo, "commit", "-qam", "y")
    rel = Path("raw/personal/a.md")
    assert _p._hash_in_history(vault, rel, body_hash("x")) is True
    assert _p._hash_in_history(vault, rel, raw_body_hash("nope")) is False


def test_edit_to_a_korean_named_file_is_found(git_vault):
    p = _put(git_vault, "raw/operational/가상-한글-파일명-메모.md",
             f"---\ncontent_hash: {body_hash('처음')}\nkind: source\n"
             "word_count: 1\n---\n처음\n")
    _commit(git_vault)
    p.write_text(p.read_text(encoding="utf-8").replace("처음\n", "고침\n"),
                 encoding="utf-8")
    _commit(git_vault, "autosync")
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


# ── round 13 ──────────────────────────────────────────────────────────────


def test_deleted_and_recreated_path_with_a_space_does_not_crash(git_vault):
    """A deleted and re-created path (one space in it, which once crashed
    the cat-file parser) is a new file: its history stops at the re-add,
    so a hash restored from the deleted version is a baseline."""
    rel = "raw/personal/my note.md"
    p = _put(git_vault, rel, f"---\ncontent_hash: {body_hash('v1')}\n"
                             "kind: source\nword_count: 1\n---\nv1\n")
    _commit(git_vault, "add v1")
    p.unlink()
    _commit(git_vault, "delete")
    p = _put(git_vault, rel, f"---\ncontent_hash: {body_hash('v1')}\n"
                             "kind: source\nword_count: 2\n---\nv1 restored\n")
    _commit(git_vault, "re-create from an old copy")
    out = _prep.prepare_commit(paths=[str(p)])
    assert out["skipped"] == [] and "edited_at" not in _fm(p)


@pytest.mark.parametrize("name", ['q"x.md', "a [1].md"])
def test_special_characters_in_names(git_vault, name):
    other = _put(git_vault, "raw/personal/a 1.md",
                 f"---\ncontent_hash: {body_hash('other')}\nkind: source\n"
                 "---\nother\n")
    _commit(git_vault, "other file alone")     # a commit only `a 1.md` is in
    _put(git_vault, f"raw/personal/{name}",
             f"---\ncontent_hash: {body_hash('mine')}\nkind: source\n"
             "word_count: 1\n---\nmine\n")
    _commit(git_vault)
    from runtime.service.jobs import prepare as _p
    rel = Path("raw/personal") / name
    assert _p._hash_in_history(git_vault, rel, body_hash("mine")) is True
    # a glob-like name never reads another file's history
    assert _p._hash_in_history(git_vault, rel, body_hash("other")) is False
    assert other.exists()


def test_unborn_branch_is_a_baseline(atelier_env):
    vault = atelier_env["wiki"]
    vault.mkdir(parents=True, exist_ok=True)
    _git(vault, "init", "-q")
    mark_migrated(vault)
    p = _put(vault, "raw/personal/imp.md",
             f"---\ncontent_hash: {raw_body_hash('imported')}\nkind: source\n"
             "word_count: 1\n---\nimported\n")
    _prep.prepare_commit(paths=[str(p)])
    assert "edited_at" not in _fm(p)


# ── round 14 ──────────────────────────────────────────────────────────────


def test_committed_copy_of_a_note_is_a_baseline(git_vault):
    body = "line one\nline two\nline three\n"
    a = _put(git_vault, "raw/personal/a.md",
             f"---\ncontent_hash: {body_hash(body)}\nkind: source\n"
             f"word_count: 6\n---\n{body}")
    _commit(git_vault, "original")
    b = git_vault / "raw" / "personal" / "b.md"
    b.write_text(a.read_text(encoding="utf-8") + "line four\n",
                 encoding="utf-8")
    _commit(git_vault, "autosync: the copy, already edited")
    _prep.prepare_commit(paths=[str(b)])
    assert "edited_at" not in _fm(b)


def test_uncommitted_rename_with_an_edit_is_an_edit(git_vault):
    old = _put(git_vault, "raw/personal/old.md",
               f"---\ncontent_hash: {body_hash('v1')}\nkind: source\n"
               "word_count: 1\n---\nv1\n")
    _commit(git_vault)
    new = git_vault / "raw" / "personal" / "new.md"
    new.write_text(old.read_text(encoding="utf-8").replace("v1\n", "v2\n"),
                   encoding="utf-8")
    old.unlink()                              # renamed, not committed yet
    _prep.prepare_commit(paths=[str(new)])
    assert len(_fm(new)["edited_at"]) == 1


def test_git_failure_in_a_repo_falls_back_to_the_plain_rule(git_vault,
                                                             monkeypatch):
    import subprocess as _sp

    from runtime.service.jobs import prepare as _p
    real = _sp.run

    def flaky(cmd, *a, **kw):
        if "log" in cmd:
            raise _sp.TimeoutExpired(cmd, 60)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(_sp, "run", flaky)
    assert _p._hash_in_history(git_vault, Path("raw/x.md"), "sha256:x") is None


# ── round 15 ──────────────────────────────────────────────────────────────


def _src_text(body: str) -> str:
    return (f"---\ncontent_hash: {body_hash(body)}\nkind: source\n"
            f"word_count: 1\n---\n{body}")


def test_staged_rename_with_an_edit_is_an_edit(git_vault):
    old = _put(git_vault, "raw/personal/a.md", _src_text("body one\n"))
    _commit(git_vault)
    new = git_vault / "raw" / "personal" / "b.md"
    new.write_text(old.read_text(encoding="utf-8").replace("body one",
                                                           "body two"),
                   encoding="utf-8")
    old.unlink()
    _git(git_vault, "add", "-A")              # staged, as a hook would see
    _prep.prepare_commit(paths=[str(new)])
    assert len(_fm(new)["edited_at"]) == 1


def test_uncommitted_rename_in_a_subfolder_vault(tmp_path):
    from runtime.service.jobs import prepare as _p
    repo = tmp_path / "repo"
    vault = repo / "vault"
    vault.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    old = _put(vault, "n/a.md", _src_text("one\n"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a")
    (vault / "n" / "b.md").write_text(old.read_text(encoding="utf-8"),
                                      encoding="utf-8")
    old.unlink()
    assert _p._hash_in_history(vault, Path("n/b.md"),
                               body_hash("one\n")) is True


def test_body_that_only_exists_in_a_merge_commit_is_read(git_vault):
    from runtime.service.jobs import prepare as _p
    p = _put(git_vault, "raw/personal/m.md", _src_text("l1\n"))
    _commit(git_vault, "base")
    _git(git_vault, "checkout", "-qb", "side")
    p.write_text(_src_text("l1 side\n"), encoding="utf-8")
    _commit(git_vault, "side")
    _git(git_vault, "checkout", "-q", "-")
    p.write_text(_src_text("l1 main\n"), encoding="utf-8")
    _commit(git_vault, "main")
    import subprocess
    subprocess.run(["git", "-C", str(git_vault), "merge", "-q", "side"],
                   capture_output=True)       # conflicts; resolve by hand
    p.write_text(_src_text("l1 merged\n"), encoding="utf-8")
    _commit(git_vault, "merge")
    assert _p._hash_in_history(git_vault, Path("raw/personal/m.md"),
                               body_hash("l1 merged\n")) is True


def test_ignored_source_uses_the_plain_rule(git_vault):
    _put(git_vault, ".gitignore", "raw/private/\n")
    _commit(git_vault, "ignore")
    p = _put(git_vault, "raw/private/x.md", _src_text("secret v1\n"))
    p.write_text(p.read_text(encoding="utf-8").replace("v1", "v2"),
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


def test_source_kind_comes_from_the_schema_data():
    from runtime.service.jobs import prepare as _p
    assert _p._source_kind() == "source"
    assert _p.is_source({"kind": "source"}) and not _p.is_source({"kind": "claim"})


# ── round 16 ──────────────────────────────────────────────────────────────


def test_unchanged_copy_committed_then_rewritten_is_a_baseline(git_vault):
    body = "line one\nline two\nline three\n"
    a = _put(git_vault, "raw/personal/x.md",
             f"---\ncontent_hash: {body_hash(body)}\nkind: source\n"
             f"word_count: 6\n---\n{body}")
    _commit(git_vault, "original")
    b = git_vault / "raw" / "personal" / "x 1.md"
    b.write_text(a.read_text(encoding="utf-8"), encoding="utf-8")
    _commit(git_vault, "autosync: unchanged duplicate")    # C100
    b.write_text(a.read_text(encoding="utf-8").replace(
        body, "a brand new note\n"), encoding="utf-8")
    _prep.prepare_commit(paths=[str(b)])
    assert "edited_at" not in _fm(b)


def test_history_lookup_takes_no_index_lock(git_vault, monkeypatch):
    import subprocess as _sp

    from runtime.service.jobs import prepare as _p
    seen: list[dict] = []
    real = _sp.run

    def spy(cmd, *a, **kw):
        seen.append(kw.get("env") or {})
        return real(cmd, *a, **kw)

    monkeypatch.setattr(_sp, "run", spy)
    _p._hash_in_history(git_vault, Path("raw/none.md"), "sha256:x")
    assert seen and all(e.get("GIT_OPTIONAL_LOCKS") == "0" for e in seen)
