from pathlib import Path

import pytest

from pigeon.content import load_content
from pigeon.services import achievements

CONTENT = Path(__file__).resolve().parents[2] / "content"


def test_repository_content_loads() -> None:
    content = load_content(CONTENT)
    assert len(content.fortunes) >= 30
    assert set(content.achievements) == set(achievements.CODES)


def test_achievement_without_text_fails_at_startup(tmp_path) -> None:
    (tmp_path / "fortunes.yaml").write_text(
        (CONTENT / "fortunes.yaml").read_text(), encoding="utf-8"
    )
    (tmp_path / "achievements.yaml").write_text(
        "sniper:\n  name: x\n  description: y\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="early_bird"):
        load_content(tmp_path)


def test_empty_fortunes_fail_at_startup(tmp_path) -> None:
    (tmp_path / "fortunes.yaml").write_text("[]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fortunes"):
        load_content(tmp_path)


def test_repository_has_enough_pigeons_and_phrases() -> None:
    content = load_content(CONTENT)
    assert len(content.names) >= 36
    assert len(content.arrivals) >= 10
    assert content.shoos.actions and content.shoos.stayed and content.shoos.flew


def test_repeated_name_fails_at_startup(tmp_path) -> None:
    _copy_content(tmp_path)
    (tmp_path / "names.yaml").write_text("- Гена\n- Гена\n", encoding="utf-8")
    with pytest.raises(ValueError, match="names"):
        load_content(tmp_path)


def test_arrival_phrase_without_a_name_fails_at_startup(tmp_path) -> None:
    _copy_content(tmp_path)
    (tmp_path / "arrivals.yaml").write_text("- Курлык.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="arrivals"):
        load_content(tmp_path)


def test_empty_shoo_reactions_fail_at_startup(tmp_path) -> None:
    _copy_content(tmp_path)
    (tmp_path / "shoos.yaml").write_text("actions: [a]\nstayed: [b]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="flew"):
        load_content(tmp_path)


def _copy_content(target) -> None:
    for path in CONTENT.glob("*.yaml"):
        (target / path.name).write_text(path.read_text("utf-8"), "utf-8")


def test_every_offered_timezone_is_real() -> None:
    timezones = load_content(CONTENT).timezones
    assert timezones["Москва"] == "Europe/Moscow"
    assert len(set(timezones.values())) == len(timezones)


def test_wrong_timezone_fails_at_startup(tmp_path) -> None:
    _copy_content(tmp_path)
    (tmp_path / "timezones.yaml").write_text("Москва: Europe/Mars\n", encoding="utf-8")
    with pytest.raises(Exception, match="Mars"):
        load_content(tmp_path)


def test_dove_names_are_female_unique_and_separate_from_pigeon_names() -> None:
    content = load_content(CONTENT)
    assert content.dove_names
    assert len(set(content.dove_names)) == len(content.dove_names)
    assert not set(content.dove_names) & set(content.names)
    assert "Эдик" not in content.dove_names


def _content_copy(tmp_path):
    for path in CONTENT.glob("*.yaml"):
        (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")


@pytest.mark.parametrize(
    ("doves", "error"),
    [
        ("[]\n", "doves.yaml"),
        ("- Глаша\n- Глаша\n", "unique"),
        ("- Глаша\n- Гена\n", "shares names"),
    ],
)
def test_broken_dove_names_fail_at_startup(tmp_path, doves, error) -> None:
    _content_copy(tmp_path)
    (tmp_path / "doves.yaml").write_text(doves, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        load_content(tmp_path)


def test_missing_dove_names_fail_at_startup(tmp_path) -> None:
    _content_copy(tmp_path)
    (tmp_path / "doves.yaml").unlink()
    with pytest.raises(FileNotFoundError):
        load_content(tmp_path)


def test_repository_riddles_load() -> None:
    content = load_content(CONTENT)
    assert len(content.riddles) >= 24
    assert len({r.id for r in content.riddles}) == len(content.riddles)
    for r in content.riddles:
        assert len(r.options) == 3
        assert len({o.casefold().replace("ё", "е") for o in r.options}) == 3
        assert r.answer in (1, 2, 3)
        assert all(o.strip() and len(o) <= 64 for o in r.options)


VALID_RIDDLE = {"id": "r1", "text": "Вопрос?", "options": ["а", "б", "в"], "answer": 1}


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        ({"options": ["а", "а", "в"]}, "differ"),
        ({"options": ["а", "А", "в"]}, "differ"),
        ({"options": ["а", "б"]}, "3 options"),
        ({"options": ["а", "б", ""]}, "option"),
        ({"options": ["а", "б", "ы" * 65]}, "option"),
        ({"answer": 0}, "answer"),
        ({"answer": 4}, "answer"),
        ({"answer": "1"}, "answer"),
        ({"text": "  "}, "text"),
        ({"id": "Bad_Id"}, "id"),
        ({"extra": 1}, "fields"),
    ],
)
def test_broken_riddles_fail_at_startup(tmp_path, mutate, error) -> None:
    import yaml

    _copy_content(tmp_path)
    item = dict(VALID_RIDDLE) | mutate
    (tmp_path / "riddles.yaml").write_text(
        yaml.safe_dump([item], allow_unicode=True), encoding="utf-8"
    )
    with pytest.raises(ValueError, match=error):
        load_content(tmp_path)


def test_duplicate_riddle_ids_fail_at_startup(tmp_path) -> None:
    import yaml

    _copy_content(tmp_path)
    (tmp_path / "riddles.yaml").write_text(
        yaml.safe_dump([VALID_RIDDLE, dict(VALID_RIDDLE, text="Другой?")], allow_unicode=True),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate riddle id"):
        load_content(tmp_path)


def test_empty_riddles_fail_at_startup(tmp_path) -> None:
    _copy_content(tmp_path)
    (tmp_path / "riddles.yaml").write_text("[]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="riddles"):
        load_content(tmp_path)
