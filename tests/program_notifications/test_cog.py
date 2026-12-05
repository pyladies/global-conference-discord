from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from discord import ClientException, Forbidden, Thread, VoiceChannel

from europython_discord.program_notifications import cog as cog_module
from europython_discord.program_notifications.cog import ProgramNotificationsCog, _is_text_channel
from europython_discord.program_notifications.config import ProgramNotificationsConfig
from europython_discord.program_notifications.models import Room

mock_schedule_file = Path(__file__).parent / "mock_schedule.json"

MAIN_ID = 1253767145725235229
ACTIVITIES_ID = 1253767145725235230


class FakePermissions:
    def __init__(self, *missing: str) -> None:
        for name in ("view_channel", "send_messages", "send_messages_in_threads", "embed_links"):
            setattr(self, name, name not in missing)


class FakeGuild:
    me = object()


GUILD = FakeGuild()


class FakeChannel:
    def __init__(self, name: str, *missing_permissions: str) -> None:
        self.name = name
        self.sent = []
        self.purged = False
        self.guild = GUILD
        self.permissions = FakePermissions(*missing_permissions)

    def permissions_for(self, member) -> FakePermissions:
        assert member is self.guild.me
        return self.permissions

    async def send(self, content=None, embed=None) -> None:
        self.sent.append((content, embed))

    async def purge(self) -> None:
        self.purged = True


class FakeBot:
    def __init__(self, channels: dict[int, FakeChannel], *, ready: bool = True) -> None:
        self.channels = channels
        self.ready = ready
        self.guilds = [GUILD]

    def is_ready(self) -> bool:
        return self.ready

    def get_channel(self, channel_id: int) -> FakeChannel | None:
        return self.channels.get(channel_id)

    def get_all_channels(self) -> list[FakeChannel]:
        return list(self.channels.values())


@pytest.fixture
def channels():
    return {
        1: FakeChannel("session-notifications"),
        MAIN_ID: FakeChannel("main-stream"),
        ACTIVITIES_ID: FakeChannel("activities-open-spaces"),
    }


@pytest.fixture
def config(tmp_path):
    return ProgramNotificationsConfig(
        api_base_url="https://portal.example/api/v1/",
        schedule_cache_file=tmp_path / "cache.json",
        livestream_url_file=tmp_path / "livestreams.toml",
        main_notification_channel_name="session-notifications",
        session_url="https://example.com/schedule/#{slug}",
    )


@pytest.fixture
async def cog(channels, config):
    cog = ProgramNotificationsCog(FakeBot(channels), config, "pyladiescon-2026")
    with mock_schedule_file.open() as f:
        schedule = json.load(f)
    connector = cog.program_connector
    connector.sessions_by_day = await connector.parse_schedule(schedule)
    return cog


def upcoming(cog, monkeypatch, *slugs):
    sessions = [
        session
        for sessions in cog.program_connector.sessions_by_day.values()
        for session in sessions
        if session.slug in slugs
    ]

    async def get_upcoming_sessions():
        return sessions

    monkeypatch.setattr(cog.program_connector, "get_upcoming_sessions", get_upcoming_sessions)
    return sessions


def test_api_url_from_conference(cog):
    assert (
        cog.program_connector._api_url == "https://portal.example/api/v1/pyladiescon-2026/sessions/"
    )


async def test_session_in_a_room(cog, channels, monkeypatch):
    upcoming(cog, monkeypatch, "testing-in-python")

    await cog.notify_sessions.coro(cog)

    main = channels[1].sent
    assert main[0] == ("# Sessions starting in 5 minutes:", None)
    assert main[1][1].title == "Testing in Python"
    assert main[1][1].url == "https://example.com/schedule/#testing-in-python"
    assert [content for content, _ in channels[MAIN_ID].sent] == [
        "# Starting in 5 minutes @ Main Stream"
    ]
    assert channels[ACTIVITIES_ID].sent == []


@pytest.mark.parametrize(("minutes", "wording"), [(10, "in 10 minutes"), (1, "in 1 minute")])
def test_wording_follows_the_length_of_the_notice(cog, monkeypatch, minutes, wording):
    [talk] = upcoming(cog, monkeypatch, "testing-in-python")
    monkeypatch.setattr(cog_module, "NOTICE", timedelta(minutes=minutes))

    assert cog_module._when(talk) == wording


async def test_session_in_all_rooms(cog, channels, monkeypatch):
    upcoming(cog, monkeypatch, "opening-keynote")

    await cog.notify_sessions.coro(cog)

    # the keynote has a YouTube stream, so it is announced when it starts
    assert len(channels[1].sent) == 2
    assert channels[1].sent[0] == ("# Sessions starting now:", None)
    for channel_id in (MAIN_ID, ACTIVITIES_ID):
        assert [content for content, _ in channels[channel_id].sent] == [
            "# Starting now @ all rooms"
        ]


async def test_sessions_with_and_without_a_stream_have_their_own_headings(
    cog, channels, monkeypatch
):
    upcoming(cog, monkeypatch, "opening-keynote", "testing-in-python")

    await cog.notify_sessions.coro(cog)

    assert [content or embed.title for content, embed in channels[1].sent] == [
        "# Sessions starting now:",
        "Opening Keynote",
        "# Sessions starting in 5 minutes:",
        "Testing in Python",
    ]
    assert [content for content, _ in channels[MAIN_ID].sent] == [
        "# Starting now @ all rooms",
        "# Starting in 5 minutes @ Main Stream",
    ]


async def test_sprints_with_a_stream_are_announced_as_starting_now(cog, channels, monkeypatch):
    await load_sprints(cog, channels)
    [session] = upcoming(cog, monkeypatch, "sprint-sessions")
    session.youtube_url = "https://www.youtube.com/watch?v=sprints"

    await cog.notify_sessions.coro(cog)

    assert channels[1].sent[0] == ("# Sessions starting now:", None)
    assert channels[SPRINT_1_ID].sent[0][0] == "# Starting now @ Sprints 1"
    assert channels[SPRINT_2_ID].sent[0][0] == "# Starting now @ Sprints 2"


SPRINT_1_ID = 11
SPRINT_2_ID = 12


def _sprint(slug, kind_code, room, discord_id, *, is_content=True):
    return {
        "slug": slug,
        "title": slug.replace("-", " ").title(),
        "kind": {"code": kind_code, "name": kind_code.title()},
        "is_content": is_content,
        "level": "ALL" if is_content else None,
        "duration_minutes": 30,
        "slot": {
            "start": "2026-11-09T15:00:00Z",
            "end": "2026-11-09T23:00:00Z",
            "room": {"name": room, "url": None, "discord_id": discord_id},
        },
        "presenters": [],
    }


async def load_sprints(cog, channels, *, with_slot_entry=True, slot_entry_id=None):
    channels.setdefault(SPRINT_1_ID, FakeChannel("sprint-django"))
    channels.setdefault(SPRINT_2_ID, FakeChannel("sprint-toolkit"))
    sessions = [
        _sprint("django-sprint", "SPRINT", "Sprints 1", str(SPRINT_1_ID)),
        _sprint("toolkit-sprint", "SPRINT", "Sprints 2", str(SPRINT_2_ID)),
    ]
    if with_slot_entry:
        sessions.append(
            _sprint("sprint-sessions", "OTHER", "Sprint", slot_entry_id, is_content=False)
        )
    connector = cog.program_connector
    connector.sessions_by_day = await connector.parse_schedule({"sessions": sessions})


async def test_sprints_post_once_in_main_and_each_in_its_own_channel(cog, channels, monkeypatch):
    await load_sprints(cog, channels)
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)

    # one post in the main channel for both sprints
    main = channels[1].sent
    assert len(main) == 2
    assert main[1][1].title == "Sprint Sessions"
    assert main[1][1].url == "https://example.com/schedule/#sprint-sessions"
    assert "Django Sprint" in main[1][1].description
    assert "Toolkit Sprint" in main[1][1].description

    # and each sprint on its own in its project channel
    [(content, embed)] = channels[SPRINT_1_ID].sent
    assert content == "# Starting in 5 minutes @ Sprints 1"
    assert embed.title == "Django Sprint"
    assert embed.url == "https://example.com/schedule/#django-sprint"
    assert embed.fields[3].value == "480 minutes"
    [(content, embed)] = channels[SPRINT_2_ID].sent
    assert content == "# Starting in 5 minutes @ Sprints 2"
    assert embed.title == "Toolkit Sprint"
    assert channels[MAIN_ID].sent == []


async def test_sprints_are_not_posted_again_when_the_slot_entry_changes(cog, channels, monkeypatch):
    await load_sprints(cog, channels)
    upcoming(cog, monkeypatch, "sprint-sessions")
    await cog.notify_sessions.coro(cog)

    # the "Sprint Sessions" entry goes away: the combined session has another slug now
    await load_sprints(cog, channels, with_slot_entry=False)
    upcoming(cog, monkeypatch, "django-sprint")
    await cog.notify_sessions.coro(cog)

    assert len(channels[1].sent) == 2
    assert len(channels[SPRINT_1_ID].sent) == 1


async def test_sprints_without_slot_entry_each_post_in_their_own_channel(
    cog, channels, monkeypatch
):
    await load_sprints(cog, channels, with_slot_entry=False)
    upcoming(cog, monkeypatch, "django-sprint")

    await cog.notify_sessions.coro(cog)

    assert channels[1].sent[1][1].title == "Sprint Sessions"
    # the combined post takes the first sprint's room, whose channel gets the sprint itself
    assert [embed.title for _, embed in channels[SPRINT_1_ID].sent] == ["Django Sprint"]
    assert [embed.title for _, embed in channels[SPRINT_2_ID].sent] == ["Toolkit Sprint"]


async def test_sprint_sessions_entry_added_after_a_sprint_was_posted(cog, channels, monkeypatch):
    channels[SPRINT_1_ID] = FakeChannel("sprint-django")
    connector = cog.program_connector
    lone = _sprint("django-sprint", "SPRINT", "Sprints 1", str(SPRINT_1_ID))
    connector.sessions_by_day = await connector.parse_schedule({"sessions": [lone]})
    upcoming(cog, monkeypatch, "django-sprint")
    await cog.notify_sessions.coro(cog)
    assert len(channels[1].sent) == 2

    # the entry and a second sprint appear: only the new sprint is posted, in its channel
    await load_sprints(cog, channels)
    upcoming(cog, monkeypatch, "sprint-sessions")
    await cog.notify_sessions.coro(cog)
    await cog.notify_sessions.coro(cog)

    assert len(channels[1].sent) == 2
    assert len(channels[SPRINT_1_ID].sent) == 1
    assert [embed.title for _, embed in channels[SPRINT_2_ID].sent] == ["Toolkit Sprint"]


async def test_sprint_added_after_a_slot_with_a_stream_was_posted_starts_now(
    cog, channels, monkeypatch
):
    channels[SPRINT_1_ID] = FakeChannel("sprint-django")
    connector = cog.program_connector
    lone = _sprint("django-sprint", "SPRINT", "Sprints 1", str(SPRINT_1_ID))
    connector.sessions_by_day = await connector.parse_schedule({"sessions": [lone]})
    upcoming(cog, monkeypatch, "django-sprint")
    await cog.notify_sessions.coro(cog)

    # a second sprint appears in the slot, which has a stream by now
    await load_sprints(cog, channels)
    [session] = upcoming(cog, monkeypatch, "sprint-sessions")
    session.youtube_url = "https://www.youtube.com/watch?v=sprints"
    await cog.notify_sessions.coro(cog)

    assert [content for content, _ in channels[SPRINT_2_ID].sent] == ["# Starting now @ Sprints 2"]


async def test_sprint_sessions_room_with_a_sprints_channel_posts_there_once(
    cog, channels, monkeypatch
):
    await load_sprints(cog, channels, slot_entry_id=str(SPRINT_1_ID))
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)

    assert [embed.title for _, embed in channels[SPRINT_1_ID].sent] == ["Django Sprint"]


async def test_sprint_sessions_room_with_its_own_channel_gets_the_combined_post(
    cog, channels, monkeypatch
):
    channels[13] = FakeChannel("sprints")
    await load_sprints(cog, channels, slot_entry_id="13")
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)

    assert channels[13].sent[0][0] == "# Starting in 5 minutes @ Sprint"
    assert [embed.title for _, embed in channels[13].sent] == ["Sprint Sessions"]
    assert len(channels[SPRINT_1_ID].sent) == 1


async def test_sprint_without_a_channel_does_not_stop_the_others(cog, channels, monkeypatch):
    await load_sprints(cog, channels)
    del channels[SPRINT_1_ID]
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)

    assert len(channels[SPRINT_2_ID].sent) == 1


async def test_sprint_without_a_room_does_not_stop_the_others(cog, channels, monkeypatch):
    await load_sprints(cog, channels)
    sprint_sessions = upcoming(cog, monkeypatch, "sprint-sessions")[0]
    sprint_sessions.sprints[0].slot.room = None

    await cog.notify_sessions.coro(cog)

    assert channels[SPRINT_1_ID].sent == []
    assert len(channels[SPRINT_2_ID].sent) == 1


class NoPermissionChannel(FakeChannel):
    async def send(self, content=None, embed=None) -> None:  # noqa: ARG002 (unused argument)
        response = type("Response", (), {"status": 403, "reason": "Forbidden"})()
        raise Forbidden(response, "Missing Permissions")


async def test_channel_the_bot_cannot_post_in_does_not_stop_the_others(
    cog, channels, monkeypatch, caplog
):
    await load_sprints(cog, channels)
    channels[SPRINT_1_ID] = NoPermissionChannel("sprint-django")
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)
    await cog.notify_sessions.coro(cog)

    assert "Could not post in Discord channel 11 for room 'Sprints 1'" in caplog.text
    assert len(channels[SPRINT_2_ID].sent) == 1
    assert len(channels[1].sent) == 2


async def test_channel_that_takes_no_messages_is_skipped(cog, channels, monkeypatch, caplog):
    await load_sprints(cog, channels)
    channels[SPRINT_1_ID] = object()  # a category has no send()
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)

    assert "Discord channel 11 for room 'Sprints 1' takes no messages" in caplog.text
    assert len(channels[SPRINT_2_ID].sent) == 1


async def test_session_in_all_rooms_is_not_posted_in_sprint_channels(cog, channels, monkeypatch):
    await load_sprints(cog, channels)
    connector = cog.program_connector
    with mock_schedule_file.open() as f:
        keynote_day = await connector.parse_schedule(json.load(f))
    connector.sessions_by_day.update(keynote_day)
    upcoming(cog, monkeypatch, "opening-keynote")

    await cog.notify_sessions.coro(cog)
    await cog.purge_all_room_channels()

    assert len(channels[MAIN_ID].sent) == 1
    assert channels[SPRINT_1_ID].sent == []
    assert not channels[SPRINT_1_ID].purged
    assert channels[MAIN_ID].purged


async def test_nothing_upcoming(cog, channels, monkeypatch):
    upcoming(cog, monkeypatch)

    await cog.notify_sessions.coro(cog)

    assert channels[1].sent == []


async def test_edited_session_is_not_posted_again(cog, channels, monkeypatch):
    sessions = upcoming(cog, monkeypatch, "testing-in-python")
    await cog.notify_sessions.coro(cog)

    edited = sessions[0].model_copy(update={"youtube_url": "https://youtube.com/watch?v=x"})

    async def get_upcoming_sessions():
        return [edited]

    monkeypatch.setattr(cog.program_connector, "get_upcoming_sessions", get_upcoming_sessions)
    await cog.notify_sessions.coro(cog)

    assert len(channels[MAIN_ID].sent) == 1


async def test_room_with_a_bad_id_is_skipped(cog, channels, monkeypatch):
    sessions = upcoming(cog, monkeypatch, "testing-in-python", "intro-to-pandas")
    sessions[0].slot.room.discord_id = "main-stream"

    await cog.notify_sessions.coro(cog)

    assert channels[MAIN_ID].sent == []
    assert len(channels[ACTIVITIES_ID].sent) == 1
    assert len(channels[1].sent) == 3


@pytest.mark.parametrize(
    ("discord_id", "reason"),
    [
        (None, "No Discord channel id"),
        ("42", "not found"),
        ("main-stream", "not a channel id"),
        ("0", "not a channel id"),
        ("-5", "not a channel id"),
        (str(2**64), "not a channel id"),
    ],
)
def test_get_room_channel_missing(cog, caplog, discord_id, reason):
    assert cog._get_room_channel(Room(name="Main Stream", discord_id=discord_id)) is None
    assert reason in caplog.text


def test_get_room_channel(cog, channels):
    room = Room(name="Main Stream", discord_id=str(MAIN_ID))
    assert cog._get_room_channel(room) is channels[MAIN_ID]


async def test_purge_all_room_channels(cog, channels):
    await cog.purge_all_room_channels()

    assert channels[MAIN_ID].purged
    assert channels[ACTIVITIES_ID].purged
    assert not channels[1].purged


async def test_purge_fetches_the_schedule_first(cog, channels, monkeypatch):
    loaded = cog.program_connector.sessions_by_day
    cog.program_connector.sessions_by_day = None

    async def fetch_schedule():
        cog.program_connector.sessions_by_day = loaded

    monkeypatch.setattr(cog.program_connector, "fetch_schedule", fetch_schedule)
    await cog.purge_all_room_channels()

    assert channels[MAIN_ID].purged


def test_session_url_without_config(cog):
    cog.config.session_url = None
    session = next(iter(cog.program_connector.sessions_by_day.values()))[0]
    assert cog._session_url(session) is None


async def test_refresh_interval(channels, config, monkeypatch):
    cog = ProgramNotificationsCog(
        FakeBot(channels), config, "pyladiescon-2026", refresh_minutes=2.5
    )

    async def fetch_schedule():
        pass

    monkeypatch.setattr(cog.program_connector, "fetch_schedule", fetch_schedule)
    await cog.cog_load()
    try:
        assert cog.fetch_schedule.minutes == 2.5
    finally:
        cog.fetch_schedule.cancel()


def _log_lines(caplog):
    return [record.getMessage() for record in caplog.records]


async def test_log_channels_names_each_rooms_channel(cog, caplog):
    caplog.set_level("INFO")
    cog.log_channels()

    lines = _log_lines(caplog)
    assert "Main notifications post in #session-notifications" in lines
    assert "Room 'Main Stream' posts in #main-stream" in lines
    assert "Room 'Activities & Open Spaces' posts in #activities-open-spaces" in lines


async def test_log_channels_includes_sprint_rooms(cog, channels, caplog):
    await load_sprints(cog, channels, slot_entry_id=None)
    caplog.set_level("INFO")
    cog.log_channels()

    lines = _log_lines(caplog)
    assert "Room 'Sprints 1' posts in #sprint-django" in lines
    assert "Room 'Sprints 2' posts in #sprint-toolkit" in lines
    assert "No Discord channel id set for room 'Sprint'" in lines


async def test_log_channels_warns_about_missing_permissions(cog, channels, caplog):
    channels[MAIN_ID] = FakeChannel("main-stream", "send_messages", "embed_links")
    caplog.set_level("INFO")
    cog.log_channels()

    lines = _log_lines(caplog)
    assert (
        "Room 'Main Stream' posts in #main-stream, "
        "but the bot lacks send_messages, embed_links there"
    ) in lines
    assert "Room 'Activities & Open Spaces' posts in #activities-open-spaces" in lines


async def test_log_channels_warns_about_channels_not_found(cog, channels, caplog):
    del channels[1]
    del channels[ACTIVITIES_ID]
    cog.log_channels()

    lines = _log_lines(caplog)
    assert "Main notification channel #session-notifications not found" in lines
    assert f"Discord channel {ACTIVITIES_ID} for room 'Activities & Open Spaces' not found" in lines


async def test_log_channels_again_only_when_an_id_changes(cog, channels, caplog):
    caplog.set_level("INFO")
    cog.log_channels()
    caplog.clear()

    cog.log_channels()
    assert caplog.records == []

    channels[99] = FakeChannel("new-main-stage")
    for sessions in cog.program_connector.sessions_by_day.values():
        for session in sessions:
            if session.room is not None and session.room.name == "Main Stream":
                session.room.discord_id = "99"
    cog.log_channels()

    lines = _log_lines(caplog)
    assert "Room 'Main Stream' posts in #new-main-stage" in lines
    assert not any("Main notifications" in line for line in lines)


@pytest.mark.parametrize("ready", [True, False])
async def test_fetch_schedule_logs_channels_once_ready(cog, monkeypatch, caplog, ready):
    async def fetch_schedule():
        pass

    monkeypatch.setattr(cog.program_connector, "fetch_schedule", fetch_schedule)
    cog.bot.ready = ready
    caplog.set_level("INFO")
    await cog.fetch_schedule.coro(cog)

    assert ("Room 'Main Stream' posts in #main-stream" in _log_lines(caplog)) is ready


async def test_on_ready_logs_channels(cog, monkeypatch, caplog):
    monkeypatch.setattr(cog.notify_sessions, "start", lambda: None)
    caplog.set_level("INFO")
    await cog.on_ready()

    assert "Room 'Main Stream' posts in #main-stream" in _log_lines(caplog)


class FakeForum:
    """A forum or category channel: the bot can see it, but not post in it."""

    def __init__(self, name: str) -> None:
        self.name = name


class FakeThread(Thread):
    def __init__(self, name: str, *missing_permissions: str) -> None:
        self._name = name
        self.permissions = FakePermissions(*missing_permissions)

    @property
    def name(self) -> str:
        return self._name

    @property
    def guild(self) -> FakeGuild:
        return FakeGuild()

    def permissions_for(self, member) -> FakePermissions:
        assert member is FakeGuild.me
        return self.permissions


async def test_log_channels_warns_about_a_channel_that_takes_no_messages(cog, channels, caplog):
    channels[MAIN_ID] = FakeForum("main-forum")
    cog.log_channels()

    assert "Room 'Main Stream' posts in #main-forum, but it takes no messages" in _log_lines(caplog)


async def test_log_channels_checks_sending_in_threads_for_a_thread(cog, channels, caplog):
    # a thread can allow send_messages and still not let the bot post
    channels[MAIN_ID] = FakeThread("main-thread", "send_messages_in_threads")
    cog.log_channels()

    assert (
        "Room 'Main Stream' posts in #main-thread, but the bot lacks send_messages_in_threads there"
    ) in _log_lines(caplog)


async def test_log_channels_failure_does_not_stop_the_bot(cog, monkeypatch, caplog):
    def get_all_rooms():
        raise ClientException("Parent channel not found")

    monkeypatch.setattr(cog.program_connector, "get_all_rooms", get_all_rooms)
    cog.log_channels()

    assert "Could not check the rooms' Discord channels" in _log_lines(caplog)


async def test_on_ready_fetches_the_schedule_before_logging(cog, monkeypatch, caplog):
    loaded = cog.program_connector.sessions_by_day
    cog.program_connector.sessions_by_day = None

    async def fetch_schedule():
        cog.program_connector.sessions_by_day = loaded

    monkeypatch.setattr(cog.program_connector, "fetch_schedule", fetch_schedule)
    monkeypatch.setattr(cog.notify_sessions, "start", lambda: None)
    caplog.set_level("INFO")
    await cog.on_ready()

    assert "Room 'Main Stream' posts in #main-stream" in _log_lines(caplog)


def test_get_all_rooms_keeps_rooms_that_share_a_name(cog):
    sessions = next(iter(cog.program_connector.sessions_by_day.values()))
    first = next(s for s in sessions if s.room is not None)
    twin = first.model_copy(deep=True)
    twin.slot.room.discord_id = "42"
    sessions.append(twin)

    ids = [room.discord_id for room in cog.program_connector.get_all_rooms()]
    assert "42" in ids
    assert first.room.discord_id in ids


WORKSHOPS_ID = 7


@pytest.fixture
def workshops_cog(cog, channels):
    """Return the cog with a channel of their own for workshops."""
    cog.config.kind_channel_names = {"WORKSHOP": "workshops"}
    channels[WORKSHOPS_ID] = FakeChannel("workshops")
    return cog


async def test_session_of_a_kind_with_its_own_channel(workshops_cog, channels, monkeypatch):
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas", "testing-in-python")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    # both are in the main channel, and the workshop is in #workshops, not in its room's
    assert [embed.title for _, embed in channels[1].sent[1:]] == [
        "Testing in Python",
        "Intro to pandas",
    ]
    assert [(content, embed.title) for content, embed in channels[WORKSHOPS_ID].sent] == [
        ("# Workshop starting in 5 minutes:", "Intro to pandas")
    ]
    assert channels[ACTIVITIES_ID].sent == []
    assert len(channels[MAIN_ID].sent) == 1
    # the post still links to the workshop's own room
    stream = channels[WORKSHOPS_ID].sent[0][1].fields[1]
    assert (stream.name, stream.value) == ("Stream", f"<#{ACTIVITIES_ID}>")


async def test_session_of_a_kind_with_a_stream_is_announced_as_starting_now(
    workshops_cog, channels, monkeypatch
):
    [workshop] = upcoming(workshops_cog, monkeypatch, "intro-to-pandas")
    workshop.youtube_url = "https://www.youtube.com/watch?v=pandas"

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert [(content, embed.title) for content, embed in channels[WORKSHOPS_ID].sent] == [
        ("# Workshop starting now:", "Intro to pandas")
    ]


async def test_kind_channel_not_found_posts_in_the_room(
    workshops_cog, channels, monkeypatch, caplog
):
    del channels[WORKSHOPS_ID]
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert len(channels[ACTIVITIES_ID].sent) == 1
    assert "Channel #workshops for WORKSHOP sessions not found" in caplog.text


@pytest.mark.parametrize(
    "failing",
    [
        (NoPermissionChannel("workshops"), "Could not post in #workshops for WORKSHOP sessions"),
        (
            FakeForum("workshops"),
            "Channel #workshops for WORKSHOP sessions: it is not a text channel",
        ),
    ],
)
async def test_kind_channel_failing_posts_in_the_room(
    workshops_cog, channels, monkeypatch, caplog, failing
):
    channel, warning = failing
    channels[WORKSHOPS_ID] = channel
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas", "testing-in-python")

    await workshops_cog.notify_sessions.coro(workshops_cog)
    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert warning in caplog.text
    # announced once, in its room's channel, and the later session is not held up
    assert len(channels[ACTIVITIES_ID].sent) == 1
    assert len(channels[MAIN_ID].sent) == 1


async def test_log_channels_names_the_channel_of_a_kind(workshops_cog, caplog):
    caplog.set_level("INFO")
    workshops_cog.log_channels()

    assert "WORKSHOP sessions post in #workshops, not in their rooms' channels" in _log_lines(
        caplog
    )


async def test_log_channels_warns_about_a_missing_channel_of_a_kind(
    workshops_cog, channels, caplog
):
    del channels[WORKSHOPS_ID]
    workshops_cog.log_channels()

    assert (
        "Channel #workshops for WORKSHOP sessions not found, they post in their rooms' channels"
        in _log_lines(caplog)
    )


async def test_log_channels_warns_about_missing_permissions_of_a_kind(
    workshops_cog, channels, caplog
):
    channels[WORKSHOPS_ID] = FakeChannel("workshops", "embed_links")
    workshops_cog.log_channels()

    assert (
        "WORKSHOP sessions post in #workshops, but the bot lacks embed_links there"
        in _log_lines(caplog)
    )


async def test_kind_channel_is_the_text_channel_of_that_name(workshops_cog, channels, monkeypatch):
    # a category of the same name, listed first, does not take the post
    text_channel = channels.pop(WORKSHOPS_ID)
    channels[WORKSHOPS_ID - 1] = FakeForum("workshops")
    channels[WORKSHOPS_ID] = text_channel
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert len(text_channel.sent) == 1
    assert channels[ACTIVITIES_ID].sent == []


def test_voice_channel_is_not_a_text_channel():
    voice = VoiceChannel.__new__(VoiceChannel)
    assert hasattr(voice, "send")
    assert not _is_text_channel(voice)
    assert not _is_text_channel(FakeForum("workshops"))
    assert _is_text_channel(FakeChannel("workshops"))


async def test_log_channels_warns_about_a_kind_channel_that_is_no_text_channel(
    workshops_cog, channels, caplog
):
    channels[WORKSHOPS_ID] = FakeForum("workshops")
    workshops_cog.log_channels()

    assert "WORKSHOP sessions post in #workshops, but it is not a text channel" in _log_lines(
        caplog
    )


class LostConnectionChannel(FakeChannel):
    async def send(self, content=None, embed=None) -> None:  # noqa: ARG002 (unused argument)
        raise ConnectionError("Connection lost")


@pytest.mark.parametrize(
    "failing",
    [
        (LostConnectionChannel("workshops"), "Could not post in #workshops for WORKSHOP sessions"),
        (FakeChannel("workshops", "embed_links"), "the bot lacks embed_links there"),
    ],
)
async def test_kind_channel_that_would_lose_the_post_posts_in_the_room(
    workshops_cog, channels, monkeypatch, caplog, failing
):
    channels[WORKSHOPS_ID], warning = failing
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas", "testing-in-python")

    await workshops_cog.notify_sessions.coro(workshops_cog)
    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert warning in caplog.text
    assert channels[WORKSHOPS_ID].sent == []
    # announced once, in its room's channel, and the later session is not held up
    assert len(channels[ACTIVITIES_ID].sent) == 1
    assert len(channels[MAIN_ID].sent) == 1


@pytest.mark.parametrize("configured", ["#workshops", "Workshops", " #WORKSHOPS "])
async def test_kind_channel_name_with_hash_or_capitals(
    workshops_cog, channels, monkeypatch, configured
):
    workshops_cog.config.kind_channel_names = {"WORKSHOP": configured}
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert len(channels[WORKSHOPS_ID].sent) == 1


async def test_log_channels_warns_about_a_type_no_session_has(workshops_cog, caplog):
    workshops_cog.config.kind_channel_names = {"WORKSHOPS": "workshops"}
    workshops_cog.log_channels()

    assert "No session in the program has the type WORKSHOPS" in _log_lines(caplog)


async def test_sprint_is_not_posted_twice_in_a_channel_of_its_type(cog, channels, monkeypatch):
    await load_sprints(cog, channels, slot_entry_id="13")
    channels[13] = FakeChannel("sprints-general")
    # the channel for all sprints is also the channel of one sprint
    cog.config.kind_channel_names = {"SPRINT": "sprint-django"}
    upcoming(cog, monkeypatch, "sprint-sessions")

    await cog.notify_sessions.coro(cog)

    assert [embed.title for _, embed in channels[SPRINT_1_ID].sent] == ["Django Sprint"]
    # and the combined post is still in the channel of its own room
    assert [embed.title for _, embed in channels[13].sent] == ["Sprint Sessions"]


async def test_sprint_alone_in_its_slot_posts_in_its_own_room(cog, channels, monkeypatch):
    channels[SPRINT_1_ID] = FakeChannel("sprint-django")
    channels[13] = FakeChannel("sprints-general")
    cog.config.kind_channel_names = {"SPRINT": "sprints-general"}
    connector = cog.program_connector
    lone = _sprint("django-sprint", "SPRINT", "Sprints 1", str(SPRINT_1_ID))
    connector.sessions_by_day = await connector.parse_schedule({"sessions": [lone]})
    upcoming(cog, monkeypatch, "django-sprint")

    await cog.notify_sessions.coro(cog)

    # it is not combined with others, so the room's post is the only one it has
    assert [embed.title for _, embed in channels[SPRINT_1_ID].sent] == ["Django Sprint"]
    assert channels[13].sent == []


async def test_missing_main_channel_does_not_stop_the_room_channels(
    cog, channels, monkeypatch, caplog
):
    del channels[1]
    upcoming(cog, monkeypatch, "testing-in-python", "intro-to-pandas")

    await cog.notify_sessions.coro(cog)
    await cog.notify_sessions.coro(cog)

    assert "Main notification channel #session-notifications not found" in caplog.text
    assert len(channels[MAIN_ID].sent) == 1
    assert len(channels[ACTIVITIES_ID].sent) == 1


@pytest.mark.parametrize("channel", [NoPermissionChannel("x"), FakeForum("x")])
async def test_failing_main_channel_does_not_stop_the_room_channels(
    cog, channels, monkeypatch, caplog, channel
):
    channel.name = "session-notifications"
    channels[1] = channel
    upcoming(cog, monkeypatch, "testing-in-python", "intro-to-pandas")

    await cog.notify_sessions.coro(cog)
    await cog.notify_sessions.coro(cog)

    assert "ain notification channel #session-notifications" in caplog.text
    assert len(channels[MAIN_ID].sent) == 1
    assert len(channels[ACTIVITIES_ID].sent) == 1


async def test_lost_connection_is_announced_when_it_is_back(cog, channels, monkeypatch):
    working = dict(channels)
    for channel_id, channel in working.items():
        channels[channel_id] = LostConnectionChannel(channel.name)
    upcoming(cog, monkeypatch, "testing-in-python")

    # the task loop runs the notifier again after an error like this one
    with pytest.raises(ConnectionError):
        await cog.notify_sessions.coro(cog)
    channels.update(working)
    await cog.notify_sessions.coro(cog)

    assert [embed.title for _, embed in channels[1].sent if embed] == ["Testing in Python"]
    assert len(channels[MAIN_ID].sent) == 1


async def test_failing_permission_check_does_not_stop_the_notifier(
    workshops_cog, channels, monkeypatch, caplog
):
    def permissions_for(member):  # noqa: ARG001 (unused argument)
        raise AttributeError("no member")

    channels[WORKSHOPS_ID].permissions_for = permissions_for
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert "Could not check the bot's permissions in #workshops" in caplog.text
    assert len(channels[WORKSHOPS_ID].sent) == 1


async def test_lost_connection_to_a_room_channel_does_not_stop_the_others(
    cog, channels, monkeypatch, caplog
):
    channels[MAIN_ID] = LostConnectionChannel("main-stream")
    upcoming(cog, monkeypatch, "testing-in-python", "intro-to-pandas")

    await cog.notify_sessions.coro(cog)

    assert "Could not post in Discord channel" in caplog.text
    assert len(channels[ACTIVITIES_ID].sent) == 1


async def test_purge_includes_the_channels_of_kinds(workshops_cog, channels):
    await workshops_cog.purge_all_room_channels()

    assert channels[WORKSHOPS_ID].purged
    assert not channels[1].purged


class NoPurgeChannel(FakeChannel):
    async def purge(self) -> None:
        response = type("Response", (), {"status": 403, "reason": "Forbidden"})()
        raise Forbidden(response, "Missing Permissions")


@pytest.mark.parametrize("channel", [FakeForum("workshops"), NoPurgeChannel("workshops")])
async def test_purge_goes_on_past_a_kind_channel_it_cannot_purge(workshops_cog, channels, channel):
    channels[WORKSHOPS_ID] = channel  # a forum has no purge()

    await workshops_cog.purge_all_room_channels()

    assert channels[MAIN_ID].purged
    assert channels[ACTIVITIES_ID].purged


async def test_main_channel_is_the_text_channel_of_that_name(cog, channels, monkeypatch):
    # a category of the same name, listed first, does not take the posts
    text_channel = channels.pop(1)
    reordered = {0: FakeForum("session-notifications"), 1: text_channel, **channels}
    channels.clear()
    channels.update(reordered)
    upcoming(cog, monkeypatch, "testing-in-python")

    await cog.notify_sessions.coro(cog)

    assert len(text_channel.sent) == 2


async def test_type_no_session_has_is_reported_once_the_program_is_loaded(workshops_cog, caplog):
    workshops_cog.config.kind_channel_names = {"WORKSHOPS": "workshops"}
    warning = "No session in the program has the type WORKSHOPS"
    connector = workshops_cog.program_connector
    loaded, connector.sessions_by_day = connector.sessions_by_day, None

    workshops_cog.log_channels()
    assert warning not in _log_lines(caplog)

    connector.sessions_by_day = loaded
    workshops_cog.log_channels()
    workshops_cog.log_channels()
    assert _log_lines(caplog).count(warning) == 1


async def test_purge_goes_on_past_a_room_channel_it_cannot_purge(workshops_cog, channels, caplog):
    channels[MAIN_ID] = NoPurgeChannel("main-stream")

    await workshops_cog.purge_all_room_channels()

    assert "Could not purge #main-stream" in caplog.text
    assert channels[ACTIVITIES_ID].purged
    assert channels[WORKSHOPS_ID].purged


async def test_purge_leaves_kind_channels_alone_on_several_servers(workshops_cog, channels, caplog):
    workshops_cog.bot.guilds = [object(), object()]

    await workshops_cog.purge_all_room_channels()

    assert "The bot is on several servers" in caplog.text
    assert not channels[WORKSHOPS_ID].purged
    assert channels[MAIN_ID].purged


async def test_purge_leaves_a_voice_channel_alone(workshops_cog, channels):
    voice = VoiceChannel.__new__(VoiceChannel)
    voice.name = "workshops"
    channels[WORKSHOPS_ID] = voice  # purge() would fail on this bare object

    await workshops_cog.purge_all_room_channels()

    assert channels[MAIN_ID].purged


async def test_kind_channel_is_the_one_on_the_server_of_the_room(
    workshops_cog, channels, monkeypatch
):
    # a channel of that name on another server, listed first, does not take the post
    here = channels.pop(WORKSHOPS_ID)
    elsewhere = FakeChannel("workshops")
    elsewhere.guild = FakeGuild()
    channels[WORKSHOPS_ID - 1] = elsewhere
    channels[WORKSHOPS_ID] = here
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert elsewhere.sent == []
    assert len(here.sent) == 1


async def test_kind_channel_on_another_server_only_posts_in_the_room(
    workshops_cog, channels, monkeypatch, caplog
):
    channels[WORKSHOPS_ID].guild = FakeGuild()
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert channels[WORKSHOPS_ID].sent == []
    assert len(channels[ACTIVITIES_ID].sent) == 1
    assert "Channel #workshops for WORKSHOP sessions not found" in caplog.text


async def test_kind_channel_that_is_the_rooms_channel_gets_the_rooms_post(
    workshops_cog, channels, monkeypatch
):
    workshops_cog.config.kind_channel_names = {"WORKSHOP": "activities-open-spaces"}
    upcoming(workshops_cog, monkeypatch, "intro-to-pandas")

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert [content for content, _ in channels[ACTIVITIES_ID].sent] == [
        "# Starting in 5 minutes @ Activities & Open Spaces"
    ]


class FailingOnceChannel(FakeChannel):
    """A channel that loses the connection on one of its posts, counted from 1."""

    def __init__(self, name: str, failing_post: int) -> None:
        super().__init__(name)
        self.failing_post = failing_post
        self.posts = 0

    async def send(self, content=None, embed=None) -> None:
        self.posts += 1
        if self.posts == self.failing_post:
            raise ConnectionError("Connection lost")
        await super().send(content=content, embed=embed)


async def test_heading_is_not_repeated_after_a_lost_connection(cog, channels, monkeypatch):
    # the heading and the first session get through, the second session does not
    channels[1] = FailingOnceChannel("session-notifications", failing_post=3)
    upcoming(cog, monkeypatch, "testing-in-python", "intro-to-pandas")

    with pytest.raises(ConnectionError):
        await cog.notify_sessions.coro(cog)
    await cog.notify_sessions.coro(cog)

    assert [content or embed.title for content, embed in channels[1].sent] == [
        "# Sessions starting in 5 minutes:",
        "Testing in Python",
        "Intro to pandas",
    ]


async def test_heading_is_posted_when_the_first_try_lost_it(cog, channels, monkeypatch):
    channels[1] = FailingOnceChannel("session-notifications", failing_post=1)
    upcoming(cog, monkeypatch, "testing-in-python")

    with pytest.raises(ConnectionError):
        await cog.notify_sessions.coro(cog)
    await cog.notify_sessions.coro(cog)

    assert [content for content, _ in channels[1].sent] == [
        "# Sessions starting in 5 minutes:",
        None,
    ]


@pytest.mark.parametrize(
    ("channel", "problem"),
    [
        (FakeForum("session-notifications"), "it takes no messages"),
        (FakeChannel("session-notifications", "embed_links"), "the bot lacks embed_links there"),
    ],
)
async def test_log_channels_warns_about_a_main_channel_it_cannot_post_in(
    cog, channels, caplog, channel, problem
):
    channels[1] = channel
    caplog.set_level("INFO")
    cog.log_channels()

    lines = _log_lines(caplog)
    assert f"Main notifications post in #session-notifications, but {problem}" in lines
    assert "Main notifications post in #session-notifications" not in lines


async def test_log_channels_names_the_main_channel_without_the_hash(cog, channels, caplog):
    cog.config.main_notification_channel_name = "#Session-Notifications"
    caplog.set_level("INFO")
    cog.log_channels()
    del channels[1]
    await cog._send_to_main_channel(content="x")

    lines = _log_lines(caplog)
    assert "Main notifications post in #session-notifications" in lines
    assert "Main notification channel #Session-Notifications not found" in lines


async def test_failing_permission_check_does_not_silence_the_channel_report(
    workshops_cog, channels, caplog
):
    def permissions_for(member):  # noqa: ARG001 (unused argument)
        raise AttributeError("no member")

    channels[WORKSHOPS_ID].permissions_for = permissions_for
    caplog.set_level("INFO")
    workshops_cog.log_channels()

    lines = _log_lines(caplog)
    assert "Could not check the bot's permissions in #workshops" in lines
    assert "Room 'Main Stream' posts in #main-stream" in lines


class FakeVoice(VoiceChannel):
    """A voice channel: it has a chat, which takes posts and can be cleared."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.purged = False

    async def purge(self) -> None:
        self.purged = True


async def test_purge_includes_a_room_in_a_voice_channel(cog, channels):
    channels[MAIN_ID] = FakeVoice("main-stream")

    await cog.purge_all_room_channels()

    assert channels[MAIN_ID].purged


@pytest.mark.parametrize("discord_id", [None, "", "not-an-id", "999999999999"])
async def test_kind_channel_takes_the_post_of_a_room_without_a_channel(
    workshops_cog, channels, monkeypatch, discord_id
):
    # the room's channel is not there to say which server: the name is looked up on all
    [workshop] = upcoming(workshops_cog, monkeypatch, "intro-to-pandas")
    workshop.slot.room.discord_id = discord_id

    await workshops_cog.notify_sessions.coro(workshops_cog)

    assert len(channels[WORKSHOPS_ID].sent) == 1
