from __future__ import annotations

import contextlib
import io
import logging
import re

import discord
from discord.ext import commands, tasks
from discord.utils import get as discord_get

from europython_discord.workshops.config import WorkshopsConfig
from europython_discord.workshops.workshop import Workshop, load_workshops

_logger = logging.getLogger(__name__)

MANAGE_BUTTON_ID = "workshops:manage"
EXPORT_ALL_ID = "__all__"
# Roles that must not see the workshop channels, besides @everyone
HIDDEN_FROM_ROLE_NAMES = ("Participant", "Participants")
EMBED_COLOR = 0xB42A34
WARNING_COLOR = 0xF1C40F
EMBED_DESCRIPTION_LIMIT = 4000  # Discord's hard limit is 4096
PANEL_TITLE = "Workshops registration"
FOOTER_ID_PREFIX = "ID: "
USER_LINE = re.compile(r"^- (?P<name>.*) \(`(?P<id>\d+)`\)$", re.MULTILINE)
WARNING_TITLE = "⚠️ DO NOT EDIT OR DELETE THE MESSAGES IN THIS CHANNEL ⚠️"
WARNING_TEXT = (
    "🛑 The bot **stores the workshops registrations in these messages**.\n"
    "🗑️ Deleting or editing them **permanently removes people's registrations**.\n"
    "🔄 They are rebuilt automatically each time the bot restarts.\n"
    "👀 Please only read them.\n"
    "📋 Use the buttons to download the list of registered usernames."
)
END_WARNING_TEXT = (
    "🛑 Please **do not edit or delete any message in this channel**: the bot stores the "
    "workshops registrations in them.\n"
    "⬆️ Scroll up to the first message of the channel to read more about this."
)


class RegistrationStore:
    """In-memory registrations.

    Nothing is written to disk: the report channel is the persistent storage (each
    registered user is listed there as ``username (`user id`)``), and it is read
    back when the bot starts, see ``WorkshopsCog._restore_registrations``.
    """

    def __init__(self) -> None:
        # workshop id -> {user id (str) -> username}
        self.registrations: dict[str, dict[str, str]] = {}

    def registered_ids(self, user_id: int) -> set[str]:
        return {tid for tid, users in self.registrations.items() if str(user_id) in users}

    def set_user_registrations(self, user: discord.abc.User, workshop_ids: set[str]) -> None:
        for tid in {*self.registrations, *workshop_ids}:
            users = self.registrations.setdefault(tid, {})
            if tid in workshop_ids:
                users[str(user.id)] = user.name
            else:
                users.pop(str(user.id), None)


def build_workshops_embed(
    workshops: list[Workshop], registered: set[str], guild: discord.Guild | None = None
) -> discord.Embed:
    embed = discord.Embed(
        title="Workshops",
        description=(
            "Pick the workshops you want to attend in the menu below. "
            "Deselect a workshop to unregister.\n"
            "🕒 Times are displayed in **your local timezone**."
        ),
        color=EMBED_COLOR,
    )
    for t in workshops:
        mark = "✅" if t.id in registered else ""
        links = f"[Details]({t.url})"
        if t.id in registered and t.channel and guild is not None:
            channel = discord_get(guild.stage_channels, name=t.channel)
            if channel is not None:
                links += f"   |   Join {channel.mention}"
        name = f"{mark} {t.title} (by {t.presenters_text})"
        embed.add_field(
            name=name[:256],  # Discord's limit for the name of a field
            # the zero-width space keeps the empty line that separates the workshops
            value=f"{t.local_time}\n{links}\n\u200b",
            inline=False,
        )
    return embed


class WorkshopSelect(discord.ui.Select):
    def __init__(self, cog: WorkshopsCog, registered: set[str]) -> None:
        options = [
            discord.SelectOption(
                label=t.title[:100],
                value=t.id,
                description=t.presenters_text[:100],
                default=t.id in registered,
            )
            for t in cog.workshops
        ]
        super().__init__(
            placeholder="Select the workshops you want to attend",
            min_values=0,
            max_values=len(options),
            options=options,
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = set(self.values)
        previous = self.cog.store.registered_ids(interaction.user.id)
        _logger.info(
            "%s changes the registrations: %s -> %s",
            interaction.user,
            sorted(previous),
            sorted(selected),
        )
        self.cog.store.set_user_registrations(interaction.user, selected)
        self.cog.report_dirty = True
        view: ManageView = self.view
        view.interaction = interaction
        view.show(selected)
        await interaction.response.edit_message(
            embed=build_workshops_embed(self.cog.workshops, selected, interaction.guild), view=view
        )
        _logger.debug("Answered the interaction of %s", interaction.user)
        await self.cog.update_member_roles(interaction.user, previous, selected)
        _logger.debug("Updated the roles of %s", interaction.user)


class ManageView(discord.ui.View):
    """Ephemeral view, one per user: the select menu with their current registrations."""

    # Shorter than the 15 minutes Discord keeps an interaction token valid, so the
    # message can still be edited when the view times out
    TIMEOUT = 14 * 60

    def __init__(self, cog: WorkshopsCog, registered: set[str]) -> None:
        super().__init__(timeout=self.TIMEOUT)
        self.cog = cog
        # The latest interaction on this message, used to edit it on timeout
        self.interaction: discord.Interaction | None = None
        self.show(registered)

    def show(self, registered: set[str]) -> None:
        self.clear_items()
        self.add_item(WorkshopSelect(self.cog, registered))

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, _item: discord.ui.Item
    ) -> None:
        _logger.error("Error in the workshops menu of %s", interaction.user, exc_info=error)

    async def on_timeout(self) -> None:
        if self.interaction is None:
            return
        embed = discord.Embed(
            title="This menu has expired",
            description="Click **Manage my workshops** again to see or change your registrations.",
            color=EMBED_COLOR,
        )
        try:
            await self.interaction.edit_original_response(embed=embed, view=None)
        except discord.HTTPException:
            _logger.debug("Could not replace the expired workshops menu")


class ExportButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"workshops:export:(?P<workshop_id>.+)",
):
    """Button of the report messages that sends the registered usernames as a text file.

    The workshop id is stored in the ``custom_id``, so the button keeps working after a
    restart without having to remember the messages it is attached to.
    """

    def __init__(self, cog: WorkshopsCog, workshop_id: str) -> None:
        self.cog = cog
        self.workshop_id = workshop_id
        label = "Download all registrations" if workshop_id == EXPORT_ALL_ID else "Download names"
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji="📋",
                style=discord.ButtonStyle.secondary,
                custom_id=f"workshops:export:{workshop_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        _item: discord.ui.Button,
        match: re.Match[str],
    ) -> ExportButton:
        cog = interaction.client.get_cog("WorkshopsCog")
        return cls(cog, match["workshop_id"])

    async def callback(self, interaction: discord.Interaction) -> None:
        text = self.cog.export_text(None if self.workshop_id == EXPORT_ALL_ID else self.workshop_id)
        if text is None:
            await interaction.response.send_message("Unknown workshop.", ephemeral=True)
            return
        filename = (
            "workshops.txt" if self.workshop_id == EXPORT_ALL_ID else f"{self.workshop_id}.txt"
        )
        await interaction.response.send_message(
            file=discord.File(io.BytesIO(text.encode()), filename=filename), ephemeral=True
        )


def export_view(cog: WorkshopsCog, workshop_id: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ExportButton(cog, workshop_id))
    return view


class PanelView(discord.ui.View):
    """Persistent view attached to the message in the registration channel."""

    def __init__(self, cog: WorkshopsCog) -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Manage my workshops",
        emoji="🎟️",
        style=discord.ButtonStyle.primary,
        custom_id=MANAGE_BUTTON_ID,
    )
    async def manage(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        registered = self.cog.store.registered_ids(interaction.user.id)
        view = ManageView(self.cog, registered)
        view.interaction = interaction
        await interaction.response.send_message(
            embed=build_workshops_embed(self.cog.workshops, registered, interaction.guild),
            view=view,
            ephemeral=True,
        )


class WorkshopsCog(commands.Cog):
    def __init__(self, bot: commands.Bot, config: WorkshopsConfig) -> None:
        self.bot: commands.Bot = bot
        self.config = config
        self.workshops = load_workshops(config.workshops_file)
        self.store = RegistrationStore()
        self.report_dirty = True
        self.report_message_ids: dict[str, int] = {}
        self._started = False
        _logger.info(
            "Cog 'WorkshopsCog' has been initialized with %d workshops", len(self.workshops)
        )

    async def cog_load(self) -> None:
        # Makes the button of the panel message keep working after a restart
        self.bot.add_view(PanelView(self))
        # Makes the "download" buttons of the report messages keep working after a restart
        self.bot.add_dynamic_items(ExportButton)

    async def cog_unload(self) -> None:
        self.refresh_report.cancel()

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Log every click on a component, to tell apart "never reached the bot" from "failed".

        A click that is logged here but not followed by a "changes the registrations" line
        reached a menu the bot no longer knows (e.g. opened before a restart, or expired).
        """
        if interaction.type is discord.InteractionType.component:
            data = interaction.data or {}
            _logger.info(
                "Component interaction from %s: custom_id=%s, ephemeral message=%s",
                interaction.user,
                data.get("custom_id"),
                interaction.message is not None and interaction.message.flags.ephemeral,
            )

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # on_ready is also triggered after reconnecting, only start once
        if self._started:
            return
        self._started = True
        await self._ensure_panel()
        await self._restart_report()
        self.refresh_report.start()
        await self._setup_roles()

    async def _ensure_panel(self) -> None:
        channel = discord_get(
            self.bot.get_all_channels(), name=self.config.registration_channel_name
        )
        if channel is None:
            _logger.error("Workshops channel %r not found", self.config.registration_channel_name)
            return

        embed = discord.Embed(
            title=PANEL_TITLE,
            description=(
                "Click the button below to see all the workshops, register to the ones you "
                "want to attend, or unregister if you can no longer make it.\n\n"
                "• Use the dropdown menu at the end of the **list of workshops** you will see in the new message.\n\n"
                "• Once you select a workshop and close the dropdown menu it will get a ✅ on the left side of the title (that means you are registered!) where you also will see the Stage channel for that workshop..\n\n"
                "• To **remove** a workshop from your registration, go to the dropdown menu and click "
                "on it again.\n\n"
                "🕒 Dates and times are shown in **your local timezone**."
            ),
            color=EMBED_COLOR,
        )
        view = PanelView(self)

        async for message in channel.history(limit=100):
            if message.author == self.bot.user and any(
                e.title == PANEL_TITLE for e in message.embeds
            ):
                await message.edit(embed=embed, view=view)
                return
        await channel.send(embed=embed, view=view)

    async def _restart_report(self) -> None:
        """Restore the registrations from the report channel, then post a fresh report.

        The old report messages are deleted only after the new ones are sent, so the
        registrations are never only in memory.
        """
        channel = discord_get(self.bot.get_all_channels(), name=self.config.report_channel_name)
        if channel is None:
            _logger.error("Workshops report channel %r not found", self.config.report_channel_name)
            return

        old_messages = [
            m
            async for m in channel.history(limit=None)  # newest first
            if m.author == self.bot.user and m.embeds
        ]
        self._restore_registrations(old_messages)

        await channel.send(
            embed=discord.Embed(title=WARNING_TITLE, description=WARNING_TEXT, color=WARNING_COLOR),
            view=export_view(self, EXPORT_ALL_ID),
        )
        await self._update_report(channel, send_new=True)
        await channel.send(
            embed=discord.Embed(
                title=WARNING_TITLE, description=END_WARNING_TEXT, color=WARNING_COLOR
            ),
            view=export_view(self, EXPORT_ALL_ID),
        )
        for message in old_messages:
            with contextlib.suppress(discord.NotFound):
                await message.delete()
        self.report_dirty = False

    def _restore_registrations(self, messages: list[discord.Message]) -> None:
        known = {t.id for t in self.workshops}
        restored: set[str] = set()
        for message in messages:  # newest first, an older duplicate never overrides a newer one
            footer = message.embeds[0].footer.text or ""
            if not footer.startswith(FOOTER_ID_PREFIX):
                continue
            workshop_id = footer.removeprefix(FOOTER_ID_PREFIX).split(" · ")[0]
            if workshop_id not in known or workshop_id in restored:
                continue
            restored.add(workshop_id)
            users = self.store.registrations.setdefault(workshop_id, {})
            for embed in message.embeds:
                for match in USER_LINE.finditer(embed.description or ""):
                    users[match["id"]] = match["name"]
        _logger.info("Restored the registrations of %d workshops from the report", len(restored))

    def _role_name(self, workshop_id: str) -> str | None:
        workshop = next((t for t in self.workshops if t.id == workshop_id), None)
        return workshop.channel if workshop else None

    async def _setup_roles(self) -> None:
        """Create the missing workshop roles and make everybody's roles match their registrations.

        The roles are created without any permission: the access to each stage channel is
        granted to the role in the channel's own settings.
        """
        for workshop in self.workshops:
            if workshop.channel is None:
                _logger.warning(
                    "Workshop %r has no 'channel' defined, no role is managed", workshop.id
                )
        for guild in self.bot.guilds:
            for workshop in self.workshops:
                if workshop.channel is None:
                    continue
                role = discord_get(guild.roles, name=workshop.channel)
                if role is None:
                    try:
                        role = await guild.create_role(
                            name=workshop.channel,
                            permissions=discord.Permissions.none(),
                            reason=f"Role for the workshop {workshop.id!r}",
                        )
                    except discord.HTTPException:
                        _logger.exception("Could not create the role %r", workshop.channel)
                        continue
                    _logger.info("Created the role %r", role.name)
                await self._setup_channel_permissions(guild, role)
                await self._sync_role(role, set(self.store.registrations.get(workshop.id, {})))

    async def _setup_channel_permissions(self, guild: discord.Guild, role: discord.Role) -> None:
        """Only the workshop role can see and join its stage channel.

        Only the view and connect permissions are touched, anything else configured on
        the channel is kept.
        """
        channel = discord_get(guild.stage_channels, name=role.name)
        if channel is None:
            _logger.warning("Stage channel %r not found in %r", role.name, guild.name)
            return
        hidden = [guild.default_role]
        hidden += [r for r in guild.roles if r.name in HIDDEN_FROM_ROLE_NAMES]
        wanted = [(target, False) for target in hidden] + [(role, True)]
        for target, allowed in wanted:
            overwrite = channel.overwrites_for(target)
            if overwrite.view_channel is allowed and overwrite.connect is allowed:
                continue
            overwrite.view_channel = allowed
            overwrite.connect = allowed
            try:
                await channel.set_permissions(
                    target, overwrite=overwrite, reason="Workshop channel access"
                )
            except discord.HTTPException:
                _logger.exception(
                    "Could not set the permissions of %r for %r", channel.name, target.name
                )

    async def _sync_role(self, role: discord.Role, registered_ids: set[str]) -> None:
        """Give the role to the registered users only."""
        for member in list(role.members):
            if str(member.id) not in registered_ids:
                await self._change_role(member, role, add=False)
        for user_id in registered_ids:
            member = role.guild.get_member(int(user_id))
            if member is not None and role not in member.roles:
                await self._change_role(member, role, add=True)

    async def update_member_roles(
        self, user: discord.abc.User, previous: set[str], current: set[str]
    ) -> None:
        """Apply a registration change of one user to the workshop roles."""
        if not isinstance(user, discord.Member):
            _logger.warning("%s is not a guild member, their roles are not updated", user)
            return
        for workshop_id in previous ^ current:
            name = self._role_name(workshop_id)
            role = discord_get(user.guild.roles, name=name) if name else None
            if role is None:
                _logger.warning(
                    "No role to %s for the workshop %r (channel: %r), skipping",
                    "add" if workshop_id in current else "remove",
                    workshop_id,
                    name,
                )
            else:
                await self._change_role(user, role, add=workshop_id in current)

    async def _change_role(self, member: discord.Member, role: discord.Role, *, add: bool) -> None:
        try:
            if add:
                await member.add_roles(role, reason="Registered to the workshop")
            else:
                await member.remove_roles(role, reason="Not registered to the workshop")
        except discord.HTTPException:
            _logger.exception(
                "Could not %s the role %r of %s", "add" if add else "remove", role.name, member
            )

    def export_text(self, workshop_id: str | None) -> str | None:
        """Titles followed by one username per line; all workshops if no id is given."""
        selected = [t for t in self.workshops if workshop_id in (None, t.id)]
        if not selected:
            return None
        blocks = []
        for t in selected:
            names = sorted(self.store.registrations.get(t.id, {}).values(), key=str.lower)
            blocks.append("\n".join([t.title, *names]))
        return "\n\n".join(blocks) + "\n"

    def _report_embeds(self, workshop: Workshop) -> list[discord.Embed]:
        """Build the report of a workshop, split in several embeds if the list is very long."""
        registered = self.store.registrations.get(workshop.id, {})
        users = sorted(registered.items(), key=lambda u: u[1].lower())
        chunks: list[list[str]] = [[]]
        length = 0
        for user_id, name in users:
            line = f"- {name} (`{user_id}`)"
            if length + len(line) + 1 > EMBED_DESCRIPTION_LIMIT:
                chunks.append([])
                length = 0
            chunks[-1].append(line)
            length += len(line) + 1

        embeds = []
        for i, chunk in enumerate(chunks):
            lines = [f"**Total registered: {len(users)}**", ""] if i == 0 else []
            embed = discord.Embed(
                title=workshop.title if i == 0 else None,
                description="\n".join(lines + chunk),
                url=workshop.url if i == 0 else None,
                color=EMBED_COLOR,
            )
            if i == 0:
                embed.set_footer(
                    text=f"{FOOTER_ID_PREFIX}{workshop.id} · {workshop.presenters_text}"
                    f" · {workshop.date:%Y-%m-%d %H:%M %z}"
                )
            embeds.append(embed)
        return embeds

    async def _update_report(
        self, channel: discord.abc.Messageable, *, send_new: bool = False
    ) -> None:
        for workshop in self.workshops:
            embeds = self._report_embeds(workshop)
            message_id = self.report_message_ids.get(workshop.id)
            if message_id and not send_new:
                try:
                    await channel.get_partial_message(message_id).edit(embeds=embeds)
                    continue
                except discord.NotFound:
                    _logger.warning("Report message for %r disappeared", workshop.id)
            message = await channel.send(embeds=embeds, view=export_view(self, workshop.id))
            self.report_message_ids[workshop.id] = message.id

    @tasks.loop(seconds=10)
    async def refresh_report(self) -> None:
        """Keep one message per workshop in the report channel up to date."""
        if not self.report_dirty:
            return
        channel = discord_get(self.bot.get_all_channels(), name=self.config.report_channel_name)
        if channel is None:
            return

        self.report_dirty = False
        try:
            await self._update_report(channel)
        except discord.HTTPException:
            _logger.exception("Failed to update the workshops report, will retry")
            self.report_dirty = True
