from pathlib import Path
from types import SimpleNamespace

import pytest

from europython_discord.workshops.cog import RegistrationStore, WorkshopsCog
from europython_discord.workshops.workshop import load_workshops

REPO_ROOT = Path(__file__).parents[2]


def _write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "workshops.toml"
    path.write_text(content)
    return path


def test_shipped_workshops_file_is_valid() -> None:
    workshops = load_workshops(REPO_ROOT / "workshops.toml")
    assert workshops
    assert [t.date for t in workshops] == sorted(t.date for t in workshops)


def test_workshops_are_sorted_and_get_local_time_markup(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
        [[workshop]]
        id = "b"
        title = "Second"
        presenters = ["A", "B"]
        date = 2026-10-27T10:00:00+00:00
        url = "https://example.com/b"

        [[workshop]]
        id = "a"
        title = "First"
        presenters = ["C"]
        date = 2026-10-26T10:00:00+02:00
        url = "https://example.com/a"
        """,
    )
    first, second = load_workshops(path)
    assert (first.id, second.id) == ("a", "b")
    assert first.local_time == "<t:1793001600:f>"
    assert second.presenters_text == "A, B"


def test_duplicated_ids_are_rejected(tmp_path: Path) -> None:
    entry = """
        [[workshop]]
        id = "a"
        title = "T"
        presenters = ["A"]
        date = 2026-10-26T10:00:00+00:00
        url = "https://example.com"
    """
    with pytest.raises(ValueError, match="Duplicated"):
        load_workshops(_write(tmp_path, entry + entry))


def test_dates_without_offset_are_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
        [[workshop]]
        id = "a"
        title = "T"
        presenters = ["A"]
        date = 2026-10-26T10:00:00
        url = "https://example.com"
        """,
    )
    with pytest.raises(ValueError, match="timezone"):
        load_workshops(path)


def test_registrations_roundtrip_through_report_embeds() -> None:
    workshops = load_workshops(REPO_ROOT / "workshops.toml")
    workshop = workshops[0]

    cog = WorkshopsCog.__new__(WorkshopsCog)
    cog.workshops = workshops
    cog.store = RegistrationStore()
    cog.store.registrations[workshop.id] = {str(1000 + i): f"user.{i}_x" for i in range(300)}

    embeds = cog._report_embeds(workshop)  # long list is split over several embeds
    assert len(embeds) > 1

    restored = WorkshopsCog.__new__(WorkshopsCog)
    restored.workshops = workshops
    restored.store = RegistrationStore()
    restored._restore_registrations([SimpleNamespace(embeds=embeds)])
    assert restored.store.registrations == cog.store.registrations


def test_register_and_unregister() -> None:
    store = RegistrationStore()
    user = SimpleNamespace(id=5, name="ana")
    store.set_user_registrations(user, {"a", "b"})
    assert store.registered_ids(5) == {"a", "b"}
    store.set_user_registrations(user, {"b"})
    assert store.registered_ids(5) == {"b"}
    store.set_user_registrations(user, set())
    assert store.registered_ids(5) == set()


def test_export_text() -> None:
    workshops = load_workshops(REPO_ROOT / "workshops.toml")
    first, second = workshops[0], workshops[1]
    cog = WorkshopsCog.__new__(WorkshopsCog)
    cog.workshops = workshops
    cog.store = RegistrationStore()
    cog.store.registrations[first.id] = {"1": "bob", "2": "Ana"}

    assert cog.export_text(first.id) == f"{first.title}\nAna\nbob\n"
    everything = cog.export_text(None)
    assert everything.startswith(f"{first.title}\nAna\nbob\n\n{second.title}\n\n")
    assert cog.export_text("does-not-exist") is None
