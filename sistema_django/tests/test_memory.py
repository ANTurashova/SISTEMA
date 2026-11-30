from bot.memory.apply import Scope, apply_entries


async def test_updates_preserve_manual_notes_and_archive_old_decision(tmp_path):
    file = tmp_path / "sphere.md"
    file.write_text("# Сфера\n\nРучная заметка\n\n## Решения\n- **color**: Синий.\n")
    entry = {"file": "sphere.md", "section": "Решения", "key": "color", "text": "Красный"}
    report = await apply_entries([entry], Scope(tmp_path), today="2026-11-19")
    text = file.read_text()
    assert "Ручная заметка" in text and "Красный" in text
    assert "Синий" in text.split("## Архив")[1]
    assert [change.key for change in report.applied] == ["color"]
    assert not (await apply_entries([entry], Scope(tmp_path))).applied


async def test_path_validation_and_manager_access(tmp_path):
    sphere = tmp_path / "spheres" / "beta"
    (sphere / "agents/general").mkdir(parents=True)
    status = sphere / "status.md"
    entry = {"file": "status.md", "rewrite": "Новая сводка."}
    agent = Scope(sphere, agent="general")
    assert (await apply_entries([entry], agent)).applied and status.read_text() == "Новая сводка.\n"
    manager = Scope(tmp_path, is_manager=True, agent="general")
    assert (await apply_entries([{**entry, "file": "spheres/beta/status.md"}], manager)).rejected
    status.unlink()
    outside = tmp_path / "outside.md"
    outside.write_text("не менять")
    status.symlink_to(outside)
    report = await apply_entries([
        entry, {**entry, "file": "./../../outside.md"}, {**entry, "file": str(outside)}
    ], agent)
    assert len(report.rejected) == 3 and outside.read_text() == "не менять"


async def test_compact_cannot_replace_approved_decision(tmp_path):
    file = tmp_path / "sphere.md"
    file.write_text("# Сфера\n\n## Решения\n- **color**: Синий.\n")
    base = {"file": "sphere.md", "section": "Решения", "text": "Красный"}
    report = await apply_entries([
        {**base, "key": "color"}, {**base, "key": "other"}, {**base, "key": "color", "remove": True}
    ], Scope(tmp_path), from_compact=True)
    text = file.read_text()
    assert len(report.rejected) == 2 and len(report.applied) == 1
    assert "**color**: Синий" in text
    assert "**other**: Красный (подтвердить)" in text.split("## Открытые вопросы")[1]
