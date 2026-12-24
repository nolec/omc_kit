from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_codex_review_documents_single_primary_recommendation() -> None:
    skill = ROOT / "templates/.agents/skills/omc-review/SKILL.md"
    text = skill.read_text(encoding="utf-8")
    assert "주추천 1개" in text
    assert "자동으로 진행하지는 않습니다." in text
    assert "배포 준비 명시 + ship_intent_explicit=yes면 `배포 준비 점검`" in text


def test_retained_skills_do_not_send_users_to_removed_skills() -> None:
    retained = {"qa", "lesson", "wip", "cleanup", "status", "review", "reentry"}
    removed = {"plan", "task", "ship", "retro", "office-hours", "investigate",
               "autopilot", "critique", "ceo-review", "benchmark", "dashboard"}
    for skill in retained:
        relative = Path(".agents/skills") / f"omc-{skill}" / "SKILL.md"
        source = (ROOT / relative).read_text(encoding="utf-8")
        assert source == (ROOT / "templates" / relative).read_text(encoding="utf-8")
        for name in removed:
            assert f"$omc-{name}" not in source, (skill, name)
