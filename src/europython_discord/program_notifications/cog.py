from __future__ import annotations

import logging
from datetime import timedelta

from discord import Client, Embed, HTTPException, StageChannel, TextChannel, Thread, VoiceChannel
from discord.ext import commands, tasks

from europython_discord.program_notifications import session_to_embed
from europython_discord.program_notifications.config import ProgramNotificationsConfig
from europython_discord.program_notifications.models import Room, Session

# from europython_discord.program_notifications.livestream_connector import LivestreamConnector
from europython_discord.program_notifications.program_connector import (
    _SPRINT_KIND_CODE,
    NOTICE,
    ProgramConnector,
)

_logger = logging.getLogger(__name__)


def _posting_problem(channel: TextChannel) -> str | None:
    """Return why the bot cannot post its announcements in this channel, if it cannot."""
    if not hasattr(channel, "send"):
        return "it takes no messages"  # a forum or category channel
    send = "send_messages_in_threads" if isinstance(channel, Thread) else "send_messages"
    permissions = channel.permissions_for(channel.guild.me)
    needed = ("view_channel", send, "embed_links")
    missing = [name for name in needed if not getattr(permissions, name)]
    if missing:
        return f"the bot lacks {', '.join(missing)} there"
    return None


def _is_text_channel(channel: object) -> bool:
    """Return whether this is a channel for messages, not a category, forum or voice channel."""
    return hasattr(channel, "send") and not isinstance(channel, (VoiceChannel, StageChannel))


def _safe_posting_problem(channel: TextChannel) -> str | None:
    """Return why the bot cannot post in this channel, without ever raising.

    A check that fails is logged and counts as no problem: it must not stop the
    notifier or the rest of the startup log.
    """
    try:
        return _posting_problem(channel)
    except Exception:
        _logger.exception(f"Could not check the bot's permissions in #{channel.name}")
        return None


def _when(session: Session) -> str:
    """Return when a session starts as its announcement says it.

    A session with a YouTube stream is announced when it starts, any other ``NOTICE``
    ahead: see ``ProgramConnector.get_upcoming_sessions``.
    """
    if session.livestream_url:
        return "now"
    minutes = NOTICE // timedelta(minutes=1)
    return f"in {minutes} minute" if minutes == 1 else f"in {minutes} minutes"


def _clean_name(configured: str) -> str:
    """Return a channel name from the config without surrounding spaces or a leading #."""
    return configured.strip().lstrip("#")


def _same_channel_name(configured: str, channel: object) -> bool:
    """Return whether a channel has the name the config gives, with or without # or capitals."""
    name = getattr(channel, "name", None)
    return name is not None and name.casefold() == _clean_name(configured).casefold()


class ProgramNotificationsCog(commands.Cog):
    def __init__(
        self,
        bot: Client,
        config: ProgramNotificationsConfig,
        conference: str,
        refresh_minutes: float = 1,
    ) -> None:
        self.bot = bot
        self.config = config
        self.refresh_minutes = refresh_minutes
        self.program_connector = ProgramConnector(
            api_url=f"{self.config.api_base_url.rstrip('/')}/{conference}/sessions/",
            cache_file=self.config.schedule_cache_file,
            simulated_start_time=self.config.simulated_start_time,
            fast_mode=self.config.fast_mode,
        )

        # self.livestream_connector = LivestreamConnector(self.config.livestream_url_file)

        self.notified_sessions = set()
        # the room ids last logged, to log them again only when the portal changes them
        self._logged_room_ids: list[tuple[str, str | None]] | None = None
        # whether the session types of the config have been checked against the program
        self._checked_kinds = False
        # the sessions whose batch has its heading in the main channel, so that a
        # second try after a lost connection does not post the heading again
        self._headed_sessions = set()
        _logger.info("Cog 'Program Notifications' has been initialized")

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self.program_connector.sessions_by_day is None:
            await self.program_connector.fetch_schedule()
        self.log_channels()
        if self.config.simulated_start_time:
            _logger.info("Running in simulated time mode.")
            _logger.info("Will purge all room channels to avoid pile-up of test notifications.")
            await self.purge_all_room_channels()
            _logger.debug(f"Simulated start time: {self.config.simulated_start_time}")
            _logger.debug(f"Fast mode: {self.config.fast_mode}")
        _logger.info("Starting the session notifier...")
        self.notify_sessions.start()
        _logger.info("Cog 'Program Notifications' is ready")

    async def cog_load(self) -> None:
        """Start schedule updater task."""
        _logger.info(
            "Starting the schedule updater and setting the interval for the session notifier..."
        )
        self.fetch_schedule.change_interval(minutes=self.refresh_minutes)
        self.fetch_schedule.start()
        # self.fetch_livestreams.start()
        self.notify_sessions.change_interval(
            seconds=2 if self.config.fast_mode and self.config.simulated_start_time else 60
        )
        _logger.info("Schedule updater started and interval set for the session notifier")

    async def cog_unload(self) -> None:
        """Stop all tasks."""
        _logger.info("Stopping the schedule updater and the session notifier...")
        self.fetch_schedule.stop()
        self.notify_sessions.stop()
        _logger.info("Stopped the schedule updater and the session notifier")

    @tasks.loop(minutes=1)
    async def fetch_schedule(self) -> None:
        _logger.info("Starting the periodic schedule update...")
        await self.program_connector.fetch_schedule()
        # before the bot is ready no channel can be found; on_ready logs them then
        if self.bot.is_ready():
            self.log_channels()

    def log_channels(self) -> None:
        """Log the channel each room posts in, and warn about any it cannot post in.

        Runs when the bot is ready and again whenever a room's Discord id changes in
        the portal, so the bot's logs show the effect of an edit in the portal. Only
        a log: a failure here must not stop the notifier or the schedule updates.
        """
        try:
            self._log_channels()
        except Exception:
            _logger.exception("Could not check the rooms' Discord channels")

    def _log_channels(self) -> None:
        self._check_kinds()
        rooms = self.program_connector.get_all_rooms()
        room_ids = [(room.name, room.discord_id) for room in rooms]
        if room_ids == self._logged_room_ids:
            return
        first_time = self._logged_room_ids is None
        self._logged_room_ids = room_ids

        if first_time:
            self._log_main_channel()
            self._log_kind_channels()

        for room in rooms:
            channel = self._get_room_channel(room)  # warns when there is none
            if channel is None:
                continue
            problem = _safe_posting_problem(channel)
            if problem:
                _logger.warning(f"Room {room.name!r} posts in #{channel.name}, but {problem}")
            else:
                _logger.info(f"Room {room.name!r} posts in #{channel.name}")

    # @tasks.loop(minutes=5)
    # async def fetch_livestreams(self) -> None:
    #    _logger.info("Starting the periodic livestream update...")
    #    await self.livestream_connector.fetch_livestreams()
    #    _logger.info("Finished the periodic livestream update.")

    @tasks.loop()
    async def notify_sessions(self) -> None:
        # determine sessions to send notifications for
        sessions_to_notify = []
        late_sprints = []
        for session in await self.program_connector.get_upcoming_sessions():
            # a combined sprint session also counts as notified through its sprints,
            # so adding or removing the slot's own entry does not post it again
            keys = {session.key, *(sprint.key for sprint in session.sprints)}
            if not keys & self.notified_sessions:
                sessions_to_notify.append(session)
                continue
            # already notified, but a sprint published since then still gets its own post
            late_sprints += [
                (sprint, _when(session))
                for sprint in session.sprints
                if sprint.key not in self.notified_sessions
            ]

        for sprint, when in late_sprints:
            self.notified_sessions.add(sprint.key)
            await self._send_sprint(sprint, when)

        # the sessions that start now and those that start later, each under
        # their own heading
        sessions_by_when: dict[str, list[Session]] = {}
        for session in sessions_to_notify:
            sessions_by_when.setdefault(_when(session), []).append(session)

        for when, sessions in sessions_by_when.items():
            keys = {session.key for session in sessions}
            if not keys <= self._headed_sessions:
                await self._send_to_main_channel(content=f"# Sessions starting {when}:")
                self._headed_sessions |= keys

            for session in sessions:
                await self._notify_session(session, when)

    async def _notify_session(self, session: Session, when: str) -> None:
        """Announce a session in the main channel and in the channels of its room or type."""
        # a session without a room, such as a keynote, is in every room
        rooms = [session.room] if session.room else self.program_connector.get_rooms()
        room_label = session.room.name if session.room else "all rooms"

        embed = session_to_embed.create_session_embed(session, self._session_url(session))

        await self._send_to_main_channel(embed=embed)
        # from here on a failure must not post the session again
        self.notified_sessions.add(session.key)
        self.notified_sessions.update(sprint.key for sprint in session.sprints)

        # each sprint of a combined sprint session goes to its own channel, and the
        # combined post stays out of a channel that has a sprint's own post
        sprint_channels = [await self._send_sprint(sprint, when) for sprint in session.sprints]

        # a session of a type with a channel of its own is announced there, and in
        # its room's channel only when that fails
        if await self._send_to_kind_channel(session, embed, sprint_channels, when):
            return

        for room in rooms:
            room_channel = self._get_room_channel(room)
            if room_channel is None or room_channel in sprint_channels:
                continue
            await self._send(room_channel, room, f"# Starting {when} @ {room_label}", embed)

    def _log_main_channel(self) -> None:
        """Log the main notification channel, and warn if the bot cannot post in it."""
        name = _clean_name(self.config.main_notification_channel_name)
        channel = self._find_channel(name)
        if channel is None:
            _logger.warning(f"Main notification channel #{name} not found")
            return
        problem = _safe_posting_problem(channel)
        if problem:
            _logger.warning(f"Main notifications post in #{channel.name}, but {problem}")
        else:
            _logger.info(f"Main notifications post in #{channel.name}")

    def _log_kind_channels(self) -> None:
        """Log the channel each session type posts in, and warn about any it cannot post in."""
        for kind in self.config.kind_channel_names:
            channel = self._get_kind_channel(kind)  # warns when there is none
            if channel is None:
                continue
            where = f"{kind} sessions post in #{channel.name}"
            if not _is_text_channel(channel):
                _logger.warning(f"{where}, but it is not a text channel")
                continue
            problem = _safe_posting_problem(channel)
            if problem:
                _logger.warning(f"{where}, but {problem}")
            else:
                _logger.info(f"{where}, not in their rooms' channels")

    def _check_kinds(self) -> None:
        """Warn once, when the program is loaded, about a session type no session has.

        Most likely a typo in the config: its channel would never get a post.
        """
        if self._checked_kinds:
            return
        days = (self.program_connector.sessions_by_day or {}).values()
        sessions = [session for day in days for session in day]
        if not sessions:
            return
        self._checked_kinds = True
        kinds = {s.kind.code for session in sessions for s in (session, *session.sprints)}
        for kind in self.config.kind_channel_names:
            if kind not in kinds:
                _logger.warning(f"No session in the program has the type {kind}")

    def _find_channel(self, name: str, guild: object = None) -> TextChannel | None:
        """Return the channel of this name, if there is one, on this server if one is given.

        A category, forum or voice channel can have the same name: a text channel of
        that name comes first, whatever order Discord lists them in.
        """
        named = [
            channel
            for channel in self.bot.get_all_channels()
            if _same_channel_name(name, channel)
            and (guild is None or getattr(channel, "guild", guild) == guild)
        ]
        return next((c for c in named if _is_text_channel(c)), named[0] if named else None)

    def _get_kind_channel(self, kind: str, guild: object = None) -> TextChannel | None:
        """Return the channel that announces sessions of this type, if it has one."""
        name = self.config.kind_channel_names.get(kind)
        if name is None:
            return None
        channel = self._find_channel(name, guild)
        if channel is None:
            _logger.warning(
                f"Channel #{_clean_name(name)} for {kind} sessions not found, "
                "they post in their rooms' channels"
            )
        return channel

    async def _send_to_main_channel(self, **message: str | Embed) -> None:
        """Post in the main notification channel.

        A missing channel, or one that turns the post down, is logged and does not stop
        the notifier: the room and type channels still get their posts. A lost connection
        is left to the task loop, which tries again with a growing delay, so the session
        is announced if it has not started by then. That is safe here, before the session
        is marked as announced.
        """
        name = _clean_name(self.config.main_notification_channel_name)
        channel = self._find_channel(name)
        if channel is None:
            _logger.warning(f"Main notification channel #{name} not found")
            return
        if not hasattr(channel, "send"):
            _logger.warning(f"Main notification channel #{name} takes no messages")
            return
        try:
            await channel.send(**message)
        except HTTPException as e:
            _logger.warning(f"Could not post in the main notification channel #{name}: {e}")

    async def _send_to_kind_channel(
        self,
        session: Session,
        embed: Embed,
        sprint_channels: list[TextChannel | None],
        when: str,
    ) -> bool:
        """Post a session in the channel of its type and return whether it is announced there.

        Whatever goes wrong, the answer is False, so that the session is announced in
        its room's channel. So it is for a channel that already has a sprint's own post,
        for one that is the session's own room's channel, and for a sprint alone in its
        slot: the room's post covers it.

        The channel is looked up by name on the server of the session's room, so that a
        bot on several servers does not post in a channel of that name on another one.
        """
        kind = session.kind.code
        # a sprint alone in its slot is its own post: it stays in its own room's channel
        lone_sprint = kind == _SPRINT_KIND_CODE and not session.sprints
        if kind not in self.config.kind_channel_names or lone_sprint:
            return False
        room = session.room
        room_channel = self.bot.get_channel(room.channel_id) if room and room.channel_id else None
        channel = self._get_kind_channel(kind, getattr(room_channel, "guild", None))
        if channel is None or channel in sprint_channels or channel == room_channel:
            return False
        where = f"#{channel.name} for {kind} sessions"
        fallback = "posting in the room's channel"
        # without embed_links Discord takes the post and drops the session's details
        not_text = "it is not a text channel"
        problem = _safe_posting_problem(channel) if _is_text_channel(channel) else not_text
        if problem:
            _logger.warning(f"Channel {where}: {problem}, {fallback}")
            return False
        try:
            await channel.send(content=f"# {session.kind.name} starting {when}:", embed=embed)
        except HTTPException as e:
            _logger.warning(f"Could not post in {where}, {fallback}: {e}")
            return False
        except Exception:
            # such as a lost connection: the session is marked as announced by now
            _logger.exception(f"Could not post in {where}, {fallback}")
            return False
        return True

    async def _send_sprint(self, sprint: Session, when: str) -> TextChannel | None:
        """Post a sprint in its own room's channel and return that channel.

        ``when`` is that of the sprint's slot, so that all its sprints say the same.
        """
        if sprint.room is None:
            return None
        channel = self._get_room_channel(sprint.room)
        if channel is not None:
            embed = session_to_embed.create_session_embed(sprint, self._session_url(sprint))
            await self._send(channel, sprint.room, f"# Starting {when} @ {sprint.room.name}", embed)
        return channel

    async def _send(self, channel: TextChannel, room: Room, content: str, embed: Embed) -> None:
        """Post in a room's channel.

        A channel the bot cannot post in is skipped with a warning, so that it does
        not stop the notifications for the other channels.
        """
        if not hasattr(channel, "send"):
            _logger.warning(
                f"Discord channel {room.discord_id} for room {room.name!r} takes no messages"
            )
            return
        where = f"Discord channel {room.discord_id} for room {room.name!r}"
        try:
            await channel.send(content=content, embed=embed)
        except HTTPException as e:
            _logger.warning(f"Could not post in {where}: {e}")
        except Exception:
            # such as a lost connection: the other channels and sessions still get their posts
            _logger.exception(f"Could not post in {where}")

    async def purge_all_room_channels(self) -> None:
        _logger.info("Purging all room channels...")
        if self.program_connector.sessions_by_day is None:
            await self.program_connector.fetch_schedule()
        channels = [self._get_room_channel(room) for room in self.program_connector.get_rooms()]
        # the channels of session types as well, so that test posts do not pile up there.
        # They are found by name: with the bot on several servers that could be the
        # channel of another server, so they are left alone then.
        kinds = self.config.kind_channel_names
        if kinds and len(self.bot.guilds) > 1:
            _logger.warning("The bot is on several servers, not purging the session type channels")
        else:
            # not the chat of a voice channel that has the name of a type's channel
            kind_channels = [self._get_kind_channel(kind) for kind in kinds]
            channels += [channel for channel in kind_channels if _is_text_channel(channel)]
        for channel in channels:
            # a room's channel can be a voice channel: its chat gets posts and is cleared
            if channel is None or not hasattr(channel, "purge"):
                continue
            try:
                await channel.purge()
            except HTTPException as e:
                # such as missing Manage Messages: the dry run goes on without the clean-up
                _logger.warning(f"Could not purge #{channel.name}: {e}")
        _logger.info("Purged all room channels.")

    def _get_room_channel(self, room: Room) -> TextChannel | None:
        if not room.discord_id:
            _logger.warning(f"No Discord channel id set for room {room.name!r}")
            return None

        channel_id = room.channel_id
        if channel_id is None:
            _logger.warning(
                f"Discord id {room.discord_id!r} for room {room.name!r} is not a channel id"
            )
            return None

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            _logger.warning(f"Discord channel {room.discord_id} for room {room.name!r} not found")
        return channel

    def _session_url(self, session: Session) -> str | None:
        if self.config.session_url is None:
            return None
        return self.config.session_url.format(slug=session.slug)
