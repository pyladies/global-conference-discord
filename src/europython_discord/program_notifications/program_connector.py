from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import aiofiles
import aiohttp

from europython_discord.program_notifications.models import Program, Room, Session

_logger = logging.getLogger(__name__)

_SPRINT_KIND_CODE = "SPRINT"
_UMBRELLA_KIND_CODE = "OTHER"
_SPRINTS_TITLE = "Sprint Sessions"
# how long ahead a session without a YouTube stream is announced, and for how long
# after its start one with a stream still is. A whole number of minutes, as the posts
# say it in minutes.
NOTICE = timedelta(minutes=5)


def combine_sprints(sessions: list[Session], warned: set | None = None) -> list[Session]:
    """Replace the sprints of a slot with one session that lists them.

    Sprints run side by side for the whole slot, so the main channel gets one
    announcement for all of them instead of one each. The combined session takes its
    title, slug and room from the schedule's own entry for that slot (the portal's
    "Sprint Sessions" entry, which is not content on its own). The sprints stay on it
    as ``sprints``, so each can still be posted in its own room's channel.

    A slot with no such entry keeps a single sprint as it is, and combines several
    under the room and link of the sprint with the first slug, with a warning.
    ``warned`` holds the slots already warned about, so a caller that parses the
    program again and again logs each one once.
    """
    warned = set() if warned is None else warned
    sprints_by_slot: dict[tuple, list[Session]] = {}
    for session in sessions:
        if session.kind.code == _SPRINT_KIND_CODE:
            sprints_by_slot.setdefault((session.slot.start, session.slot.end), []).append(session)

    combined = []
    umbrellas = []
    for session in sessions:
        if session.kind.code != _SPRINT_KIND_CODE:
            combined.append(session)
            continue
        slot = (session.slot.start, session.slot.end)
        if session is not sprints_by_slot[slot][0]:
            continue  # listed in the combined session of the slot's first sprint

        sprints = sprints_by_slot[slot]
        umbrella = _sprint_sessions_entry(sessions, sprints)
        if umbrella is None:
            if len(sprints) == 1:
                combined.append(session)
                continue
            if slot not in warned:
                warned.add(slot)
                _logger.warning(
                    f"No 'Sprint Sessions' entry with the times of the sprints at {session.start}"
                )

        combined.append(_combined_session(umbrella, sprints))
        if umbrella is not None:
            umbrellas.append(umbrella)
    # the slot's own entry is announced as the combined session, not once more on its own
    return [session for session in combined if not any(session is u for u in umbrellas)]


def _combined_session(umbrella: Session | None, sprints: list[Session]) -> Session:
    """Return one session for these sprints, on the slot's own entry if there is one."""
    # by slug, so the session does not change with the order the portal lists them in
    base = umbrella or min(sprints, key=lambda sprint: sprint.slug)
    presenters = {}
    for sprint in sprints:
        for presenter in sprint.presenters:
            presenters.setdefault(presenter.name, presenter)
    levels = {sprint.level for sprint in sprints}
    return base.model_copy(
        update={
            "title": umbrella.title if umbrella else _SPRINTS_TITLE,
            "kind": sprints[0].kind,
            "is_content": True,
            "level": levels.pop() if len(levels) == 1 else None,
            "duration_minutes": None,  # the length of the slot, not of one sprint
            "summary_md": "",
            # a blank link on the slot's own entry does not hide a sprint's link
            "youtube_url": base.livestream_url
            or next((s.livestream_url for s in sprints if s.livestream_url), None),
            "presenters": list(presenters.values()),
            # a sprint lasts the whole slot, whatever its own duration says
            "sprints": [sprint.model_copy(update={"duration_minutes": None}) for sprint in sprints],
        }
    )


def _sprint_sessions_entry(sessions: list[Session], sprints: list[Session]) -> Session | None:
    """Return the schedule's own entry for the slot of these sprints, if it has one."""
    slot = (sprints[0].slot.start, sprints[0].slot.end)
    sprint_rooms = [sprint.room for sprint in sprints]
    # the slot's own entry is in a room: one without a room is in every room
    candidates = [
        other
        for other in sessions
        if not other.is_content
        and other.kind.code != _SPRINT_KIND_CODE
        and other.room is not None
        and (other.slot.start, other.slot.end) == slot
    ]
    # of several, the one most like "Sprint Sessions": kind Other, in a room of its own
    candidates.sort(
        key=lambda other: (other.kind.code != _UMBRELLA_KIND_CODE, other.room in sprint_rooms)
    )
    return candidates[0] if candidates else None


class ProgramConnector:
    def __init__(
        self,
        api_url: str,
        cache_file: Path,
        simulated_start_time: datetime | None = None,
        *,
        fast_mode: bool = False,
    ) -> None:
        self._api_url = api_url
        self._cache_file = cache_file

        # time travel parameters for testing
        self._simulated_start_time = simulated_start_time
        if self._simulated_start_time:
            self._time_multiplier = 60 if fast_mode else 1
            self._real_start_time = datetime.now(tz=UTC)

        self._fetch_lock = asyncio.Lock()
        self.sessions_by_day: dict[date, list[Session]] | None = None
        # sprint slots already warned about, as the program is parsed on every fetch
        self._warned_sprint_slots: set = set()

    async def parse_schedule(self, schedule: dict) -> dict[date, list[Session]]:
        """Parse the portal's sessions and return them grouped by their UTC date.

        Breaks and other non-content slots are left out, unless they have a YouTube
        stream: an opening, an award or a closing is on the stream like any session,
        so it is announced too. The sprints of a slot are combined into one session.
        """
        program: Program = Program.model_validate(schedule)

        sessions_by_day = {}
        for session in combine_sprints(program.sessions, self._warned_sprint_slots):
            if not session.is_content and not session.livestream_url:
                continue
            day = session.start.astimezone(UTC).date()
            sessions_by_day.setdefault(day, []).append(session)

        return sessions_by_day

    def get_rooms(self) -> list[Room]:
        """Rooms of the loaded schedule that have a Discord channel.

        Sprint rooms are left out: their channels belong to the sprint projects, so a
        session in all rooms is not posted there and a test run does not purge them.
        """
        rooms = {}
        for sessions in (self.sessions_by_day or {}).values():
            for session in sessions:
                if session.kind.code == _SPRINT_KIND_CODE:
                    continue
                if session.room is not None and session.room.discord_id:
                    rooms.setdefault(session.room.discord_id, session.room)
        return list(rooms.values())

    def get_all_rooms(self) -> list[Room]:
        """Every room of the loaded schedule, sprint rooms included, by name."""
        rooms = {}
        for sessions in (self.sessions_by_day or {}).values():
            for session in sessions:
                for room in [session.room, *(sprint.room for sprint in session.sprints)]:
                    if room is not None:
                        rooms.setdefault((room.name, room.discord_id or ""), room)
        return [rooms[key] for key in sorted(rooms)]

    async def fetch_schedule(self) -> None:
        """Fetch schedule data from the portal API and write it to a file as backup."""
        async with self._fetch_lock:
            try:
                async with (
                    aiohttp.ClientSession() as session,
                    session.get(self._api_url) as response,
                ):
                    response.raise_for_status()
                    schedule = await response.json()
                # parse before writing, so a payload the bot cannot read never replaces the cache
                sessions_by_day = await self.parse_schedule(schedule)

            # ValueError covers invalid JSON and a payload that fails validation
            except (aiohttp.ClientError, ValueError) as e:
                _logger.warning(f"Error fetching schedule: {e}.")

                if self.sessions_by_day is not None:
                    _logger.info("Schedule not updated, using the one loaded in memory.")
                    return

                self.sessions_by_day = await self._get_schedule_from_cache()
                _logger.info("Schedule loaded from cache file.")
                return

            _logger.info("Schedule fetched successfully.")

            # write schedule to file in case the API goes down
            _logger.info(f"Writing schedule to {self._cache_file}...")
            Path(self._cache_file).parent.mkdir(exist_ok=True, parents=True)
            async with aiofiles.open(self._cache_file, "w") as f:
                await f.write(json.dumps(schedule, indent=2))
            _logger.info("Schedule written to cache file.")

            self.sessions_by_day = sessions_by_day
            _logger.info("Schedule parsed and loaded.")

    async def _get_schedule_from_cache(self) -> dict[date, list[Session]] | None:
        """Get the schedule data from the cache file."""
        try:
            _logger.info(f"Getting schedule from cache file {self._cache_file}...")
            async with aiofiles.open(self._cache_file) as f:
                schedule = json.loads(await f.read())

            return await self.parse_schedule(schedule)

        except FileNotFoundError:
            _logger.exception("Schedule cache file not found and no schedule is already loaded.")
        except ValueError:
            _logger.exception("Schedule cache file cannot be read and no schedule is loaded.")
        return None

    async def _get_now(self) -> datetime:
        """Get the current time in the conference timezone."""
        if self._simulated_start_time:
            elapsed = datetime.now(tz=UTC) - self._real_start_time
            simulated_now = self._simulated_start_time + elapsed * self._time_multiplier
            return simulated_now.astimezone(UTC)

        return datetime.now(tz=UTC)

    async def get_sessions_by_date(self, date_now: date) -> list[Session]:
        if self.sessions_by_day is None:
            await self.fetch_schedule()

        sessions_on_day = []

        try:
            sessions_on_day = self.sessions_by_day[date_now]
        except KeyError:
            # debug to keep the logs clean,
            # because this is expected on non-conference days
            _logger.debug(f"No sessions found on {date_now}")
        except TypeError:
            _logger.exception("Schedule data is not loaded.")

        return sessions_on_day

    async def get_upcoming_sessions(self) -> list[Session]:
        """Return the sessions to announce now.

        A session with a YouTube stream is announced when it starts, by its slot on the
        schedule, so that the link is posted when the stream is on. Any other session
        is announced ``NOTICE`` ahead.
        """
        now = await self._get_now()

        if self._simulated_start_time:
            _logger.debug(f"Simulated time now: {now}")

        # around midnight UTC, the sessions to announce can be on the day before or after
        days = sorted({(now - NOTICE).date(), now.date(), (now + NOTICE).date()})
        sessions = [session for day in days for session in await self.get_sessions_by_date(day)]

        return [session for session in sessions if _is_due(session, now)]


def _is_due(session: Session, now: datetime) -> bool:
    """Return whether this is the time to announce a session.

    Both windows are ``NOTICE`` long, so that a session is still announced after a
    schedule update or a lost connection held it up.
    """
    if session.livestream_url:
        return session.start <= now < session.start + NOTICE
    return now < session.start <= now + NOTICE
