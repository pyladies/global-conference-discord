from __future__ import annotations

import sys
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, field_validator

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


class Workshop(BaseModel, frozen=True):
    id: str
    title: str
    presenters: list[str]
    date: AwareDatetime
    url: str
    # Name of the stage channel; also used as the name of the role given to the registered users
    channel: str | None = None

    @field_validator("title")
    @classmethod
    def title_fits_select_option(cls, title: str) -> str:
        # Discord limits the label of a select menu option to 100 characters
        max_length = 100
        if len(title) > max_length:
            raise ValueError(f"Title is longer than {max_length} characters: {title!r}")
        return title

    @property
    def timestamp(self) -> int:
        return int(self.date.timestamp())

    @property
    def local_time(self) -> str:
        """Discord renders this in the timezone of each viewer."""
        return f"<t:{self.timestamp}:f>"

    @property
    def presenters_text(self) -> str:
        return ", ".join(self.presenters)


class _WorkshopsFile(BaseModel):
    workshop: list[Workshop]


def load_workshops(path: Path) -> list[Workshop]:
    """Load the workshops from the TOML file, in chronological order."""
    workshops = _WorkshopsFile(**tomllib.loads(path.read_text(encoding="utf-8"))).workshop
    if len({t.id for t in workshops}) != len(workshops):
        raise ValueError(f"Duplicated workshop ids in '{path}'")
    return sorted(workshops, key=lambda t: t.date)
