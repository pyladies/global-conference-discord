import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from http import HTTPStatus
from pathlib import Path

import aiofiles
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from europython_discord.program_notifications.program_connector import ProgramConnector

mock_schedule_file = Path(__file__).parent / "mock_schedule.json"


@pytest.fixture
def mock_schedule():
    with mock_schedule_file.open() as f:
        return json.load(f)


@pytest.fixture
def cache_file(tmp_path):
    return tmp_path / "cache.json"


@pytest.fixture
async def program_connector(cache_file):
    return ProgramConnector(api_url="http://test.api/schedule", cache_file=cache_file)


@pytest.fixture
async def mock_client(aiohttp_client, unused_tcp_port_factory, mock_schedule):
    async def mock_api_handler(request):  # noqa: ARG001 (unused argument)
        return web.json_response(mock_schedule)

    app = web.Application()
    app.router.add_get("/schedule", mock_api_handler)

    server = TestServer(app, port=unused_tcp_port_factory())
    return await aiohttp_client(server)


@pytest.fixture
async def mock_schedule_url(mock_client):
    return str(mock_client.make_url("/schedule"))


@pytest.mark.asyncio
async def test_parse_schedule(program_connector, mock_schedule):
    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    assert len(sessions_by_day) == 3

    # the break is left out
    assert len(sessions_by_day[date(2026, 11, 7)]) == 3
    assert len(sessions_by_day[date(2026, 11, 8)]) == 2
    assert len(sessions_by_day[date(2026, 11, 9)]) == 1


def _sprint_entry(slug, kind, room, presenter=None, *, is_content=True):
    title = slug.replace("-", " ").title()
    return {
        "slug": slug,
        "title": title,
        "kind": kind,
        "is_content": is_content,
        "level": "ALL" if is_content else None,
        "duration_minutes": 30 if is_content else 480,
        "summary_md": "Summary of " + title,
        "youtube_url": None,
        "slot": {
            "start": "2026-11-09T15:00:00Z",
            "end": "2026-11-09T23:00:00Z",
            "room": {"name": room, "url": None, "discord_id": None},
        },
        "presenters": [{"name": presenter, "role": "Sprint Project Lead"}] if presenter else [],
    }


SPRINT = {"code": "SPRINT", "name": "Sprint"}
OTHER = {"code": "OTHER", "name": "Other"}


@pytest.mark.asyncio
async def test_parse_schedule_combines_sprints(program_connector, mock_schedule):
    mock_schedule["sessions"] = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
        _sprint_entry("toolkit-sprint", SPRINT, "Sprints 2", "Keith"),
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    [session] = sessions_by_day[date(2026, 11, 9)]
    # title, slug and room are those of the slot's own entry, not of a sprint
    assert session.slug == "sprint-sessions"
    assert session.title == "Sprint Sessions"
    assert session.room.name == "Sprint"
    assert session.kind.name == "Sprint"
    assert session.duration == 480
    assert session.level == "ALL"
    assert [presenter.name for presenter in session.presenters] == ["Tim", "Keith"]
    assert [sprint.slug for sprint in session.sprints] == ["django-sprint", "toolkit-sprint"]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_url", [None, "", " "])
async def test_combined_sprints_take_a_sprints_link_when_the_slot_entry_has_none(
    program_connector, mock_schedule, entry_url
):
    link = "https://www.youtube.com/watch?v=toolkit"
    mock_schedule["sessions"] = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1"),
        {
            **_sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
            "youtube_url": entry_url,
        },
        {**_sprint_entry("toolkit-sprint", SPRINT, "Sprints 2"), "youtube_url": f" {link} "},
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.livestream_url == link


@pytest.mark.asyncio
async def test_combined_sprints_prefer_the_link_of_the_slot_entry(program_connector, mock_schedule):
    link = "https://www.youtube.com/watch?v=sprints"
    mock_schedule["sessions"] = [
        {**_sprint_entry("django-sprint", SPRINT, "Sprints 1"), "youtube_url": "https://x.example"},
        {
            **_sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
            "youtube_url": link,
        },
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.livestream_url == link


@pytest.mark.asyncio
async def test_parse_schedule_combines_sprints_without_slot_entry(program_connector, mock_schedule):
    mock_schedule["sessions"] = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("toolkit-sprint", SPRINT, "Sprints 2", "Keith"),
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.title == "Sprint Sessions"
    assert session.duration == 480
    assert len(session.sprints) == 2


@pytest.mark.asyncio
async def test_parse_schedule_keeps_a_single_sprint_without_slot_entry(
    program_connector, mock_schedule
):
    mock_schedule["sessions"] = [_sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim")]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.title == "Django Sprint"
    assert session.summary_md == "Summary of Django Sprint"
    assert session.sprints == []


@pytest.mark.asyncio
async def test_parse_schedule_sprint_order_does_not_change_the_session(
    program_connector, mock_schedule
):
    sprints = [
        _sprint_entry("toolkit-sprint", SPRINT, "Sprints 2", "Keith"),
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
    ]
    keys = []
    for ordered in (sprints, sprints[::-1]):
        mock_schedule["sessions"] = ordered
        sessions_by_day = await program_connector.parse_schedule(mock_schedule)
        [session] = sessions_by_day[date(2026, 11, 9)]
        keys.append(session.key)

    assert keys[0] == keys[1]
    assert keys[0][0] == "django-sprint"


@pytest.mark.asyncio
async def test_parse_schedule_ignores_a_roomless_entry_in_the_sprint_slot(
    program_connector, mock_schedule
):
    announcement = _sprint_entry("announcements", OTHER, "unused", is_content=False)
    announcement["slot"]["room"] = None
    mock_schedule["sessions"] = [
        announcement,
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.slug == "sprint-sessions"
    assert session.room.name == "Sprint"


@pytest.mark.asyncio
async def test_parse_schedule_combines_sprints_per_slot(program_connector, mock_schedule):
    later = _sprint_entry("late-sprint", SPRINT, "Sprints 1", "Tim")
    later["slot"]["end"] = "2026-11-09T19:00:00Z"
    mock_schedule["sessions"] = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("toolkit-sprint", SPRINT, "Sprints 2", "Tim"),
        _sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
        later,
    ]
    mock_schedule["sessions"][1]["level"] = "BEGINNER"

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    combined, alone = sessions_by_day[date(2026, 11, 9)]
    assert [sprint.slug for sprint in combined.sprints] == ["django-sprint", "toolkit-sprint"]
    # the same lead on two sprints is named once, and mixed levels give no level
    assert [presenter.name for presenter in combined.presenters] == ["Tim"]
    assert combined.level is None
    # each sprint shows the length of the slot
    assert [sprint.duration for sprint in combined.sprints] == [480, 480]
    assert alone.slug == "late-sprint"
    assert alone.sprints == []


@pytest.mark.asyncio
async def test_get_rooms_leaves_out_sprint_rooms(program_connector, mock_schedule):
    entries = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("toolkit-sprint", SPRINT, "Sprints 2", "Keith"),
        _sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
        _sprint_entry("long-workshop", {"code": "WORKSHOP", "name": "Workshop"}, "Workshop"),
    ]
    for discord_id, entry in enumerate(entries, start=11):
        entry["slot"]["room"]["discord_id"] = str(discord_id)
    mock_schedule["sessions"] = entries

    program_connector.sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    # neither the sprints' own rooms nor the room of the combined session
    assert [room.name for room in program_connector.get_rooms()] == ["Workshop"]


@pytest.mark.asyncio
async def test_parse_schedule_prefers_the_sprint_sessions_entry(program_connector, mock_schedule):
    lunch = _sprint_entry("lunch", {"code": "BREAK", "name": "Break"}, "Main", is_content=False)
    shared = _sprint_entry("sprint-desk", OTHER, "Sprints 1", is_content=False)
    mock_schedule["sessions"] = [
        lunch,
        shared,
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    # kind Other before a break, and a room of its own before a sprint's room
    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.slug == "sprint-sessions"


@pytest.mark.asyncio
async def test_missing_sprint_sessions_entry_is_warned_about_once(
    program_connector, mock_schedule, caplog
):
    mock_schedule["sessions"] = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("toolkit-sprint", SPRINT, "Sprints 2", "Keith"),
    ]

    with caplog.at_level("WARNING"):
        await program_connector.parse_schedule(mock_schedule)
        await program_connector.parse_schedule(mock_schedule)

    assert [record.message for record in caplog.records] == [
        "No 'Sprint Sessions' entry with the times of the sprints at 2026-11-09 15:00:00+00:00"
    ]


@pytest.mark.asyncio
async def test_single_sprint_without_slot_entry_is_not_warned_about(
    program_connector, mock_schedule, caplog
):
    mock_schedule["sessions"] = [_sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim")]

    with caplog.at_level("WARNING"):
        await program_connector.parse_schedule(mock_schedule)

    assert caplog.records == []


@pytest.mark.asyncio
async def test_parse_schedule_keeps_other_sessions_in_a_sprint_slot(
    program_connector, mock_schedule
):
    mock_schedule["sessions"] = [
        _sprint_entry("django-sprint", SPRINT, "Sprints 1", "Tim"),
        _sprint_entry("long-workshop", {"code": "WORKSHOP", "name": "Workshop"}, "Workshop"),
    ]

    sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    assert [session.slug for session in sessions_by_day[date(2026, 11, 9)]] == [
        "django-sprint",
        "long-workshop",
    ]


@pytest.mark.asyncio
async def test_parse_schedule_empty_program(program_connector, mock_schedule):
    mock_schedule["program"] = "internal"
    mock_schedule["sessions"] = []

    assert await program_connector.parse_schedule(mock_schedule) == {}


@pytest.mark.asyncio
async def test_fetch_schedule(program_connector, mock_schedule_url, cache_file, mock_schedule):
    program_connector._api_url = mock_schedule_url

    await program_connector.fetch_schedule()

    async with aiofiles.open(cache_file) as f:
        cached_data = json.loads(await f.read())
        assert cached_data == mock_schedule


@pytest.mark.asyncio
async def test_get_schedule_from_cache(program_connector, mock_schedule, cache_file):
    async with aiofiles.open(cache_file, "w") as f:
        await f.write(json.dumps(mock_schedule))

    sessions_by_day = await program_connector._get_schedule_from_cache()

    assert len(sessions_by_day) == 3
    assert len(sessions_by_day[date(2026, 11, 7)]) == 3
    assert len(sessions_by_day[date(2026, 11, 8)]) == 2
    assert len(sessions_by_day[date(2026, 11, 9)]) == 1


@pytest.mark.asyncio
async def test_get_sessions_by_date(program_connector, mock_schedule_url):
    program_connector._api_url = mock_schedule_url

    await program_connector.fetch_schedule()

    sessions = await program_connector.get_sessions_by_date(date(2026, 11, 7))
    assert [session.title for session in sessions] == [
        "Opening Keynote",
        "Testing in Python",
        "Intro to pandas",
    ]

    sessions = await program_connector.get_sessions_by_date(date(2026, 11, 8))
    assert [session.title for session in sessions] == [
        "Packaging Python",
        "Late Night Lightning Talks",
    ]

    sessions = await program_connector.get_sessions_by_date(date(2026, 11, 9))
    assert [session.title for session in sessions] == ["Closing"]

    # Test for a day with no sessions
    sessions = await program_connector.get_sessions_by_date(date(2026, 11, 10))
    assert len(sessions) == 0


@pytest.mark.asyncio
async def test_get_upcoming_sessions(program_connector, mock_schedule_url):
    program_connector._api_url = mock_schedule_url

    await program_connector.fetch_schedule()

    program_connector._real_start_time = datetime.now(tz=UTC)
    program_connector._time_multiplier = 1

    # Test with a simulated time in 5 minutes range before a session with a YouTube
    # stream, which is announced when it starts
    program_connector._simulated_start_time = datetime(2026, 11, 7, 13, 57, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert len(upcoming_sessions) == 0

    # Test with a simulated time at the start of that session, which is in all rooms
    program_connector._simulated_start_time = datetime(2026, 11, 7, 14, 0, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert [session.title for session in upcoming_sessions] == ["Opening Keynote"]
    assert upcoming_sessions[0].room is None

    # Test with a simulated time 5 minutes into that session
    program_connector._simulated_start_time = datetime(2026, 11, 7, 14, 5, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert len(upcoming_sessions) == 0

    # Test with a simulated time in 5 minutes range where there are 2 upcoming sessions
    program_connector._simulated_start_time = datetime(2026, 11, 7, 14, 41, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert len(upcoming_sessions) == 2

    # Test with a simulated time before any session in the mock schedule
    program_connector._simulated_start_time = datetime(2026, 11, 7, 13, 0, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert len(upcoming_sessions) == 0

    # Test with a simulated time after all sessions in the mock schedule
    program_connector._simulated_start_time = datetime(2026, 11, 9, 11, 0, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert len(upcoming_sessions) == 0

    # Test with a simulated time in 5 minutes range before a break
    program_connector._simulated_start_time = datetime(2026, 11, 7, 14, 26, 0, tzinfo=UTC)
    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert len(upcoming_sessions) == 0


@pytest.mark.asyncio
async def test_get_rooms(program_connector, mock_schedule):
    assert program_connector.get_rooms() == []

    program_connector.sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    rooms = program_connector.get_rooms()
    assert [room.name for room in rooms] == ["Main Stream", "Activities & Open Spaces"]
    assert rooms[0].discord_id == "1253767145725235229"


@pytest.mark.asyncio
async def test_get_rooms_skips_rooms_without_discord_id(program_connector, mock_schedule):
    for session in mock_schedule["sessions"]:
        room = session["slot"]["room"]
        if room and room["name"] == "Main Stream":
            room["discord_id"] = None

    program_connector.sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    assert [room.name for room in program_connector.get_rooms()] == ["Activities & Open Spaces"]


@pytest.mark.asyncio
async def test_fetch_schedule_error_handling(
    program_connector, unused_tcp_port_factory, aiohttp_client
):
    async def mock_api_handler(request):  # noqa: ARG001 (unused argument)
        return web.Response(status=HTTPStatus.INTERNAL_SERVER_ERROR)

    app = web.Application()
    app.router.add_get("/schedule", mock_api_handler)

    server = TestServer(app, port=unused_tcp_port_factory())
    client = await aiohttp_client(server)

    program_connector._api_url = str(client.make_url("/schedule"))

    await program_connector.fetch_schedule()

    assert program_connector.sessions_by_day is None


@pytest.mark.asyncio
async def test_get_sessions_by_date_with_empty_schedule(program_connector):
    sessions = await program_connector.get_sessions_by_date(date(2026, 11, 7))
    assert len(sessions) == 0


@pytest.mark.asyncio
async def test_get_now_with_simulation(program_connector):
    simulated_start_time = datetime(2026, 11, 7, 14, 0, 0, tzinfo=UTC)
    program_connector._simulated_start_time = simulated_start_time
    program_connector._real_start_time = datetime.now(tz=UTC)
    program_connector._time_multiplier = 60

    # ensure time is ticking between start and finish of this test
    await asyncio.sleep(0.001)

    assert await program_connector._get_now() > simulated_start_time


@pytest.mark.asyncio
async def test_get_now_without_simulation(program_connector):
    now = await program_connector._get_now()

    # ensure time is ticking between start and finish of this test
    await asyncio.sleep(0.001)

    assert datetime.now(tz=UTC) > now


@pytest.mark.asyncio
async def test_get_upcoming_sessions_across_midnight(program_connector, mock_schedule):
    midnight = {
        **mock_schedule["sessions"][2],
        "slug": "midnight-talk",
        "title": "Midnight Talk",
        "slot": {
            "start": "2026-11-08T00:00:00Z",
            "end": "2026-11-08T00:30:00Z",
            "room": mock_schedule["sessions"][2]["slot"]["room"],
        },
    }
    mock_schedule["sessions"].append(midnight)
    program_connector.sessions_by_day = await program_connector.parse_schedule(mock_schedule)

    program_connector._simulated_start_time = datetime(2026, 11, 7, 23, 57, 0, tzinfo=UTC)
    program_connector._real_start_time = datetime.now(tz=UTC)
    program_connector._time_multiplier = 1

    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert [session.title for session in upcoming_sessions] == ["Midnight Talk"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("youtube_url", "minute", "expected"),
    [
        # with a stream: when it starts, not ahead, and not once the window is over
        ("https://www.youtube.com/watch?v=x", -1, []),
        ("https://www.youtube.com/watch?v=x", 0, ["Testing in Python"]),
        ("https://www.youtube.com/watch?v=x", 4, ["Testing in Python"]),
        ("https://www.youtube.com/watch?v=x", 5, []),
        # without one: 5 minutes ahead, and not once it has started
        (None, -6, []),
        (None, -5, ["Testing in Python"]),
        (None, -1, ["Testing in Python"]),
        (None, 0, []),
        # a blank link is no stream
        (" ", -1, ["Testing in Python"]),
        (" ", 0, []),
    ],
)
async def test_get_upcoming_sessions_with_and_without_a_stream(
    program_connector, mock_schedule, youtube_url, minute, expected
):
    talk = {**mock_schedule["sessions"][2], "youtube_url": youtube_url}
    program_connector.sessions_by_day = await program_connector.parse_schedule({"sessions": [talk]})

    start = datetime(2026, 11, 7, 14, 45, 0, tzinfo=UTC)
    program_connector._simulated_start_time = start + timedelta(minutes=minute)
    program_connector._real_start_time = datetime.now(tz=UTC)
    # the clock stands still, so that the edges of the windows are exact
    program_connector._time_multiplier = 0

    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert [session.title for session in upcoming_sessions] == expected


@pytest.mark.asyncio
async def test_get_upcoming_sessions_with_a_stream_after_midnight(program_connector, mock_schedule):
    late = {
        **mock_schedule["sessions"][2],
        "youtube_url": "https://www.youtube.com/watch?v=x",
        "slot": {
            "start": "2026-11-07T23:58:00Z",
            "end": "2026-11-08T00:28:00Z",
            "room": mock_schedule["sessions"][2]["slot"]["room"],
        },
    }
    program_connector.sessions_by_day = await program_connector.parse_schedule({"sessions": [late]})

    program_connector._simulated_start_time = datetime(2026, 11, 8, 0, 1, 0, tzinfo=UTC)
    program_connector._real_start_time = datetime.now(tz=UTC)
    program_connector._time_multiplier = 1

    upcoming_sessions = await program_connector.get_upcoming_sessions()
    assert [session.title for session in upcoming_sessions] == ["Testing in Python"]


@pytest.mark.asyncio
async def test_fetch_schedule_invalid_payload_keeps_schedule(  # noqa: PLR0913
    program_connector,
    mock_schedule_url,
    cache_file,
    mock_schedule,
    aiohttp_client,
    unused_tcp_port_factory,
):
    program_connector._api_url = mock_schedule_url
    await program_connector.fetch_schedule()
    loaded = program_connector.sessions_by_day

    async def bad_api_handler(request):  # noqa: ARG001 (unused argument)
        return web.json_response({"sessions": [{"slug": "x"}]})

    app = web.Application()
    app.router.add_get("/schedule", bad_api_handler)
    client = await aiohttp_client(TestServer(app, port=unused_tcp_port_factory()))
    program_connector._api_url = str(client.make_url("/schedule"))

    await program_connector.fetch_schedule()

    assert program_connector.sessions_by_day is loaded
    async with aiofiles.open(cache_file) as f:
        assert json.loads(await f.read()) == mock_schedule


@pytest.mark.asyncio
async def test_fetch_schedule_invalid_json_falls_back_to_cache(
    program_connector, cache_file, mock_schedule, aiohttp_client, unused_tcp_port_factory
):
    async with aiofiles.open(cache_file, "w") as f:
        await f.write(json.dumps(mock_schedule))

    async def bad_api_handler(request):  # noqa: ARG001 (unused argument)
        return web.Response(text="not json", content_type="application/json")

    app = web.Application()
    app.router.add_get("/schedule", bad_api_handler)
    client = await aiohttp_client(TestServer(app, port=unused_tcp_port_factory()))
    program_connector._api_url = str(client.make_url("/schedule"))

    await program_connector.fetch_schedule()

    assert len(program_connector.sessions_by_day[date(2026, 11, 7)]) == 3


@pytest.mark.asyncio
async def test_get_schedule_from_unreadable_cache(program_connector, cache_file):
    async with aiofiles.open(cache_file, "w") as f:
        await f.write(json.dumps({"days": {}}))

    assert await program_connector._get_schedule_from_cache() is None


@pytest.mark.asyncio
async def test_parse_schedule_keeps_a_non_content_session_with_a_youtube_stream(program_connector):
    kind = {"code": "OPENING", "name": "Opening"}
    opening = {
        **_sprint_entry("welcome", kind, "Main", is_content=False),
        "youtube_url": "https://youtu.be/opening",
    }
    lunch = _sprint_entry("lunch", {"code": "BREAK", "name": "Break"}, "Main", is_content=False)
    blank = {**lunch, "slug": "coffee", "youtube_url": "  "}

    sessions_by_day = await program_connector.parse_schedule({"sessions": [opening, lunch, blank]})

    # the breaks are left out, the one with a blank link too
    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.slug == "welcome"
    assert session.livestream_url == "https://youtu.be/opening"


@pytest.mark.asyncio
async def test_parse_schedule_has_the_sprint_sessions_entry_with_a_stream_once(program_connector):
    sessions = [
        {
            **_sprint_entry("sprint-sessions", OTHER, "Sprint", is_content=False),
            "youtube_url": "https://youtu.be/sprints",
        },
        _sprint_entry("sprint-a", SPRINT, "Sprints 1", "Ada"),
        _sprint_entry("sprint-b", SPRINT, "Sprints 2", "Bea"),
    ]

    sessions_by_day = await program_connector.parse_schedule({"sessions": sessions})

    # only as the combined session, not once more as an entry of its own
    [session] = sessions_by_day[date(2026, 11, 9)]
    assert session.title == "Sprint Sessions"
    assert [sprint.slug for sprint in session.sprints] == ["sprint-a", "sprint-b"]
