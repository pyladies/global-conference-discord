from __future__ import annotations

import ast
import asyncio
import logging
import os
import re
import textwrap
from collections.abc import Iterable

import discord
from discord import Client, Forbidden, Interaction, Role
from discord.ext import commands, tasks
from discord.utils import get as discord_get

from europython_discord.registration.config import RegistrationConfig
from europython_discord.registration.pretix_connector import PretixConnector
from europython_discord.registration.registration_logger import RegistrationLogger
from europython_discord.registration.ticket import Ticket

_logger = logging.getLogger(__name__)

# Discord's colon-syntax `:point_left:` does not work in button labels, so we use `\N{...}` here
REGISTRATION_BUTTON_LABEL = "Register here \N{WHITE LEFT POINTING BACKHAND INDEX}"
# How the form, and the notice that replaces it, start in any year: the bot finds its own
# message in the form channel by this
WELCOME_MESSAGE_START = "## Welcome to PyLadiesCon"
WELCOME_MESSAGE_TITLE = f"{WELCOME_MESSAGE_START} 2026 on Discord! :tada::snake:"
# Fixed id of the button, so that Discord routes a click to the bot after a restart too
REGISTRATION_BUTTON_ID = "registration:register"

# A successful registration in the registration log channel, as written by
# `RegistrationForm.log_registration_to_channel`. The name and the order are the `repr()`
# of what the user typed, so no input can make another message look like one of these.
_QUOTED = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""
REGISTERED_LOG_ENTRY = re.compile(
    r"\S+ \*\*<@!?\d+> REGISTERED\*\*\n"
    rf"name=(?P<name>{_QUOTED}) order=(?P<order>{_QUOTED}) roles=\["
)


def _channel_mention(channels: Iterable[discord.abc.GuildChannel], name: str) -> str:
    """Get the link to a channel, or its plain name if there is no such channel."""
    channel = discord_get(channels, name=name)
    if channel is None:
        _logger.error("Channel %r not found", name)
        return f"#{name}"
    return channel.mention


def _can_read_history(channel: discord.TextChannel) -> bool:
    """Whether the bot can read the earlier messages of a channel.

    Without the permission Discord answers with no messages, not with an error: the channel
    would look empty.
    """
    return channel.permissions_for(channel.guild.me).read_message_history


class RegistrationForm(discord.ui.Modal, title="PyLadiesCon 2026 Registration"):
    def __init__(
        self,
        config: RegistrationConfig,
        pretix_connector: PretixConnector,
        registration_logger: RegistrationLogger,
    ) -> None:
        super().__init__()
        self.config = config
        self.pretix_connector = pretix_connector
        self.registration_logger = registration_logger

    order_field = discord.ui.TextInput(
        label="Order ID (As in your ticket)",
        required=True,
        min_length=5,
        max_length=9,
        placeholder="Like '#XXXXX-X' or 'XXXXX'",
    )

    name_field = discord.ui.TextInput(
        label="Name (As in your ticket)",
        required=True,
        min_length=1,
        max_length=50,
        style=discord.TextStyle.short,
        placeholder="Like 'Jane Doe'",
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        """Assign nickname and roles to the user and send a confirmation message."""
        name = self.name_field.value
        order = self.order_field.value

        # Discord waits three seconds for an answer, the nickname and the roles can take
        # longer: the user sees that the bot is at it, and gets the answer as a follow-up
        await interaction.response.defer(ephemeral=True, thinking=True)

        _logger.info(f"Registration attempt: {order=}, {name=}")
        tickets = self.pretix_connector.get_tickets(order=order, name=name)

        if not tickets:
            await self.log_error_to_user(
                interaction,
                (
                    "We cannot find your ticket. Please double check your input and try again.\n\n"
                    "If you just bought your ticket, please try again in a few minutes."
                ),
            )
            await self.log_error_to_channel(interaction, f"No ticket found: {order=}, {name=}")
            _logger.info(f"No ticket found: {order=}, {name=}")
            return

        if any(self.registration_logger.is_registered(ticket) for ticket in tickets):
            await self.log_error_to_user(interaction, "You have already registered.")
            await self.log_error_to_channel(interaction, f"Already registered: {order=}, {name=}")
            _logger.info(f"Already registered: {tickets}")
            return

        role_names = set()
        for ticket in tickets:
            if ticket.type in self.config.item_to_roles:
                role_names.update(self.config.item_to_roles[ticket.type])
            if ticket.variation in self.config.variation_to_roles:
                role_names.update(self.config.variation_to_roles[ticket.variation])

        if not role_names:
            await self.log_error_to_user(
                interaction,
                "No such conference ticket found. Did you use another ticket (e.g. Social Event)?",
            )
            await self.log_error_to_channel(interaction, f"Tickets without roles: {tickets}")
            _logger.info(f"Tickets without role assignments: {tickets}")
            return

        # the tickets of one order and name have the same key
        if not self.registration_logger.reserve(tickets[0]):
            await self.log_error_to_user(
                interaction,
                "A registration with this ticket is under way. Please try again in a moment.",
            )
            await self.log_error_to_channel(
                interaction, f"Registration already under way: {order=}, {name=}"
            )
            _logger.info(f"Registration already under way: {tickets}")
            return
        try:
            await self._register(interaction, tickets, role_names, name=name, order=order)
        finally:
            self.registration_logger.release(tickets[0])

    async def _register(
        self,
        interaction: discord.Interaction,
        tickets: list[Ticket],
        role_names: set[str],
        *,
        name: str,
        order: str,
    ) -> None:
        nickname = tickets[0].name[:32]  # Limit to the max length
        _logger.info("Assigning nickname %r", nickname)
        await interaction.user.edit(nick=nickname)

        roles = [discord_get(interaction.guild.roles, name=role_name) for role_name in role_names]
        if any(role is None for role in roles):
            await self.log_error_to_user(interaction, "Internal error, please contact us.")
            await self.log_error_to_channel(interaction, f"Found invalid role in {role_names}")
            _logger.error("At least one of the role names %s is invalid", role_names)
            return

        _logger.info("Assigning %r role_names=%r", name, role_names)
        await interaction.user.add_roles(*roles)

        # the roles are assigned: whatever fails from here on, the ticket is registered
        await self.registration_logger.mark_as_registered(tickets[0])
        try:
            await self.log_registration_to_channel(interaction, name=name, order=order, roles=roles)
        except Exception:
            _logger.exception(
                "Could not write the registration of %s (order=%r, name=%r) to the registration "
                "log channel: the ticket can be registered again after a restart",
                interaction.user,
                order,
                name,
            )
        try:
            await self.log_registration_to_user(interaction, name=nickname)
        except Exception:
            # the user is registered: "Something went wrong" would be the wrong answer
            _logger.exception("Could not tell %s that the registration is done", interaction.user)
        _logger.info(f"Registration successful: {order=}, {name=}")

    async def on_error(self, interaction: Interaction, error: Exception) -> None:
        user_is_admin = any(role.name == "Admin" for role in interaction.user.roles)
        if isinstance(error, Forbidden) and user_is_admin:
            _logger.exception("An error occurred (user is admin)")
            await self.log_error_to_user(interaction, "Admins cannot be registered via the bot.")
            await self.log_error_to_channel(
                interaction,
                f"Cannot register admins ({error.__class__.__name__}: {error})",
            )

        else:
            _logger.exception("An error occurred!")
            await self.log_error_to_user(interaction, "Something went wrong.")
            await self.log_error_to_channel(interaction, f"{error.__class__.__name__}: {error}")

    @staticmethod
    async def _answer(interaction: Interaction, message: str) -> None:
        """Answer the user: as a follow-up once the interaction has got its first answer."""
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    async def log_registration_to_user(self, interaction: Interaction, *, name: str) -> None:
        await self._answer(
            interaction,
            f"Thank you {name}, you are now registered!\n\n"
            f"Also, your nickname was changed to the name you used to register your ticket. ",
        )

    async def log_registration_to_channel(
        self, interaction: Interaction, *, name: str, order: str, roles: list[Role]
    ) -> None:
        channel = discord_get(
            interaction.client.get_all_channels(), name=self.config.registration_log_channel_name
        )
        message_lines = [
            f":white_check_mark: **{interaction.user.mention} REGISTERED**",
            f"{name=} {order=} roles={[role.name for role in roles]}",
        ]
        await channel.send(content="\n".join(message_lines))

    async def log_error_to_user(self, interaction: Interaction, message: str) -> None:
        help_channel = _channel_mention(
            interaction.guild.channels, self.config.registration_help_channel_name
        )
        await self._answer(
            interaction, f"{message} If you need help, please contact us in {help_channel}."
        )

    async def log_error_to_channel(self, interaction: Interaction, message: str) -> None:
        channel = discord_get(
            interaction.client.get_all_channels(), name=self.config.registration_log_channel_name
        )
        await channel.send(content=f":x: **{interaction.user.mention} ERROR**\n{message}")


class RegistrationView(discord.ui.View):
    """Persistent view attached to the message in the registration form channel."""

    def __init__(self, cog: RegistrationCog) -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label=REGISTRATION_BUTTON_LABEL,
        style=discord.ButtonStyle.green,
        custom_id=REGISTRATION_BUTTON_ID,
    )
    async def register(self, interaction: Interaction, _button: discord.ui.Button) -> None:
        if not self.cog.form_open:
            # the tickets that are already registered are not known yet
            await interaction.response.send_message(
                "The registration bot is starting. Please try again in a minute.", ephemeral=True
            )
            return
        await interaction.response.send_modal(
            RegistrationForm(
                config=self.cog.config,
                pretix_connector=self.cog.pretix_connector,
                registration_logger=self.cog.registration_logger,
            )
        )


class RegistrationCog(commands.Cog):
    def __init__(self, bot: Client, config: RegistrationConfig) -> None:
        self.bot = bot
        self.config = config

        self.pretix_connector = PretixConnector(
            url=self.config.pretix_base_url,
            token=os.environ["PRETIX_TOKEN"],
            cache_file=self.config.pretix_cache_file,
        )
        self.registration_logger = RegistrationLogger(self.config.registered_cache_file)
        # whether all the registered tickets have been read back from the registration log
        # channel, if not the periodic update tries again
        self._restore_complete = False
        self._restore_lock = asyncio.Lock()
        self._ready_lock = asyncio.Lock()
        # an on_ready that waited for the lock must not put the form back after the unload
        self._unloaded = False
        # whether the form is in the form channel, if not the periodic update tries again
        self._form_shown = False
        _logger.info("Cog 'Registration' has been initialized")

    @property
    def form_open(self) -> bool:
        """Whether the button opens the form.

        Not before the tickets are fetched from Pretix, without them every ticket is
        unknown, and not before the registered tickets are read back, without them a ticket
        can be registered a second time.
        """
        return self._restore_complete and self.pretix_connector.has_data

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Post the form and get what its button needs to open it, also after reconnecting.

        The form comes first, in place of the offline notice: its button asks to try again
        in a minute until the registered tickets are read back and the tickets are fetched
        from Pretix, which can take a while.
        """
        # one at a time, so that a second on_ready finds the form of the first instead of
        # posting another, and the unload only waits for the form to be posted
        async with self._ready_lock:
            if self._unloaded:
                return
            await self._post_form()
        try:
            await self._restore_registered_tickets()
        except Exception:
            _logger.exception(
                "Could not restore the registered tickets, the periodic update tries again"
            )
        try:
            await self.pretix_connector.fetch_pretix_data()
        except Exception:
            _logger.exception("Could not fetch the pretix data, the periodic update tries again")

    async def _post_form(self) -> None:
        """Show the form in the form channel; if that fails the periodic update tries again."""
        self._form_shown = False
        help_channel = _channel_mention(
            self.bot.get_all_channels(), self.config.registration_help_channel_name
        )
        welcome_message = textwrap.dedent(
            f"""
            {WELCOME_MESSAGE_TITLE}\n
            Follow these steps to complete your registration:

            :one: Click on the green "{REGISTRATION_BUTTON_LABEL}" button below.

            :two: Fill in your Order ID and the name on your ticket. You can find them
            * Printed on your ticket
            * In the email "[PyLadiesCon 2026] Your order: XXXXX" from support@pretix.eu

            :three: Click "Submit".

            These steps will assign the correct server permissions and set your server nickname.

            Experiencing trouble? Please contact us
            * In the {help_channel} channel

            Enjoy our PyLadiesCon 2026 Community Server! :snake::computer::tada:
            """
        )

        try:
            # without the blank lines around it: the form is found again by how it starts
            self._form_shown = await self._show_in_form_channel(
                welcome_message.strip(), RegistrationView(self)
            )
        except Exception:
            # such as a lost connection: the channel would stay on the offline notice
            _logger.exception(
                "Could not show the registration form, the periodic update tries again"
            )

    async def _restore_registered_tickets(self) -> None:
        """Read the registered tickets back from the registration log channel.

        The log file does not survive a restart where the file system is ephemeral, the
        messages of the channel do. The form stays closed until the whole channel is read:
        if that fails, the periodic update tries again.
        """
        async with self._restore_lock:
            if self._restore_complete:
                return
            channel = discord_get(
                self.bot.get_all_channels(), name=self.config.registration_log_channel_name
            )
            if channel is None:
                _logger.error(
                    "Registration log channel %r not found, the form stays closed",
                    self.config.registration_log_channel_name,
                )
                return
            if not _can_read_history(channel):
                _logger.error(
                    "The bot needs the Read Message History permission in #%s to know the "
                    "registered tickets, the form stays closed",
                    channel.name,
                )
                return

            entries = 0
            try:
                async for message in channel.history(limit=None):
                    match = REGISTERED_LOG_ENTRY.match(message.content)
                    if match is None:
                        continue
                    # also the entries of the bot before its token moved to another
                    # application: of any bot account. Not those of a person or a webhook,
                    # which anyone who can post in the channel could have written.
                    if not message.author.bot or message.webhook_id is not None:
                        continue
                    try:
                        name = ast.literal_eval(match["name"])
                        order = ast.literal_eval(match["order"])
                    except (ValueError, SyntaxError):
                        _logger.warning("Could not read the registration of %s", message.jump_url)
                        continue
                    self.registration_logger.restore(
                        self.pretix_connector.candidate_keys(order=order, name=name)
                    )
                    entries += 1
            except Exception:
                # such as a lost connection or no permission to read the history
                _logger.exception(
                    "Could not read all the registered tickets from #%s (%d read), the form "
                    "stays closed until the periodic update has read them",
                    channel.name,
                    entries,
                )
                return
            _logger.info("Restored %d registrations from #%s", entries, channel.name)
            self._restore_complete = True

    def _form_channel(self) -> discord.TextChannel | None:
        channel = discord_get(
            self.bot.get_all_channels(), name=self.config.registration_form_channel_name
        )
        if channel is None:
            _logger.error(
                "Registration form channel %r not found", self.config.registration_form_channel_name
            )
        return channel

    async def _show_in_form_channel(self, content: str, view: discord.ui.View | None) -> bool:
        """Make the bot's message in the form channel say this, and post it if there is none.

        Return whether it is there now: not without the channel, or the permission to find
        the message that is there already.

        Editing keeps the message in place: nobody is notified. The forms of the bot, and
        the notices that replaced them, are found by how they start, which is the same in
        any year. The newest one is edited, and an older one is deleted: its button would
        still open the form. The messages of others are left alone, and so is an answer of
        the bot to a command.
        """
        channel = self._form_channel()
        if channel is None:
            return False
        if not _can_read_history(channel):
            # the channel would look empty, and get another form on every start
            _logger.error(
                "The bot needs the Read Message History permission in #%s to find its form, "
                "the form is not posted",
                channel.name,
            )
            return False
        messages = []
        async for message in channel.history(limit=None):  # newest first
            if not message.content.startswith(WELCOME_MESSAGE_START):
                continue
            if message.author == self.bot.user:
                messages.append(message)
            elif message.author.bot:
                # such as the form of the bot before its token moved to another application
                _logger.warning(
                    "The form %s of another bot is left in #%s, its button does not work: "
                    "delete it by hand",
                    message.jump_url,
                    channel.name,
                )
        if not messages:
            await channel.send(content, view=view)
            return True
        await messages[0].edit(content=content, view=view)
        for message in messages[1:]:
            try:
                await message.delete()
            except discord.HTTPException:  # noqa: PERF203 (the other forms are still deleted)
                _logger.exception("Could not delete the older form %s", message.jump_url)
        return True

    async def cog_load(self) -> None:
        """Register the form's button and start the periodic pretix update."""
        # Makes the button of the form message keep working after a restart
        self.bot.add_view(RegistrationView(self))
        self._unloaded = False
        _logger.info("Scheduling periodic pretix update task.")
        self.fetch_pretix_updates.start()

    async def cog_unload(self) -> None:
        """Stop the periodic pretix update and turn the form into an offline notice."""
        _logger.info("Canceling periodic pretix update task.")
        self.fetch_pretix_updates.cancel()

        _logger.info("Replacing registration form with 'currently offline' message")
        offline_message = (
            f"{WELCOME_MESSAGE_TITLE}\n"
            "The registration bot is currently offline. "
            "We apologize for the inconvenience and are working hard to fix the issue."
        )
        self._unloaded = True
        # after an on_ready that is under way, which would put the form back
        async with self._ready_lock:
            await self._show_in_form_channel(offline_message, None)

    @tasks.loop(minutes=1)
    async def fetch_pretix_updates(self) -> None:
        _logger.info("Starting the periodic pretix update...")
        try:
            await self.pretix_connector.fetch_pretix_data()
            _logger.info("Finished the periodic pretix update.")
        except Exception:
            _logger.exception("Periodic pretix update failed")
        if not self.bot.is_ready():
            return
        # an error that gets out of here would end the periodic update for good
        try:
            if not self._form_shown:
                # the form could not be shown when the bot got ready; not while an on_ready
                # is doing that
                async with self._ready_lock:
                    if not self._form_shown and not self._unloaded:
                        await self._post_form()
        except Exception:
            _logger.exception("Could not show the registration form, the next update tries again")
        try:
            if not self._restore_complete:
                # neither could the registration log channel be read
                await self._restore_registered_tickets()
        except Exception:
            _logger.exception(
                "Could not restore the registered tickets, the next update tries again"
            )
