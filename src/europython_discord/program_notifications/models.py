from __future__ import annotations

from datetime import timedelta

from pydantic import AwareDatetime, BaseModel

_MAX_DISCORD_ID = 2**64


class Program(BaseModel):
    """Response of the PyLadiesCon portal's sessions endpoint."""

    sessions: list[Session]


class Kind(BaseModel):
    """Session type, such as a talk or a break."""

    code: str
    name: str


class Room(BaseModel):
    """Room of a slot, with the Discord channel the bot posts in."""

    name: str
    url: str | None = None
    discord_id: str | None = None

    @property
    def channel_id(self) -> int | None:
        """The id of the room's Discord channel, or None when ``discord_id`` cannot be one.

        Discord ids are positive numbers of at most 64 bits.
        """
        if not self.discord_id:
            return None
        try:
            channel_id = int(self.discord_id)
        except ValueError:
            return None
        return channel_id if 0 < channel_id < _MAX_DISCORD_ID else None


class Slot(BaseModel):
    """Where and when a session is on the schedule. No room means all rooms."""

    start: AwareDatetime
    end: AwareDatetime
    room: Room | None


class Presenter(BaseModel):
    """Presenter of a Session."""

    name: str
    role: str
    headshot_url: str | None = None


class Session(BaseModel):
    """Session in the PyLadiesCon schedule."""

    slug: str
    title: str
    kind: Kind
    is_content: bool
    level: str | None
    duration_minutes: int | None
    summary_md: str = ""
    youtube_url: str | None = None
    slot: Slot
    presenters: list[Presenter]
    # Not from the portal: the sprints a combined sprint session stands for
    sprints: list[Session] = []

    @property
    def start(self) -> AwareDatetime:
        return self.slot.start

    @property
    def room(self) -> Room | None:
        return self.slot.room

    @property
    def livestream_url(self) -> str | None:
        """The session's YouTube stream, or None when the portal has none for it."""
        return (self.youtube_url or "").strip() or None

    @property
    def duration(self) -> int:
        """Duration in minutes, from the slot when the session has none of its own."""
        if self.duration_minutes is not None:
            return self.duration_minutes
        return (self.slot.end - self.slot.start) // timedelta(minutes=1)

    @property
    def key(self) -> tuple[str, AwareDatetime]:
        """Identifies a session's slot, unchanged by edits to its other fields."""
        return (self.slug, self.start)
