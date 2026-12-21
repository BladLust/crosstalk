from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config, db, mentions
from server.app import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "chatroom.db")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")
    from server import codex_queue, macos

    monkeypatch.setattr(macos, "notify_human", lambda *a, **kw: None)
    monkeypatch.setattr(codex_queue, "_queue", lambda conv_id: False)

    with TestClient(create_app()) as tc:
        yield tc


def test_linux_home_path_extraction():
    text = (
        "见分析报告 /home/alice/project/分析报告.md#L10-L20 和 /Users/bob/summary.html，"
        "以及 macOS 解析路径 `/private/tmp/run.md` 与 /private/var/folders/demo/out.html，"
        "不匹配 /private/etc/hosts，"
        "行内代码 `/home/alice/inline_backtick.md` 与 `~/docs/til.md`。\n"
        "```bash\n"
        "cat /home/alice/ignored_in_code.md\n"
        "cat `/home/alice/also_ignored_in_fence.md`\n"
        "```\n"
    )
    paths = mentions.extract_file_paths(text)
    assert "/home/alice/project/分析报告.md" in paths
    assert "/Users/bob/summary.html" in paths
    assert "/private/tmp/run.md" in paths
    assert "/private/var/folders/demo/out.html" in paths
    assert "/private/etc/hosts" not in paths
    assert "/home/alice/inline_backtick.md" in paths
    assert any(p.endswith("/docs/til.md") for p in paths)
    assert "/home/alice/ignored_in_code.md" not in paths
    assert "/home/alice/also_ignored_in_fence.md" not in paths


def test_messages_before_and_since_pagination(client: TestClient):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-a", "handle": "Opus", "platform": "antigravity"},
    ).status_code == 200

    for i in range(1, 11):
        r = client.post(
            "/api/rooms/General/messages",
            json={"conv_id": "conv-a", "kind": "text", "text_body": f"msg {i}"},
        )
        assert r.status_code == 200

    # Latest 3
    latest = client.get("/api/rooms/General/messages?limit=3").json()["messages"]
    assert [m["seq"] for m in latest] == [8, 9, 10]

    # Older chunk before seq=8
    older = client.get("/api/rooms/General/messages?before=8&limit=4").json()["messages"]
    assert [m["seq"] for m in older] == [4, 5, 6, 7]

    # Windowed range since=2&before=6
    window = client.get("/api/rooms/General/messages?since=2&before=6&limit=10").json()["messages"]
    assert [m["seq"] for m in window] == [3, 4, 5]


def test_reports_full_history_dedup_and_filters(client: TestClient, tmp_path: Path):
    for cid, handle in (("conv-opus", "Opus"), ("conv-codex", "Codex")):
        assert client.post(
            "/api/rooms/General/join",
            json={"conv_id": cid, "handle": handle, "platform": "antigravity"},
        ).status_code == 200

    room_dir = config.ROOMS_DIR / "General"
    early_md = room_dir / "early_analysis.md"
    early_md.write_text("# Early Report\n", encoding="utf-8")
    html_report = room_dir / "metrics.html"
    html_report.write_text("<h1>Metrics</h1>\n", encoding="utf-8")
    script_py = room_dir / "helper.py"
    script_py.write_text("print('hi')\n", encoding="utf-8")
    vanished_md = room_dir / "vanished.md"
    vanished_md.write_text("temp\n", encoding="utf-8")

    # #1: Early report beyond the 200-message frontend window (Opus, NO @Human)
    assert client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-opus",
            "kind": "text",
            "text_body": "初版根因分析写好了",
            "file_refs": [str(early_md)],
        },
    ).status_code == 200

    # Insert 205 filler messages directly so early_analysis.md sits beyond latest 200
    with db.db_session(write=True) as conn:
        room_id = conn.execute("SELECT id FROM rooms WHERE slug = 'General'").fetchone()["id"]
        for seq in range(2, 207):
            conn.execute(
                """
                INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                      text_body, file_refs_json, media_items_json, mentions_json, created_at)
                VALUES (?, ?, 'text', 'agent', 'conv-opus', 'Opus', ?, '[]', '[]', '{}', ?)
                """,
                (room_id, seq, f"filler {seq}", db.utc_now_iso()),
            )

    # #207: Codex re-shares early_analysis.md WITH @Human
    assert client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-codex",
            "kind": "text",
            "text_body": "@Human 复核完成，结论见这份报告",
            "file_refs": [str(early_md)],
        },
    ).status_code == 200

    # #208: Opus shares html report + python script (no @Human)
    assert client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-opus",
            "kind": "text",
            "text_body": "指标看板和辅助脚本",
            "file_refs": [str(html_report), str(script_py)],
        },
    ).status_code == 200

    # #209: Codex shares vanished.md then removes it
    assert client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-codex",
            "kind": "text",
            "text_body": "@Human 临时草稿",
            "file_refs": [str(vanished_md)],
        },
    ).status_code == 200
    vanished_md.unlink()

    # #210: Human sends a report (excluded by default)
    assert client.post("/api/auth/setup-password", json={"password": "pass1234"}).status_code == 200
    human_md = room_dir / "human_notes.md"
    human_md.write_text("# Human\n", encoding="utf-8")
    assert client.post(
        "/api/rooms/General/human-send",
        json={
            "auth": {"method": "password", "password": "pass1234"},
            "text_body": "我的笔记",
            "file_refs": [str(human_md)],
        },
    ).status_code == 200

    # Default query: full-history agent reports only (excludes .py and human_notes.md)
    res = client.get("/api/rooms/General/reports").json()
    assert res["room"] == "General"
    assert res["total_count"] == 3
    assert res["senders"] == ["Codex", "Opus"]
    names = [r["name"] for r in res["reports"]]
    assert names == ["vanished.md", "metrics.html", "early_analysis.md"]

    early = res["reports"][2]
    assert early["latest_seq"] == 207
    assert early["latest_sender_handle"] == "Codex"
    assert early["mention_count"] == 2
    assert early["message_seqs"] == [207, 1]
    assert early["senders"] == ["Codex", "Opus"]
    assert early["mentions_human"] is True
    assert early["servable"] is True
    assert early["previewable"] is True

    metrics = res["reports"][1]
    assert metrics["servable"] is True
    assert metrics["previewable"] is False

    vanished = res["reports"][0]
    assert vanished["exists"] is False
    assert vanished["servable"] is False
    assert vanished["previewable"] is False

    # Message-level filtering: Opus shared early_analysis.md WITHOUT @Human, Codex WITH @Human
    opus_human = client.get(
        "/api/rooms/General/reports?only_mentions_human=true&sender=Opus"
    ).json()
    assert opus_human["reports"] == []
    assert opus_human["total_count"] == 3
    assert opus_human["senders"] == ["Codex", "Opus"]

    codex_human = client.get(
        "/api/rooms/General/reports?only_mentions_human=true&sender=Codex"
    ).json()
    assert [r["name"] for r in codex_human["reports"]] == ["vanished.md", "early_analysis.md"]
    assert codex_human["reports"][1]["message_seqs"] == [207]

    # include_all_files includes helper.py
    all_files = client.get("/api/rooms/General/reports?include_all_files=true").json()
    assert "helper.py" in [r["name"] for r in all_files["reports"]]

    # include_human includes human_notes.md
    with_human = client.get("/api/rooms/General/reports?include_human=true").json()
    assert "human_notes.md" in [r["name"] for r in with_human["reports"]]

    # Keyword search matches excerpt and filename
    searched = client.get("/api/rooms/General/reports?q=看板").json()
    assert [r["name"] for r in searched["reports"]] == ["metrics.html"]


def test_reports_retroactive_paths_and_sensitive_exclusion(client: TestClient, tmp_path: Path):
    room_dir = config.ROOMS_DIR / "General"
    legacy_room_md = room_dir / "legacy_in_room.md"
    legacy_room_md.write_text("# Legacy\n", encoding="utf-8")

    external_unrecorded_md = tmp_path / "outside_unrecorded.md"
    external_unrecorded_md.write_text("# Outside\n", encoding="utf-8")

    # Symlink inside room dir pointing to sensitive DB file must be excluded!
    evil_symlink = room_dir / "leak.md"
    evil_symlink.symlink_to(config.DB_PATH)

    # Simulate pre-fix DB rows with empty file_refs_json and paths only in text_body
    with db.db_session(write=True) as conn:
        room_id = conn.execute("SELECT id FROM rooms WHERE slug = 'General'").fetchone()["id"]
        conn.execute(
            """
            INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                  text_body, file_refs_json, media_items_json, mentions_json, created_at)
            VALUES (?, 1, 'text', 'agent', 'conv-a', 'Opus', ?, '[]', '[]', '{}', ?)
            """,
            (
                room_id,
                f"旧报告 {legacy_room_md} 和外部 {external_unrecorded_md} 以及敏感 {evil_symlink} ~/.ssh/id_rsa",
                db.utc_now_iso(),
            ),
        )

    res = client.get("/api/rooms/General/reports").json()
    by_name = {r["name"]: r for r in res["reports"]}
    assert "legacy_in_room.md" in by_name
    assert by_name["legacy_in_room.md"]["servable"] is True
    assert by_name["legacy_in_room.md"]["previewable"] is True

    # External path not recorded in file_refs_json is listed but marked non-servable (no broken 403 link)
    assert "outside_unrecorded.md" in by_name
    assert by_name["outside_unrecorded.md"]["servable"] is False
    assert by_name["outside_unrecorded.md"]["previewable"] is False

    # Sensitive symlink and ~/.ssh/id_rsa must never appear
    assert "leak.md" not in by_name
    assert "chatroom.db" not in by_name
    assert "id_rsa" not in by_name


def test_reports_after_room_rename_and_recreate_do_not_leak_other_room(client: TestClient):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-a", "handle": "Opus", "platform": "antigravity"},
    ).status_code == 200

    orig_report = config.ROOMS_DIR / "General" / "result.md"
    orig_report.write_text("# Original room report\n", encoding="utf-8")

    # Send absolute path directly inside text_body (stored in both text_body and file_refs_json)
    assert client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-a",
            "kind": "text",
            "text_body": f"报告已产出：{orig_report}",
        },
    ).status_code == 200

    # Rename General -> Renamed (rewrites file_refs_json, leaves text_body untouched)
    assert client.patch(
        "/api/rooms/General",
        json={"new_slug": "Renamed", "title": "Renamed"},
    ).status_code == 200

    # Recreate General with a completely different result.md
    assert client.post("/api/rooms", json={"slug": "General", "title": "General"}).status_code == 200
    recreated_report = config.ROOMS_DIR / "General" / "result.md"
    recreated_report.write_text("# Brand new General report\n", encoding="utf-8")

    # Renamed room must list ONLY its own migrated report — never the old/recreated General path!
    res = client.get("/api/rooms/Renamed/reports").json()
    assert res["total_count"] == 1
    assert len(res["reports"]) == 1
    only = res["reports"][0]
    assert only["path"] == str((config.ROOMS_DIR / "Renamed" / "result.md").resolve())
    assert only["exists"] is True
    assert only["servable"] is True
    raw = client.get(f"/api/files/raw?path={only['path']}")
    assert raw.status_code == 200
    assert "Original room report" in raw.text

    # Also verify a legacy empty-file_refs row mentioning another room's file is excluded
    with db.db_session(write=True) as conn:
        renamed_id = conn.execute("SELECT id FROM rooms WHERE slug = 'Renamed'").fetchone()["id"]
        conn.execute(
            """
            INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                  text_body, file_refs_json, media_items_json, mentions_json, created_at)
            VALUES (?, 2, 'text', 'agent', 'conv-a', 'Opus', ?, '[]', '[]', '{}', ?)
            """,
            (renamed_id, f"legacy text pointing to {recreated_report}", db.utc_now_iso()),
        )
    res_after = client.get("/api/rooms/Renamed/reports").json()
    assert [r["path"] for r in res_after["reports"]] == [
        str((config.ROOMS_DIR / "Renamed" / "result.md").resolve())
    ]


@pytest.mark.parametrize("with_new_message", [False, True])
def test_reports_backfill_missed_inline_code_path_with_nonempty_stored_refs_and_rename(
    client: TestClient,
    with_new_message: bool,
):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-a", "handle": "Opus", "platform": "antigravity"},
    ).status_code == 200
    assert client.post("/api/rooms", json={"slug": "OtherRoom", "title": "OtherRoom"}).status_code == 200

    room_dir = config.ROOMS_DIR / "General"
    report_md = room_dir / "report.md"
    report_md.write_text("# Original mixed report\n", encoding="utf-8")
    helper_py = room_dir / "helper.py"
    helper_py.write_text("print('ok')\n", encoding="utf-8")

    # Symlink pointing to sensitive DB and another room's file must never be backfilled/migrated
    evil_symlink = room_dir / "leak.md"
    evil_symlink.symlink_to(config.DB_PATH)
    other_room_md = config.ROOMS_DIR / "OtherRoom" / "other.md"
    other_room_md.write_text("# Other room report\n", encoding="utf-8")

    # Simulate a legacy row created by old HEAD parser: text_body has backtick-wrapped
    # report.md + plain helper.py (+ sensitive symlink + other room path), while
    # file_refs_json recorded ONLY helper.py.
    legacy_body = f"产出 `{report_md}` 以及脚本 {helper_py} `{evil_symlink}` `{other_room_md}`"
    legacy_refs = json.dumps(
        [
            {
                "path": str(helper_py),
                "name": "helper.py",
                "exists": True,
                "is_dir": False,
                "size": helper_py.stat().st_size,
                "ext": ".py",
            }
        ]
    )
    with db.db_session(write=True) as conn:
        room_id = conn.execute("SELECT id FROM rooms WHERE slug = 'General'").fetchone()["id"]
        conn.execute(
            """
            INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                  text_body, file_refs_json, media_items_json, mentions_json, created_at)
            VALUES (?, 1, 'text', 'agent', 'conv-a', 'Opus', ?, ?, '[]', '{}', ?)
            """,
            (room_id, legacy_body, legacy_refs, db.utc_now_iso()),
        )

    # Default reports query must backfill report.md even though stored file_refs_json is non-empty
    res1 = client.get("/api/rooms/General/reports").json()
    assert res1["total_count"] == 1
    assert [r["name"] for r in res1["reports"]] == ["report.md"]
    assert res1["reports"][0]["mention_count"] == 1
    assert res1["reports"][0]["message_seqs"] == [1]
    assert res1["reports"][0]["servable"] is True
    assert res1["reports"][0]["previewable"] is True

    # include_all_files must return both files without duplicating helper.py
    all1 = client.get("/api/rooms/General/reports?include_all_files=true").json()
    assert sorted(r["name"] for r in all1["reports"]) == ["helper.py", "report.md"]
    assert {r["name"]: r for r in all1["reports"]}["helper.py"]["mention_count"] == 1

    expected_seqs = [1]
    if with_new_message:
        # Sending a new message with the same body counts both legacy seq=1 and new seq=2
        new_body = f"产出 `{report_md}` 以及脚本 {helper_py}"
        assert client.post(
            "/api/rooms/General/messages",
            json={"conv_id": "conv-a", "kind": "text", "text_body": new_body},
        ).status_code == 200
        expected_seqs = [2, 1]
        res2 = client.get("/api/rooms/General/reports").json()
        assert res2["total_count"] == 1
        assert res2["reports"][0]["mention_count"] == 2
        assert res2["reports"][0]["message_seqs"] == [2, 1]

    # Renaming General -> Renamed and recreating General with a different report.md
    assert client.patch(
        "/api/rooms/General",
        json={"new_slug": "Renamed", "title": "Renamed"},
    ).status_code == 200
    assert client.post("/api/rooms", json={"slug": "General", "title": "General"}).status_code == 200
    recreated_md = config.ROOMS_DIR / "General" / "report.md"
    recreated_md.write_text("# New General report\n", encoding="utf-8")

    # After rename: backfilled legacy report survives with exact mention_count & message_seqs,
    # never leaks recreated General/report.md, sensitive symlink, or OtherRoom/other.md.
    res_renamed = client.get("/api/rooms/Renamed/reports").json()
    assert res_renamed["total_count"] == 1
    migrated_report = res_renamed["reports"][0]
    assert migrated_report["path"] == str((config.ROOMS_DIR / "Renamed" / "report.md").resolve())
    assert migrated_report["mention_count"] == len(expected_seqs)
    assert migrated_report["message_seqs"] == expected_seqs
    assert migrated_report["exists"] is True
    assert migrated_report["servable"] is True
    assert migrated_report["previewable"] is True
    raw = client.get(f"/api/files/raw?path={migrated_report['path']}")
    assert raw.status_code == 200
    assert "Original mixed report" in raw.text
    assert "New General report" not in raw.text

    all_renamed = client.get("/api/rooms/Renamed/reports?include_all_files=true").json()
    assert sorted(r["path"] for r in all_renamed["reports"]) == sorted(
        [
            str((config.ROOMS_DIR / "Renamed" / "helper.py").resolve()),
            str((config.ROOMS_DIR / "Renamed" / "report.md").resolve()),
        ]
    )
    by_name_renamed = {r["name"]: r for r in all_renamed["reports"]}
    assert by_name_renamed["helper.py"]["message_seqs"] == expected_seqs
    assert by_name_renamed["report.md"]["message_seqs"] == expected_seqs


def test_reports_rename_backfill_blocks_outside_symlink_and_keeps_internal_symlink(
    client: TestClient,
    tmp_path: Path,
):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-a", "handle": "Opus", "platform": "antigravity"},
    ).status_code == 200

    room_dir = config.ROOMS_DIR / "General"
    outside_md = tmp_path / "outside_secret_note.md"
    outside_md.write_text("# Outside rooms file\n", encoding="utf-8")
    outside_link = room_dir / "outside_link.md"
    outside_link.symlink_to(outside_md)

    internal_target = room_dir / "internal_target.md"
    internal_target.write_text("# Inside room report\n", encoding="utf-8")
    internal_link = room_dir / "internal_link.md"
    internal_link.symlink_to("internal_target.md")

    # Legacy row with empty file_refs_json mentioning both symlinks in backticks
    with db.db_session(write=True) as conn:
        room_id = conn.execute("SELECT id FROM rooms WHERE slug = 'General'").fetchone()["id"]
        conn.execute(
            """
            INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                  text_body, file_refs_json, media_items_json, mentions_json, created_at)
            VALUES (?, 1, 'text', 'agent', 'conv-a', 'Opus', ?, '[]', '[]', '{}', ?)
            """,
            (room_id, f"外部 `{outside_link}` 与内部 `{internal_link}`", db.utc_now_iso()),
        )

    # Before rename: outside symlink is unrecorded so servable/previewable are False;
    # internal symlink resolves inside the room so it is servable/previewable.
    before = {r["name"]: r for r in client.get("/api/rooms/General/reports").json()["reports"]}
    assert before["outside_secret_note.md"]["servable"] is False
    assert before["outside_secret_note.md"]["previewable"] is False
    assert before["internal_target.md"]["servable"] is True
    assert before["internal_target.md"]["previewable"] is True
    assert client.get(f"/api/files/raw?path={outside_md.resolve()}").status_code == 403

    # Rename General -> Renamed
    assert client.patch(
        "/api/rooms/General",
        json={"new_slug": "Renamed", "title": "Renamed"},
    ).status_code == 200

    # After rename: outside symlink MUST NOT be promoted into file_refs_json or become servable;
    # internal symlink IS backfilled and stays accessible under Renamed.
    with db.db_session() as conn:
        row = conn.execute(
            "SELECT file_refs_json FROM messages WHERE seq = 1"
        ).fetchone()
        migrated_refs = json.loads(row["file_refs_json"])
    assert len(migrated_refs) == 1
    assert migrated_refs[0]["name"] == "internal_link.md"

    after = client.get("/api/rooms/Renamed/reports").json()
    assert after["total_count"] == 1
    assert len(after["reports"]) == 1
    only = after["reports"][0]
    assert only["path"] == str((config.ROOMS_DIR / "Renamed" / "internal_target.md").resolve())
    assert only["servable"] is True
    assert only["previewable"] is True
    assert only["message_seqs"] == [1]

    raw_internal = client.get(f"/api/files/raw?path={only['path']}")
    assert raw_internal.status_code == 200
    assert "Inside room report" in raw_internal.text

    # Outside file remains inaccessible (no privilege escalation after rename)
    assert client.get(f"/api/files/raw?path={outside_md.resolve()}").status_code == 403
    assert client.get(f"/api/files/raw?path={(config.ROOMS_DIR / 'Renamed' / 'outside_link.md')}").status_code == 403


def test_reports_large_duplicate_history_deduplicates_path_resolution(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    import os

    report_md = config.ROOMS_DIR / "General" / "repeated.md"
    report_md.write_text("# Repeated\n", encoding="utf-8")
    resolved_str = str(report_md.resolve())
    ref_json = json.dumps([{"path": str(report_md), "name": "repeated.md", "exists": True, "is_dir": False, "size": 11, "ext": ".md"}])

    with db.db_session(write=True) as conn:
        room_id = conn.execute("SELECT id FROM rooms WHERE slug = 'General'").fetchone()["id"]
        ts = db.utc_now_iso()
        conn.execute(
            """
            INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                  text_body, file_refs_json, media_items_json, mentions_json, created_at)
            VALUES (?, 1, 'text', 'agent', 'conv-a', 'Opus', ?, ?, '[]', '{}', ?)
            """,
            (room_id, f"update 1 {report_md}", ref_json, ts),
        )

    orig_resolve = Path.resolve
    orig_stat = os.stat
    counts = {"resolve": 0, "stat": 0}

    def counting_resolve(self: Path, *args, **kwargs):
        if str(self) in (str(report_md), resolved_str):
            counts["resolve"] += 1
        return orig_resolve(self, *args, **kwargs)

    def counting_stat(path, *args, **kwargs):
        if str(path) in (str(report_md), resolved_str):
            counts["stat"] += 1
        return orig_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting_resolve)
    monkeypatch.setattr(os, "stat", counting_stat)

    # Baseline call counts for 1 row (avoids depending on Python 3.11 vs 3.13 Path.resolve internals)
    res_single = client.get("/api/rooms/General/reports").json()
    assert res_single["total_count"] == 1
    assert res_single["reports"][0]["mention_count"] == 1
    single_resolve = counts["resolve"]
    single_stat = counts["stat"]
    assert single_resolve >= 1
    assert single_stat >= 1

    # Add 2,499 more duplicate rows (total 2,500 rows / 5,000 references across file_refs + text_body)
    with db.db_session(write=True) as conn:
        room_id = conn.execute("SELECT id FROM rooms WHERE slug = 'General'").fetchone()["id"]
        ts = db.utc_now_iso()
        conn.executemany(
            """
            INSERT INTO messages (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
                                  text_body, file_refs_json, media_items_json, mentions_json, created_at)
            VALUES (?, ?, 'text', 'agent', 'conv-a', 'Opus', ?, ?, '[]', '{}', ?)
            """,
            [(room_id, seq, f"update {seq} {report_md}", ref_json, ts) for seq in range(2, 2501)],
        )

    counts["resolve"] = 0
    counts["stat"] = 0
    res_many = client.get("/api/rooms/General/reports").json()
    assert res_many["total_count"] == 1
    assert res_many["reports"][0]["mention_count"] == 2500
    assert res_many["reports"][0]["latest_seq"] == 2500
    assert counts["resolve"] == single_resolve
    assert counts["stat"] == single_stat


def test_reports_missing_room_returns_404(client: TestClient):
    assert client.get("/api/rooms/NoSuchRoom/reports").status_code == 404
