import asyncio
import logging
from collections.abc import Iterable
from pathlib import Path

import aiofiles

from europython_discord.registration.ticket import Ticket

_logger = logging.getLogger(__name__)


class RegistrationLogger:
    def __init__(self, log_file: Path) -> None:
        """Track tickets which are registered via the Discord bot."""
        self._log_file: Path = log_file
        self._registered_ticket_keys: set[str] = set()
        # tickets of the registrations that are under way
        self._reserved_ticket_keys: set[str] = set()

        self._registration_lock = asyncio.Lock()

        # load previously registered tickets
        if log_file.exists():
            ticket_keys = log_file.read_text().splitlines()
            self._registered_ticket_keys.update(ticket_keys)
            _logger.info(f"Loaded {len(ticket_keys)} previously registered tickets")
        else:
            _logger.info("File not found, starting with a fresh registration log (%s)", log_file)

    def is_registered(self, ticket: Ticket) -> bool:
        """Check if a ticket is already registered."""
        return ticket.key in self._registered_ticket_keys

    def reserve(self, ticket: Ticket) -> bool:
        """Claim a ticket for a registration that is under way.

        Return False if the ticket is registered or claimed already: between the check of a
        ticket and its registration the roles are assigned, which takes long enough for a
        second account to submit the same ticket.
        """
        if self.is_registered(ticket) or ticket.key in self._reserved_ticket_keys:
            return False
        self._reserved_ticket_keys.add(ticket.key)
        return True

    def release(self, ticket: Ticket) -> None:
        """Give up the claim on a ticket, once its registration is done or has failed."""
        self._reserved_ticket_keys.discard(ticket.key)

    def restore(self, ticket_keys: Iterable[str]) -> None:
        """Mark tickets as registered that are known from elsewhere than the log file."""
        self._registered_ticket_keys.update(ticket_keys)

    async def mark_as_registered(self, ticket: Ticket) -> None:
        """Mark a ticket as registered. Raise ValueError if it was registered before."""
        async with self._registration_lock:
            _logger.info(f"Marking ticket as registered: {ticket}")

            if self.is_registered(ticket):
                raise ValueError(f"Ticket {ticket} is already registered")

            self._registered_ticket_keys.add(ticket.key)

            try:
                async with aiofiles.open(self._log_file, mode="a") as fp:
                    await fp.write(f"{ticket.key}\n")
            except OSError:
                # the ticket is registered all the same, until the bot restarts
                _logger.exception("Could not write %s to %s", ticket.key, self._log_file)
