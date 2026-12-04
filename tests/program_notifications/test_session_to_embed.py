from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from europython_discord.program_notifications import session_to_embed
from europython_discord.program_notifications.models import Kind, Presenter, Room, Session, Slot
from europython_discord.program_notifications.session_to_embed import (
    _AUTHOR_WIDTH,
    _FIELD_VALUE_EMPTY,
    _SUMMARY_WIDTH,
    _TITLE_WIDTH,
    LevelColors,
)

SESSION_URL = "https://example.com/session"


@pytest.fixture
def session() -> Session:
    """Create a dummy session object."""
    return Session(
        slug="example-session",
        title="Example Session",
        kind=Kind(code="TALK", name="Talk"),
        is_content=True,
        level="BEGINNER",
        duration_minutes=60,
        summary_md="",
        slot=Slot(
            start=datetime.fromisoformat("2026-11-07T08:00:00+00:00"),
            end=datetime.fromisoformat("2026-11-07T09:00:00+00:00"),
            room=Room(name="Main Stream", discord_id="1253767145725235229"),
        ),
        presenters=[
            Presenter(name="Jane Doe", role="Speaker", headshot_url=None),
            Presenter(name="John Doe", role="Speaker", headshot_url=None),
        ],
    )


def _sprint(session: Session, title: str, room: Room) -> Session:
    """Create a sprint in a room of its own, at the time of the given session."""
    slot = session.slot.model_copy(update={"room": room})
    return session.model_copy(update={"title": title, "presenters": [], "slot": slot})


def test_embed_title_short(session: Session) -> None:
    """Test the title of the embed with a short title."""
    session.title = "Short Session Title"
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.title == "Short Session Title"


def test_embed_title_long(session: Session) -> None:
    """Test the title of the embed with a long title."""
    session.title = (
        "This is a long title which exceeds our maximum embed title length, "
        "so we expect it to be shortened by our session-to-embed converter. "
    )
    assert len(session.title) > _TITLE_WIDTH

    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.title == (
        "This is a long title which exceeds our maximum embed title length, "
        "so we expect it to be shortened by our session-to-embed [...]"
    )


def test_embed_title_with_markdown(session: Session) -> None:
    session.title = "A talk about __slots__ and *things*."
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.title == "A talk about \\_\\_slots\\_\\_ and \\*things\\*."


def test_embed_description_lists_sprints(session: Session) -> None:
    """A combined sprint session lists its sprints instead of a summary."""
    django = _sprint(session, "Contribute to *Django*", Room(name="Sprint-Django", discord_id="11"))
    django.presenters = [Presenter(name="Tim", role="Sprint Project Lead")]
    toolkit = _sprint(session, "Organizers Toolkit", Room(name="Sprint-Toolkit"))
    session.summary_md = "Not shown."
    session.sprints = [django, toolkit]

    embed = session_to_embed.create_session_embed(session, None)

    # each sprint links to its own channel, or names its room when that has no channel
    sprint_list = (
        "- **Contribute to \\*Django\\*** with Tim in <#11>\n"
        "- **Organizers Toolkit** in Sprint-Toolkit"
    )
    assert embed.description == sprint_list

    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.description == f"{sprint_list}\n\n[Read more about this session]({SESSION_URL})"


def test_embed_description_short(session: Session) -> None:
    """Test the description (summary) of the embed with a short summary."""
    session.summary_md = "Short summary."
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.description == f"Short summary.\n\n[Read more about this session]({SESSION_URL})"


def test_embed_description_without_url(session: Session) -> None:
    """Test the description (summary) of the embed when there is nowhere to link."""
    session.summary_md = "Short summary."
    embed = session_to_embed.create_session_embed(session, None)
    assert embed.description == "Short summary."


def test_embed_description_long(session: Session) -> None:
    """Test the description (summary) of the embed with a long summary."""
    session.summary_md = (
        "This is a long summary which exceeds our maximum embed description length, "
        "so we expect it to be shortened by our session-to-embed converter. Adding "
        "more text to make sure it exceeds the limit. And even more text. And more. "
    )
    assert len(session.summary_md) > _SUMMARY_WIDTH

    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.description == (
        "This is a long summary which exceeds our maximum embed description length, "
        "so we expect it to be shortened by our session-to-embed converter. Adding "
        "more text to make sure it exceeds the limit. [...]"
        f"\n\n[Read more about this session]({SESSION_URL})"
    )


def test_embed_description_empty(session: Session) -> None:
    """Test the description (summary) of the embed when summary is empty."""
    session.summary_md = ""
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.description is None


def test_embed_description_with_markdown(session: Session) -> None:
    session.summary_md = "A talk about __slots__ and *things*."
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.description == (
        "A talk about \\_\\_slots\\_\\_ and \\*things\\*.\n\n"
        f"[Read more about this session]({SESSION_URL})"
    )


def test_embed_url(session: Session) -> None:
    """Test the URL of the embed."""
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.url == SESSION_URL


def test_embed_url_none(session: Session) -> None:
    """Test the embed has no URL when there is nowhere to link."""
    embed = session_to_embed.create_session_embed(session, None)
    assert embed.url is None


@pytest.mark.parametrize(
    ("level", "expected_color"),
    [
        ("ALL", LevelColors.ALL.value),
        ("BEGINNER", LevelColors.BEGINNER.value),
        ("INTERMEDIATE", LevelColors.INTERMEDIATE.value),
        ("ADVANCED", LevelColors.ADVANCED.value),
    ],
)
def test_embed_color(session: Session, level: str, expected_color: int) -> None:
    """Test the color of the embed based on session level."""
    session.level = level
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.color.value == expected_color


@pytest.mark.parametrize("level", [None, "EXPERT"])
def test_embed_color_unknown_level(session: Session, level: str | None) -> None:
    """Test the embed has no color for a level without one."""
    session.level = level
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.color is None


def test_embed_fields_start_time(session: Session) -> None:
    """Test the 'Start Time' field of the embed."""
    start_time = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=6)))
    session.slot.start = start_time

    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[0].name == "Start Time"
    assert embed.fields[0].value == f"<t:{int(start_time.timestamp())}>"


def test_embed_fields_room(session: Session) -> None:
    """Test the 'Stream' field of the embed links to the room's channel."""
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].name == "Stream"
    assert embed.fields[1].value == "<#1253767145725235229>"


def test_embed_fields_room_id_with_whitespace(session: Session) -> None:
    """Test the 'Stream' field links to a channel whose id has stray whitespace around it."""
    session.slot.room = Room(name="Main Stream", discord_id=" 1253767145725235229\n")
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].value == "<#1253767145725235229>"


def test_embed_fields_room_of_combined_sprints(session: Session) -> None:
    """Test the 'Stream' field links to the room of the sprint slot's own entry."""
    session.sprints = [
        _sprint(session, "Django", Room(name="Sprint-Django", discord_id="11")),
        _sprint(session, "Toolkit", Room(name="Sprint-Toolkit", discord_id="12")),
    ]
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].value == "<#1253767145725235229>"


def test_embed_fields_room_borrowed_from_a_sprint(session: Session) -> None:
    """Test the 'Stream' field does not link all sprints to the channel of one of them."""
    django = _sprint(session, "Django", Room(name="Sprint-Django", discord_id="11"))
    toolkit = _sprint(session, "Toolkit", Room(name="Sprint-Toolkit", discord_id="12"))
    session.slot.room = django.room
    session.sprints = [django, toolkit]
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].name == "Stream"
    assert embed.fields[1].value == "See the list above"
    assert embed.description.startswith("- **Django** in <#11>\n- **Toolkit** in <#12>")


def test_embed_fields_room_borrowed_from_a_sprint_without_channel(session: Session) -> None:
    """Test the list names each sprint's room when the rooms have no channel id."""
    django = _sprint(session, "Django", Room(name="Sprint-Django"))
    toolkit = _sprint(session, "Toolkit", Room(name="Sprint_Toolkit", discord_id=str(2**64)))
    session.slot.room = django.room
    session.sprints = [django, toolkit]
    embed = session_to_embed.create_session_embed(session, None)
    assert embed.fields[1].value == "See the list above"
    assert embed.description == "- **Django** in Sprint-Django\n- **Toolkit** in Sprint\\_Toolkit"


def test_embed_fields_all_rooms_for_sprints_without_rooms(session: Session) -> None:
    """Test the 'Stream' field still says all rooms for sprints that have no room."""
    session.slot.room = None
    session.sprints = [session.model_copy(update={"title": "Django"})]
    embed = session_to_embed.create_session_embed(session, None)
    assert embed.fields[1].value == "All rooms"
    assert embed.description == "- **Django** with Jane Doe, John Doe"


def test_embed_fields_room_largest_id(session: Session) -> None:
    """Test the 'Stream' field links to a channel with the largest id Discord can give."""
    session.slot.room = Room(name="Main Stream", discord_id=str(2**64 - 1))
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].value == f"<#{2**64 - 1}>"


def test_embed_fields_room_name_escaped(session: Session) -> None:
    """Test the 'Stream' field keeps the markdown characters of a room's name."""
    session.slot.room = Room(name="Track_A_Main")
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].value == "Track\\_A\\_Main"


@pytest.mark.parametrize("discord_id", [None, "", "main-stream", "-5", "0", str(2**64)])
def test_embed_fields_room_without_channel(session: Session, discord_id: str | None) -> None:
    """Test the 'Stream' field of the embed names a room that has no usable channel id."""
    session.slot.room = Room(name="Main Stream", discord_id=discord_id)
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].name == "Stream"
    assert embed.fields[1].value == "Main Stream"


def test_embed_fields_room_all_rooms(session: Session) -> None:
    """Test the 'Stream' field of the embed for a session in all rooms."""
    session.slot.room = None
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[1].name == "Stream"
    assert embed.fields[1].value == "All rooms"


def test_embed_fields_type(session: Session) -> None:
    """Test the 'Type' field of the embed."""
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[2].name == "Type"
    assert embed.fields[2].value == "Talk"


def test_embed_fields_duration(session: Session) -> None:
    """Test the 'Duration' field of the embed."""
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[3].name == "Duration"
    assert embed.fields[3].value == "60 minutes"


def test_embed_fields_duration_from_slot(session: Session) -> None:
    """Test the 'Duration' field comes from the slot when the session has none."""
    session.duration_minutes = None
    session.slot.end = session.slot.start + timedelta(minutes=45)
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[3].value == "45 minutes"


@pytest.mark.parametrize("youtube_url", [None, "", " "])
def test_embed_fields_no_livestream(session: Session, youtube_url: str | None) -> None:
    """Test the embed has no 'Livestream' field for a session without a YouTube link."""
    session.youtube_url = youtube_url
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert [field.name for field in embed.fields] == [
        "Start Time",
        "Stream",
        "Type",
        "Duration",
        "Level",
    ]


def test_embed_fields_livestream_url(session: Session) -> None:
    """Test the 'Livestream' field of the embed, which comes last."""
    session.youtube_url = " https://livestream.url\n"
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert len(embed.fields) == 6
    assert embed.fields[5].name == "Livestream"
    assert embed.fields[5].value == "[YouTube](https://livestream.url)"


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("ALL", "All levels"),
        ("BEGINNER", "Beginner"),
        ("INTERMEDIATE", "Intermediate"),
        ("ADVANCED", "Advanced"),
        (None, _FIELD_VALUE_EMPTY),
    ],
)
def test_embed_fields_level(session: Session, level: str | None, expected: str) -> None:
    """Test the 'Level' field of the embed."""
    session.level = level
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.fields[4].name == "Level"
    assert embed.fields[4].value == expected


def test_create_author_from_presenters(session: Session) -> None:
    """Test the author creation."""
    session.presenters[1].headshot_url = "https://example.com/headshot2.jpg"
    author = session_to_embed._create_author_from_presenters(session.presenters)

    # Should combine the names of all presenters
    assert author["name"] == "Jane Doe, John Doe"

    # Should use the headshot of the first presenter with one
    assert author["icon_url"] == "https://example.com/headshot2.jpg"


def test_create_author_from_presenters_with_no_headshot(session: Session) -> None:
    """Test the author creation with no headshot."""
    author = session_to_embed._create_author_from_presenters(session.presenters)
    assert author["icon_url"] is None


def test_create_author_with_long_name(session: Session) -> None:
    """Test the author creation when the presenter has a long name."""
    session.presenters[0].name = (
        "This is a very long speaker name which exceeds our maximum author name length, "
        "so we expect it to be shortened by our session-to-embed converter. "
    )
    assert len(session.presenters[0].name) > _AUTHOR_WIDTH

    author = session_to_embed._create_author_from_presenters(session.presenters)
    assert author["name"] == (
        "This is a very long speaker name which exceeds our maximum author name length, "
        "so we expect it to be shortened by our [...]"
    )


def test_create_author_without_presenters(session: Session) -> None:
    """Test the author creation when session has no presenters."""
    session.presenters = []
    author = session_to_embed._create_author_from_presenters(session.presenters)
    assert author is None

    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.author.name is None


def test_embed_footer(session: Session) -> None:
    """Test the footer of the embed."""
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.footer.text == "This session starts at 08:00 UTC"


def test_embed_footer_converts_to_utc(session: Session) -> None:
    """Test the footer shows UTC whatever the timezone of the start time."""
    session.slot.start = datetime(2026, 11, 7, 10, 0, tzinfo=timezone(timedelta(hours=2)))
    embed = session_to_embed.create_session_embed(session, SESSION_URL)
    assert embed.footer.text == "This session starts at 08:00 UTC"


def test_format_duration(session: Session) -> None:
    """Test the _format_duration function."""
    formatted_duration = session_to_embed._format_duration(session.duration)
    assert formatted_duration == "60 minutes"
