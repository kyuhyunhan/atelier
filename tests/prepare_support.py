"""Shared test support for prepare_commit and the source content_hash migration.

Two parts:

1. CORPUS: synthetic vault files, one per frontmatter/body shape found in a
   real vault. They are byte-exact strings, so the tests can assert byte-level
   preservation. They hold no real vault content.
2. Invariant checker: `check_preserved(before, after, allowed)` says whether a
   rewrite changed only the frontmatter keys it was allowed to change, and
   left the body and every other top-level key block byte-identical.

The shadow-run script (scripts/shadow_prepare) imports the checker, so the
same rules guard both the synthetic corpus and a copy of a real vault.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

import yaml

_FM_RE = re.compile(r"\A---\n(.*?\n)---\n(.*)\Z", re.DOTALL)
_TOP_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):", re.MULTILINE)


def body_hash(body: str) -> str:
    return "sha256:" + hashlib.sha256(body.strip().encode("utf-8")).hexdigest()


def raw_body_hash(body: str) -> str:
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def fm_json_hash(fm: dict) -> str:
    payload = {k: v for k, v in fm.items() if k != "content_hash"}
    return "sha256:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def split(text: str) -> tuple[str, str]:
    """(frontmatter text incl. trailing newline, body text) — byte-exact."""
    m = _FM_RE.match(text)
    assert m, "not a frontmatter document"
    return m.group(1), m.group(2)


def key_blocks(fm_text: str) -> dict[str, str]:
    """Top-level key -> its exact text block (key line + indented/continuation
    lines). Comment lines and blank lines stay with the preceding block."""
    starts = [(m.start(), m.group(1)) for m in _TOP_KEY_RE.finditer(fm_text)]
    blocks: dict[str, str] = {}
    head = fm_text[: starts[0][0]] if starts else fm_text
    if head:
        blocks["<head>"] = head
    for i, (pos, key) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(fm_text)
        blocks[key] = fm_text[pos:end]
    return blocks


@dataclass
class Violation:
    what: str

    def __str__(self) -> str:  # pragma: no cover - message only
        return self.what


def check_preserved(before: str, after: str,
                    allowed: set[str]) -> list[Violation]:
    """Empty list ⇔ `after` differs from `before` only inside the top-level
    frontmatter keys named in `allowed` (added, changed or untouched)."""
    out: list[Violation] = []
    fb, bb = split(before)
    fa, ba = split(after)
    if bb != ba:
        out.append(Violation("body bytes changed"))
    kb, ka = key_blocks(fb), key_blocks(fa)
    for key, block in kb.items():
        if key in allowed:
            continue
        if key not in ka:
            out.append(Violation(f"key removed: {key}"))
        elif ka[key] != block:
            out.append(Violation(f"key block changed: {key}"))
    for key in ka:
        if key not in kb and key not in allowed:
            out.append(Violation(f"key added: {key}"))
    order_b = [k for k in kb if k not in allowed]
    order_a = [k for k in ka if k not in allowed]
    if order_b != order_a:
        out.append(Violation("order of untouched keys changed"))
    # the document must still parse as YAML
    try:
        yaml.safe_load(fa)
    except yaml.YAMLError as exc:  # pragma: no cover - message only
        out.append(Violation(f"frontmatter no longer parses: {exc}"))
    return out


# ── corpus ────────────────────────────────────────────────────────────────

_BODY_PLAIN = "14 첫 구절 인용\n\n본문 첫 문단입니다. 두 번째 문장.\n둘째 줄.\n"
_BODY_CODE = (
    "Intro line with trailing spaces   \n\n```python\nx = 1  # not words\n```\n"
    "\n![cover](images/cover.png)\nend"  # no trailing newline at EOF
)


def _doc(fm_text: str, body: str, blank: bool = False) -> str:
    return f"---\n{fm_text}---\n" + ("\n" if blank else "") + body


def _plain_source_fm(h: str, extra: str = "") -> str:
    return (
        "attributed_to: personal\n"
        "collected_at:\n"
        "- note: 일괄 적재 (chat paste); 아주 긴 메모가 여기에 들어가서 YAML 출력 폭을 넘어가는 경우를\n"
        "    재현합니다\n"
        "  precision: second\n"
        "  source: manual-batch-ingest\n"
        "  timezone: Europe/Berlin\n"
        "  value: '2026-12-04T18:15:00+01:00'\n"
        f"content_hash: {h}\n"
        "created_at:\n"
        "- precision: day\n"
        "  timezone: Europe/Berlin\n"
        "  value: '2026-11-05'\n"
        "domain: personal\n"
        f"{extra}"
        "embedded_assets: []\n"
        "entry_id: 7bc39dd8-640a-5f4f-983d-cb8f05d6e984\n"
        "kind: source\n"
        "schema_version: 7\n"
        "sensitivity: private\n"
        "title: QT 아모스 2장\n"
        "word_count: 999\n"
    )


def _fm_json_source() -> str:
    fm = {
        "attributed_to": "personal",
        "created_at": [{"precision": "day", "timezone": "Europe/Berlin",
                        "value": "2024-03-01"}],
        "domain": "personal",
        "embedded_assets": [
            {"description": "표지 사진", "path": "gorae-resources/cover.png"},
            {"description": "second", "path": "gorae-resources/b.png"},
        ],
        "entry_id": "11111111-2222-5333-8444-555555555555",
        "kind": "source",
        "schema_version": 7,
        "sensitivity": "private",
        "title": "독서 노트",
        "word_count": 3,
    }
    fm["content_hash"] = fm_json_hash(fm)
    text = yaml.safe_dump(fm, sort_keys=True, allow_unicode=True)
    return _doc(text, "![표지](gorae-resources/cover.png)\n짧은 독서 노트 본문\n",
                blank=True)


def _claim() -> str:
    fm = {
        "agent_kind": "claude-code",
        "content_hash": "",
        "created_at": "2026-06-01T10:51:28+02:00",
        "entry_id": "da742f56-de2e-5380-97d1-fa5e1deab07a",
        "kind": "claim",
        "schema_version": 7,
        "sensitivity": "public",
        "statement": "A claim node",
    }
    fm["content_hash"] = fm_json_hash(fm)
    return _doc(yaml.safe_dump(fm, sort_keys=True, allow_unicode=True),
                "\n## Rule\nDo the thing.\n")


@dataclass(frozen=True)
class Case:
    name: str
    filename: str
    text: str
    kind: str          # "source" | "claim"
    hash_shape: str    # body | fm_json | raw_body | unknown | missing | n/a


def corpus() -> list[Case]:
    body_ok = _plain_source_fm(body_hash(_BODY_PLAIN))
    raw_body = _plain_source_fm(raw_body_hash(_BODY_PLAIN + "\n"))
    unknown = _plain_source_fm(
        "sha256:" + "0" * 64,
        extra=(
            "edited_at:\n"
            "- value: '2026-09-19T20:17:25+02:00'\n"
            "  precision: second\n"
            "  timezone: Europe/Berlin\n"
            "links:\n"
            "- rel: references\n"
            "  to: c693e078-fdcf-5089-8b3c-c37185b7186d\n"
            "provenance: personal\n"
        ),
    )
    unquoted_ts = (
        "# legacy comment line kept verbatim\n"
        "created: 2026-06-01T10:51:28+02:00\n"
        "entry_id: abc-legacy\n"
        "kind: source\n"
        "schema_version: 4\n"
        "title: 'quoted: title'\n"
        "word_count: 1\n"
    )
    fresh = (
        "attributed_to: personal\n"
        "created_at:\n"
        "- precision: day\n"
        "  timezone: Europe/Berlin\n"
        "  value: '2026-11-02'\n"
        "domain: personal\n"
        "entry_id: PENDING\n"
        "kind: source\n"
        "schema_version: 7\n"
        "sensitivity: private\n"
        "title: QT 빌레몬서 1장\n"
    )
    unsorted = (
        "title: unsorted keys\n"
        "kind: source\n"
        f"content_hash: {body_hash(_BODY_CODE)}\n"
        "entry_id: 22222222-3333-5444-8555-666666666666\n"
        "schema_version: 7\n"
        "embedded_assets:\n"
        "- images/cover.png\n"
        "word_count: 1\n"
    )
    folded = (
        "content_hash: " + body_hash("") + "\n"
        "entry_id: 33333333-4444-5555-8666-777777777777\n"
        "kind: source\n"
        "note: >\n"
        "  folded scalar that\n"
        "  spans lines\n"
        "schema_version: 7\n"
        "title: empty body\n"
        "word_count: 0\n"
    )
    return [
        Case("body_hash_no_blank", "amos-02-261105.md",
             _doc(body_ok, _BODY_PLAIN), "source", "body"),
        Case("body_hash_blank_line", "with-blank.md",
             _doc(body_ok, _BODY_PLAIN, blank=True), "source", "body"),
        Case("fm_json_dict_assets", "shiokari-pass.md", _fm_json_source(),
             "source", "fm_json"),
        Case("raw_body_hash", "2024-01-01-talk-abc.md",
             _doc(raw_body, _BODY_PLAIN + "\n"), "source", "raw_body"),
        Case("unknown_hash_legacy_keys", "luke-01-260513.md",
             _doc(unknown, _BODY_PLAIN, blank=True), "source", "unknown"),
        Case("unquoted_timestamp_comment", "legacy-note.md",
             _doc(unquoted_ts, "one\n"), "source", "missing"),
        Case("fresh_pending_no_hash", "한글-파일명.md",
             _doc(fresh, _BODY_PLAIN), "source", "missing"),
        Case("unsorted_code_block_no_eof_newline", "code.md",
             _doc(unsorted, _BODY_CODE), "source", "body"),
        Case("folded_scalar_empty_body", "empty.md", _doc(folded, ""),
             "source", "body"),
        Case("claim_fm_json", "a-claim-da742f56.md", _claim(), "claim", "n/a"),
    ]
