from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import discord
import pytest

from europython_discord.registration import cog as cog_module
from europython_discord.registration.cog import (
    REGISTRATION_BUTTON_ID,
    WELCOME_MESSAGE_TITLE,
    RegistrationCog,
    RegistrationForm,
    RegistrationView,
)
from europython_discord.registration.config import RegistrationConfig
from europython_discord.registration.pretix_connector import PretixConnector
from europython_discord.registration.ticket import Ticket

BOT_USER = SimpleNamespace(id=1, bot=True)
OTHER_USER = SimpleNamespace(id=2, bot=False)
OTHER_BOT = SimpleNamespace(id=3, bot=True)


class FakeMessage:
    def __init__(self, author: object, content: str) -> None:
        self.author = author
        self.content = content
        self.view = None
        self.edits = 0
        self.jump_url = "https://discord.example/message"
        self.webhook_id: int | None = None
        self.channel: FakeChannel | None = None

    async def delete(self) -> None:
        self.channel.messages.remove(self)

    async def edit(self, *, content: str, view: object) -> None:
        self.content = content
        self.view = view
        self.edits += 1


class FakeChannel:
    def __init__(self, name: str, messages: list[FakeMessage] | None = None) -> None:
        self.name = name
        self.mention = f"<#{name}>"
        self.guild = SimpleNamespace(me=BOT_USER)
        self.can_read_history = True
        self.fails_to_send = False
        self.messages: list[FakeMessage] = []
        self.sent: list[FakeMessage] = []
        for message in messages or []:
            self.add(message)

    def add(self, message: FakeMessage) -> FakeMessage:
        message.channel = self
        self.messages.append(message)
        return message

    async def history(self, *, limit: int | None):  # noqa: ARG002
        for message in reversed(self.messages):
            yield message

    def permissions_for(self, _member: object) -> SimpleNamespace:
        return SimpleNamespace(read_message_history=self.can_read_history)

    async def send(self, content: str, view: object = None) -> None:
        if self.fails_to_send:
            raise OSError("connection lost")
        message = self.add(FakeMessage(BOT_USER, content))
        message.view = view
        self.sent.append(message)

    async def purge(self) -> None:
        raise AssertionError("the registration form channel must never be purged")


class FakeBot:
    def __init__(self, channels: list[FakeChannel]) -> None:
        self.user = BOT_USER
        self.channels = channels
        self.views: list[object] = []

    def get_all_channels(self) -> list[FakeChannel]:
        return self.channels

    def add_view(self, view: object) -> None:
        self.views.append(view)

    def is_ready(self) -> bool:
        return True


class FakePretixConnector:
    candidate_keys = staticmethod(PretixConnector.candidate_keys)

    def __init__(self, **_kwargs: object) -> None:
        self.has_data = False
        self.reachable = True
        self.tickets: list[Ticket] = []

    async def fetch_pretix_data(self) -> None:
        if not self.reachable:
            raise OSError("pretix is down")
        self.has_data = True

    def get_tickets(self, *, order: str, name: str) -> list[Ticket]:  # noqa: ARG002
        return self.tickets


@pytest.fixture
def form_channel() -> FakeChannel:
    return FakeChannel("registration-form")


@pytest.fixture
def log_channel() -> FakeChannel:
    return FakeChannel("registration-log")


def registered_entry(name: str, order: str, author: object = BOT_USER) -> FakeMessage:
    """Build a successful registration as the bot writes it in the registration log channel."""
    roles = ["Participant"]
    return FakeMessage(
        author, f":white_check_mark: **<@42> REGISTERED**\n{name=} {order=} roles={roles}"
    )


def ticket(name: str, order: str = "ABC01") -> Ticket:
    return Ticket(order=order, name=name, type="General Admission Ticket", variation=None)


class FakeResponse:
    """The first answer to an interaction, and the follow-ups after it."""

    def __init__(self) -> None:
        self.message: str | None = None
        self.modal: object = None
        self.deferred = False
        self.deferred_with: dict[str, bool] = {}
        self.fails_to_defer = False
        self.followups: list[str] = []

    def is_done(self) -> bool:
        return self.deferred or self.message is not None or self.modal is not None

    async def defer(self, *, ephemeral: bool, thinking: bool) -> None:
        if self.fails_to_defer:
            raise OSError("connection lost")
        self.deferred = True
        self.deferred_with = {"ephemeral": ephemeral, "thinking": thinking}

    async def send_message(self, content: str, *, ephemeral: bool) -> None:  # noqa: ARG002
        assert not self.is_done()
        self.message = content

    async def send_modal(self, modal: object) -> None:
        self.modal = modal

    async def send(self, content: str, *, ephemeral: bool) -> None:  # noqa: ARG002
        """Send a follow-up: this object is the interaction's `followup` as well."""
        assert self.is_done()
        self.followups.append(content)


@pytest.fixture
async def cog(form_channel, log_channel, tmp_path, monkeypatch) -> RegistrationCog:
    monkeypatch.setenv("PRETIX_TOKEN", "token")
    monkeypatch.setattr(cog_module, "PretixConnector", FakePretixConnector)
    config = RegistrationConfig(
        registration_form_channel_name="registration-form",
        registration_help_channel_name="registration-help",
        registration_log_channel_name="registration-log",
        pretix_base_url="https://example.com",
        item_to_roles={"General Admission Ticket": ["Participant"]},
        variation_to_roles={},
        pretix_cache_file=tmp_path / "pretix_cache.json",
        registered_cache_file=tmp_path / "registered_log.txt",
    )
    bot = FakeBot([form_channel, FakeChannel("registration-help"), log_channel])
    return RegistrationCog(bot, config)


async def test_the_button_has_a_fixed_id(cog):
    (button,) = RegistrationView(cog).children

    assert button.custom_id == REGISTRATION_BUTTON_ID


async def test_on_ready_posts_the_form_in_an_empty_channel(cog, form_channel):
    await cog.on_ready()

    (message,) = form_channel.sent
    assert message.content.startswith(WELCOME_MESSAGE_TITLE)
    assert isinstance(message.view, RegistrationView)


async def test_on_ready_does_not_post_the_form_twice(cog, form_channel):
    await cog.on_ready()
    await cog.on_ready()

    assert len(form_channel.sent) == 1
    assert len(form_channel.messages) == 1


async def test_on_ready_keeps_the_messages_of_others(cog, form_channel):
    theirs = FakeMessage(OTHER_USER, f"{WELCOME_MESSAGE_TITLE} is what the bot says")
    form_channel.add(theirs)

    await cog.on_ready()

    assert theirs in form_channel.messages
    assert theirs.edits == 0
    assert len(form_channel.sent) == 1


async def test_on_ready_restores_the_form_over_the_offline_notice(cog, form_channel):
    await cog.on_ready()
    await cog.cog_unload()

    (message,) = form_channel.messages
    assert "currently offline" in message.content
    assert message.view is None

    # the cog is loaded again, as after a restart
    await cog.cog_load()
    cog.fetch_pretix_updates.cancel()
    await cog.on_ready()

    assert form_channel.messages == [message]
    assert "Follow these steps" in message.content
    assert isinstance(message.view, RegistrationView)


async def test_on_ready_without_the_form_channel(cog, form_channel, caplog):
    cog.bot.channels.remove(form_channel)

    await cog.on_ready()

    assert "Registration form channel 'registration-form' not found" in caplog.text


async def test_on_ready_restores_the_registered_tickets(cog, log_channel):
    log_channel.add(registered_entry("Jane Doe", "#abc01-1"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert not cog.registration_logger.is_registered(ticket("John Doe"))
    assert not cog.registration_logger.is_registered(ticket("Jane Doe", order="XYZ99"))


async def test_a_restored_ticket_is_found_with_the_name_in_another_order(cog, log_channel):
    log_channel.add(registered_entry("Doe Jane", "ABC01"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_a_name_with_quotes_is_restored(cog, log_channel):
    log_channel.add(registered_entry("Sinéad O'Brien", "ABC01"))
    log_channel.add(registered_entry("""Jo "J" O'Neil""", "ABC02"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Sinéad O'Brien"))
    assert cog.registration_logger.is_registered(ticket("""Jo "J" O'Neil""", order="ABC02"))


async def test_failed_registrations_are_not_restored(cog, log_channel):
    log_channel.add(
        FakeMessage(
            BOT_USER, ":x: **<@42> ERROR**\nNo ticket found: order='ABC01', name='Jane Doe'"
        )
    )

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_entries_written_by_a_person_are_not_restored(cog, log_channel):
    log_channel.add(registered_entry("Jane Doe", "ABC01", author=OTHER_USER))

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_entries_written_by_another_bot_account_are_restored(cog, log_channel):
    # such as the bot before its token moved to another application
    log_channel.add(registered_entry("Jane Doe", "ABC01", author=OTHER_BOT))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_the_log_channel_is_read_once(cog, log_channel):
    await cog.on_ready()
    log_channel.add(registered_entry("Jane Doe", "ABC01"))

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_the_form_stays_closed_without_the_log_channel(cog, log_channel, caplog):
    cog.bot.channels.remove(log_channel)

    await cog.on_ready()

    assert not cog.form_open
    assert "Registration log channel 'registration-log' not found" in caplog.text


async def test_the_form_stays_closed_without_the_permission_to_read_the_log_channel(
    cog, log_channel, caplog
):
    # Discord then answers with no messages, as if nobody had registered
    log_channel.can_read_history = False

    await cog.on_ready()

    assert not cog.form_open
    assert "Read Message History permission in #registration-log" in caplog.text

    log_channel.can_read_history = True
    await cog.fetch_pretix_updates()

    assert cog.form_open


async def test_no_form_is_posted_without_the_permission_to_find_it(cog, form_channel, caplog):
    form_channel.can_read_history = False

    await cog.on_ready()

    assert not form_channel.sent
    assert "Read Message History permission in #registration-form" in caplog.text

    form_channel.can_read_history = True
    await cog.fetch_pretix_updates()

    assert len(form_channel.sent) == 1


async def test_the_periodic_update_shows_a_form_that_could_not_be_shown(cog, form_channel, caplog):
    form_channel.fails_to_send = True

    await cog.on_ready()

    assert not form_channel.sent
    assert "Could not show the registration form" in caplog.text

    form_channel.fails_to_send = False
    await cog.fetch_pretix_updates()
    await cog.fetch_pretix_updates()

    assert len(form_channel.sent) == 1
    assert form_channel.sent[0].edits == 0  # shown once, not again by each update


async def test_the_button_waits_for_the_registered_tickets(cog):
    view = RegistrationView(cog)
    response = FakeResponse()

    await view.register.callback(SimpleNamespace(response=response))

    assert response.modal is None
    assert "Please try again in a minute" in response.message


async def test_the_button_opens_the_form_once_ready(cog):
    await cog.on_ready()
    view = RegistrationView(cog)
    response = FakeResponse()

    await view.register.callback(SimpleNamespace(response=response))

    assert response.message is None
    assert response.modal is not None


async def test_a_logged_registration_is_restored(cog):
    """The line written to the log channel is the one that the restore understands."""
    form = RegistrationForm(
        config=cog.config,
        pretix_connector=cog.pretix_connector,
        registration_logger=cog.registration_logger,
    )
    interaction = SimpleNamespace(client=cog.bot, user=SimpleNamespace(mention="<@42>"))
    roles = [SimpleNamespace(name="Participant"), SimpleNamespace(name="Speaker")]

    await form.log_registration_to_channel(
        interaction, name="Jane O'Doe", order="#abc01-1", roles=roles
    )
    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane O'Doe"))


class BrokenHistoryChannel(FakeChannel):
    """A channel whose history ends with a lost connection, the first time it is read."""

    def __init__(self, name: str, messages: list[FakeMessage]) -> None:
        super().__init__(name, messages)
        self.broken = True

    async def history(self, *, limit: int | None):
        async for message in super().history(limit=limit):
            yield message
        if self.broken:
            self.broken = False
            raise OSError("connection lost")


async def test_the_form_stays_closed_when_the_log_channel_cannot_be_read(cog, form_channel, caplog):
    caplog.set_level(logging.INFO)
    broken = BrokenHistoryChannel("registration-log", [registered_entry("Jane Doe", "ABC01")])
    cog.bot.channels[-1] = broken

    await cog.on_ready()

    assert not cog.form_open
    assert len(form_channel.sent) == 1  # the form is there, its button asks to try again
    assert (
        "Could not read all the registered tickets from #registration-log (1 read)" in caplog.text
    )
    assert "Restored" not in caplog.text


async def test_the_periodic_update_reads_the_log_channel_again(cog, caplog):
    caplog.set_level(logging.INFO)
    broken = BrokenHistoryChannel("registration-log", [registered_entry("Jane Doe", "ABC01")])
    cog.bot.channels[-1] = broken
    await cog.on_ready()

    await cog.fetch_pretix_updates()

    assert cog.form_open
    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert "Restored 1 registrations from #registration-log" in caplog.text


async def test_the_periodic_update_does_not_read_the_log_channel_before_the_bot_is_ready(cog):
    cog.bot.is_ready = lambda: False

    await cog.fetch_pretix_updates()

    assert not cog.form_open


async def test_the_form_stays_closed_until_the_tickets_are_fetched(cog, form_channel, caplog):
    cog.pretix_connector.reachable = False

    await cog.on_ready()

    assert not cog.form_open
    assert len(form_channel.sent) == 1
    assert "Could not fetch the pretix data" in caplog.text

    cog.pretix_connector.reachable = True
    await cog.fetch_pretix_updates()

    assert cog.form_open


async def test_an_entry_that_cannot_be_read_is_skipped(cog, log_channel, caplog):
    log_channel.add(registered_entry("Jane Doe", "ABC01"))
    # `\x` is no escape sequence: the newest entry, so it is read first
    unreadable = log_channel.add(
        FakeMessage(
            BOT_USER,
            ":white_check_mark: **<@42> REGISTERED**\nname='\\x' order='ABC02' roles=[]",
        )
    )
    unreadable.jump_url = "https://discord.example/unreadable"

    await cog.on_ready()

    assert cog.form_open
    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert "https://discord.example/unreadable" in caplog.text


class SlowChannel(FakeChannel):
    """A channel that lets other tasks run at the end of its history, as a request does."""

    async def history(self, *, limit: int | None):
        async for message in super().history(limit=limit):
            yield message
        await asyncio.sleep(0)


async def test_two_on_ready_at_the_same_time_post_one_form(cog):
    slow = SlowChannel("registration-form")
    cog.bot.channels[0] = slow

    await asyncio.gather(cog.on_ready(), cog.on_ready())

    assert len(slow.sent) == 1


async def test_cog_load_registers_the_button(cog):
    await cog.cog_load()
    running = cog.fetch_pretix_updates.is_running()
    cog.fetch_pretix_updates.cancel()

    assert running

    (view,) = cog.bot.views
    assert isinstance(view, RegistrationView)


async def test_cog_unload_posts_the_offline_notice_without_a_form(cog, form_channel):
    cog.fetch_pretix_updates.cancel = lambda: None

    await cog.cog_unload()

    (message,) = form_channel.sent
    assert "currently offline" in message.content


async def test_cog_unload_without_the_form_channel(cog, form_channel, caplog):
    cog.fetch_pretix_updates.cancel = lambda: None
    cog.bot.channels.remove(form_channel)

    await cog.cog_unload()

    assert "Registration form channel 'registration-form' not found" in caplog.text


async def test_on_ready_finds_the_form_of_another_year(cog, form_channel):
    old = form_channel.add(FakeMessage(BOT_USER, "## Welcome to PyLadiesCon 2025 on Discord!"))
    form_channel.add(FakeMessage(OTHER_USER, "hello"))

    await cog.on_ready()

    assert form_channel.messages[0] is old
    assert not form_channel.sent
    assert old.content.startswith(WELCOME_MESSAGE_TITLE)
    assert isinstance(old.view, RegistrationView)


async def test_on_ready_deletes_the_older_forms(cog, form_channel):
    older = form_channel.add(FakeMessage(BOT_USER, f"{WELCOME_MESSAGE_TITLE}\nan older form"))
    theirs = form_channel.add(FakeMessage(OTHER_USER, "hello"))
    newest = form_channel.add(FakeMessage(BOT_USER, f"{WELCOME_MESSAGE_TITLE}\nthe newest form"))

    await cog.on_ready()

    assert older not in form_channel.messages
    assert form_channel.messages == [theirs, newest]
    assert newest.content.startswith(WELCOME_MESSAGE_TITLE)
    assert not form_channel.sent


async def test_on_ready_without_the_help_channel(cog, form_channel, caplog):
    del cog.bot.channels[1]

    await cog.on_ready()

    (message,) = form_channel.sent
    assert "In the #registration-help channel" in message.content
    assert "Channel 'registration-help' not found" in caplog.text


class FakeMember:
    mention = "<@42>"
    roles = ()

    def __init__(self, *, fails: bool = False) -> None:
        self.fails = fails
        self.nick: str | None = None
        self.added_roles: list[object] = []

    async def edit(self, *, nick: str) -> None:
        await asyncio.sleep(0)  # as a request does: another submission can run meanwhile
        if self.fails:
            raise OSError("connection lost")
        self.nick = nick

    async def add_roles(self, *roles: object) -> None:
        self.added_roles.extend(roles)


def submission(cog: RegistrationCog, member: FakeMember) -> tuple[RegistrationForm, object]:
    """Build a form filled in with the ticket of Jane Doe, and the interaction that submits it."""
    cog.pretix_connector.tickets = [ticket("Jane Doe")]
    form = RegistrationForm(
        config=cog.config,
        pretix_connector=cog.pretix_connector,
        registration_logger=cog.registration_logger,
    )
    form.name_field._value = "Jane Doe"
    form.order_field._value = "ABC01"
    guild = SimpleNamespace(
        roles=[SimpleNamespace(name="Participant")], channels=cog.bot.get_all_channels()
    )
    response = FakeResponse()
    interaction = SimpleNamespace(
        client=cog.bot, user=member, guild=guild, response=response, followup=response
    )
    return form, interaction


async def test_a_registration_is_logged_and_remembered(cog, log_channel):
    member = FakeMember()
    form, interaction = submission(cog, member)

    await form.on_submit(interaction)

    assert member.nick == "Jane Doe"
    assert [role.name for role in member.added_roles] == ["Participant"]
    # only the user sees the answer, and that the bot is at it until then
    assert interaction.response.deferred_with == {"ephemeral": True, "thinking": True}
    assert interaction.response.message is None
    assert "you are now registered" in interaction.response.followups[0]
    assert "REGISTERED" in log_channel.sent[0].content
    assert cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_two_accounts_cannot_register_one_ticket_at_the_same_time(cog, log_channel):
    first, second = FakeMember(), FakeMember()
    first_form, first_interaction = submission(cog, first)
    second_form, second_interaction = submission(cog, second)

    await asyncio.gather(
        first_form.on_submit(first_interaction), second_form.on_submit(second_interaction)
    )

    assert first.added_roles
    assert not second.added_roles
    assert second.nick is None
    assert (
        "A registration with this ticket is under way" in second_interaction.response.followups[0]
    )
    assert [("REGISTERED" in m.content) for m in log_channel.sent] == [False, True]


async def test_a_failed_registration_can_be_tried_again(cog):
    form, interaction = submission(cog, FakeMember(fails=True))
    with pytest.raises(OSError, match="connection lost"):
        await form.on_submit(interaction)

    member = FakeMember()
    form, interaction = submission(cog, member)
    await form.on_submit(interaction)

    assert member.added_roles
    assert cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_on_ready_leaves_the_answer_to_a_command_alone(cog, form_channel):
    form = form_channel.add(FakeMessage(BOT_USER, f"{WELCOME_MESSAGE_TITLE}\nthe form"))
    pong = form_channel.add(FakeMessage(BOT_USER, "Pong!"))

    await cog.on_ready()

    assert form_channel.messages == [form, pong]
    assert pong.content == "Pong!"
    assert "Follow these steps" in form.content


class UndeletableMessage(FakeMessage):
    async def delete(self) -> None:
        raise discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "no")


async def test_on_ready_goes_on_past_a_form_it_cannot_delete(cog, form_channel, caplog):
    oldest = form_channel.add(FakeMessage(BOT_USER, f"{WELCOME_MESSAGE_TITLE}\noldest"))
    stuck = form_channel.add(UndeletableMessage(BOT_USER, f"{WELCOME_MESSAGE_TITLE}\nstuck"))
    newest = form_channel.add(FakeMessage(BOT_USER, f"{WELCOME_MESSAGE_TITLE}\nnewest"))

    await cog.on_ready()

    assert form_channel.messages == [stuck, newest]
    assert oldest not in form_channel.messages
    assert "Follow these steps" in newest.content
    assert "Could not delete the older form" in caplog.text


class CountingSlowChannel(SlowChannel):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.reads = 0

    async def history(self, *, limit: int | None):
        self.reads += 1
        async for message in super().history(limit=limit):
            yield message


async def test_the_log_channel_is_not_read_twice_at_the_same_time(cog):
    log = CountingSlowChannel("registration-log")
    cog.bot.channels[-1] = log

    await asyncio.gather(cog.on_ready(), cog.fetch_pretix_updates())

    assert log.reads == 1


async def test_on_ready_reports_the_form_of_another_bot(cog, form_channel, caplog):
    old = form_channel.add(FakeMessage(OTHER_BOT, f"{WELCOME_MESSAGE_TITLE}\nthe form"))
    old.jump_url = "https://discord.example/old-form"
    quoted = form_channel.add(FakeMessage(OTHER_USER, f"{WELCOME_MESSAGE_TITLE} it says"))

    await cog.on_ready()

    assert form_channel.messages[:2] == [old, quoted]
    assert old.edits == 0
    assert len(form_channel.sent) == 1
    assert caplog.text.count("of another bot is left in #registration-form") == 1
    assert "https://discord.example/old-form" in caplog.text


async def test_on_ready_after_the_unload_keeps_the_offline_notice(cog, form_channel):
    slow = SlowChannel("registration-log")
    cog.bot.channels[-1] = slow
    cog.fetch_pretix_updates.cancel = lambda: None

    # the unload starts while on_ready is reading the log channel, and a second on_ready
    # arrives after it
    await asyncio.gather(cog.on_ready(), cog.cog_unload(), cog.on_ready())

    (message,) = form_channel.messages
    assert "currently offline" in message.content
    assert message.view is None


async def test_a_ticket_is_registered_even_if_it_cannot_be_logged(cog, log_channel, caplog):
    log_channel.fails_to_send = True
    member = FakeMember()
    form, interaction = submission(cog, member)

    await form.on_submit(interaction)

    assert member.added_roles
    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert "you are now registered" in interaction.response.followups[0]
    assert "can be registered again after a restart" in caplog.text


async def test_an_error_is_answered_as_a_follow_up(cog):
    form, interaction = submission(cog, FakeMember())
    cog.pretix_connector.tickets = []  # Pretix does not know the ticket

    await form.on_submit(interaction)

    assert interaction.response.deferred
    assert "We cannot find your ticket" in interaction.response.followups[0]
    assert "<#registration-help>" in interaction.response.followups[0]


async def test_an_error_after_the_form_is_deferred_is_answered_as_a_follow_up(cog, log_channel):
    form, interaction = submission(cog, FakeMember(fails=True))
    with pytest.raises(OSError, match="connection lost") as error:
        await form.on_submit(interaction)

    await form.on_error(interaction, error.value)

    assert interaction.response.message is None
    assert "Something went wrong." in interaction.response.followups[0]
    assert "ERROR" in log_channel.sent[0].content


async def test_an_error_before_the_form_is_deferred_is_the_first_answer(cog):
    form, interaction = submission(cog, FakeMember())
    interaction.response.fails_to_defer = True
    with pytest.raises(OSError, match="connection lost") as error:
        await form.on_submit(interaction)

    await form.on_error(interaction, error.value)

    assert "Something went wrong." in interaction.response.message
    assert not interaction.response.followups


async def test_the_periodic_update_and_on_ready_post_one_form(cog):
    slow = SlowChannel("registration-form")
    cog.bot.channels[0] = slow

    await asyncio.gather(cog.on_ready(), cog.fetch_pretix_updates())

    assert len(slow.sent) == 1
    assert slow.sent[0].edits == 0  # the update did not show the form again after on_ready


async def test_the_periodic_update_after_the_unload_keeps_the_offline_notice(cog, form_channel):
    form_channel.fails_to_send = True
    await cog.on_ready()  # the form could not be shown: the update would try again
    form_channel.fails_to_send = False
    cog.fetch_pretix_updates.cancel = lambda: None
    await cog.cog_unload()

    await cog.fetch_pretix_updates()

    (message,) = form_channel.messages
    assert "currently offline" in message.content


async def test_the_periodic_update_goes_on_after_an_unexpected_error(cog, log_channel, caplog):
    log_channel.guild = None  # an error that the restore does not handle itself

    await cog.fetch_pretix_updates()

    assert "the next update tries again" in caplog.text

    log_channel.guild = SimpleNamespace(me=BOT_USER)
    await cog.fetch_pretix_updates()

    assert cog.form_open


async def test_entries_written_by_a_webhook_are_not_restored(cog, log_channel):
    entry = log_channel.add(registered_entry("Jane Doe", "ABC01", author=OTHER_BOT))
    entry.webhook_id = 7  # the author of a webhook's message counts as a bot

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_a_registration_is_done_even_if_the_user_cannot_be_told(cog, log_channel, caplog):
    form, interaction = submission(cog, FakeMember())

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("interaction expired")

    interaction.response.send = fail

    await form.on_submit(interaction)  # no error: "Something went wrong" would be wrong

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert "REGISTERED" in log_channel.sent[0].content
    assert "Could not tell" in caplog.text


async def test_the_form_is_shown_when_the_restore_fails_unexpectedly(
    cog, form_channel, log_channel, caplog
):
    log_channel.guild = None  # an error that the restore does not handle itself

    await cog.on_ready()

    assert len(form_channel.sent) == 1
    assert not cog.form_open
    assert "Could not restore the registered tickets" in caplog.text


class BlockedChannel(FakeChannel):
    """A channel whose history does not end before it is released."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.released = asyncio.Event()

    async def history(self, *, limit: int | None):
        await self.released.wait()
        async for message in super().history(limit=limit):
            yield message


async def test_the_form_is_shown_before_the_log_channel_is_read(cog, form_channel):
    blocked = BlockedChannel("registration-log")
    cog.bot.channels[-1] = blocked
    ready = asyncio.create_task(cog.on_ready())
    await asyncio.sleep(0)

    # the read is still under way: the form is there, closed, and an unload does not wait
    assert len(form_channel.sent) == 1
    assert not cog.form_open
    cog.fetch_pretix_updates.cancel = lambda: None
    await asyncio.wait_for(cog.cog_unload(), timeout=1)
    assert "currently offline" in form_channel.messages[0].content

    blocked.released.set()
    await ready

    # the read that ends after the unload does not put the form back
    (message,) = form_channel.messages
    assert "currently offline" in message.content


async def test_the_periodic_update_shows_the_form_when_the_restore_fails_unexpectedly(
    cog, form_channel, log_channel
):
    form_channel.fails_to_send = True
    log_channel.guild = None  # an error that the restore does not handle itself
    await cog.on_ready()
    form_channel.fails_to_send = False

    await cog.fetch_pretix_updates()

    assert len(form_channel.sent) == 1
    assert not cog.form_open
