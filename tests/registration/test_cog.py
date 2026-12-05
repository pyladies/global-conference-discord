from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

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

BOT_USER = SimpleNamespace(id=1)
OTHER_USER = SimpleNamespace(id=2)


class FakeMessage:
    def __init__(self, author: object, content: str) -> None:
        self.author = author
        self.content = content
        self.view = None
        self.edits = 0

    async def edit(self, *, content: str, view: object) -> None:
        self.content = content
        self.view = view
        self.edits += 1


class FakeChannel:
    def __init__(self, name: str, messages: list[FakeMessage] | None = None) -> None:
        self.name = name
        self.mention = f"<#{name}>"
        self.messages = messages or []
        self.sent: list[FakeMessage] = []

    async def history(self, *, limit: int | None):  # noqa: ARG002
        for message in reversed(self.messages):
            yield message

    async def send(self, content: str, view: object = None) -> None:
        message = FakeMessage(BOT_USER, content.strip())
        message.view = view
        self.messages.append(message)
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


class FakePretixConnector:
    candidate_keys = staticmethod(PretixConnector.candidate_keys)

    def __init__(self, **_kwargs: object) -> None:
        pass

    async def fetch_pretix_data(self) -> None:
        pass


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
    def __init__(self) -> None:
        self.message: str | None = None
        self.modal: object = None

    async def send_message(self, content: str, *, ephemeral: bool) -> None:  # noqa: ARG002
        self.message = content

    async def send_modal(self, modal: object) -> None:
        self.modal = modal


@pytest.fixture
def cog(form_channel, log_channel, tmp_path, monkeypatch) -> RegistrationCog:
    monkeypatch.setenv("PRETIX_TOKEN", "token")
    monkeypatch.setattr(cog_module, "PretixConnector", FakePretixConnector)
    config = RegistrationConfig(
        registration_form_channel_name="registration-form",
        registration_help_channel_name="registration-help",
        registration_log_channel_name="registration-log",
        pretix_base_url="https://example.com",
        item_to_roles={},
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
    form_channel.messages.append(theirs)

    await cog.on_ready()

    assert theirs in form_channel.messages
    assert theirs.edits == 0
    assert len(form_channel.sent) == 1


async def test_on_ready_restores_the_form_over_the_offline_notice(cog, form_channel):
    await cog.on_ready()
    cog.fetch_pretix_updates.cancel = lambda: None
    await cog.cog_unload()

    (message,) = form_channel.messages
    assert "currently offline" in message.content
    assert message.view is None

    await cog.on_ready()

    assert form_channel.messages == [message]
    assert "Follow these steps" in message.content
    assert isinstance(message.view, RegistrationView)


async def test_on_ready_without_the_form_channel(cog, form_channel, caplog):
    cog.bot.channels.remove(form_channel)

    await cog.on_ready()

    assert "Registration form channel 'registration-form' not found" in caplog.text


async def test_on_ready_restores_the_registered_tickets(cog, log_channel):
    log_channel.messages.append(registered_entry("Jane Doe", "#abc01-1"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert not cog.registration_logger.is_registered(ticket("John Doe"))
    assert not cog.registration_logger.is_registered(ticket("Jane Doe", order="XYZ99"))


async def test_a_restored_ticket_is_found_with_the_name_in_another_order(cog, log_channel):
    log_channel.messages.append(registered_entry("Doe Jane", "ABC01"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_a_name_with_quotes_is_restored(cog, log_channel):
    log_channel.messages.append(registered_entry("Sinéad O'Brien", "ABC01"))
    log_channel.messages.append(registered_entry("""Jo "J" O'Neil""", "ABC02"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Sinéad O'Brien"))
    assert cog.registration_logger.is_registered(ticket("""Jo "J" O'Neil""", order="ABC02"))


async def test_failed_registrations_are_not_restored(cog, log_channel):
    log_channel.messages.append(
        FakeMessage(
            BOT_USER, ":x: **<@42> ERROR**\nNo ticket found: order='ABC01', name='Jane Doe'"
        )
    )

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_entries_written_by_others_are_not_restored(cog, log_channel):
    log_channel.messages.append(registered_entry("Jane Doe", "ABC01", author=OTHER_USER))

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_the_log_channel_is_read_once(cog, log_channel):
    await cog.on_ready()
    log_channel.messages.append(registered_entry("Jane Doe", "ABC01"))

    await cog.on_ready()

    assert not cog.registration_logger.is_registered(ticket("Jane Doe"))


async def test_registration_works_without_the_log_channel(cog, log_channel, caplog):
    cog.bot.channels.remove(log_channel)

    await cog.on_ready()

    assert cog.form_open
    assert "Registration log channel 'registration-log' not found" in caplog.text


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


async def test_the_form_opens_when_the_log_channel_cannot_be_read(cog, form_channel, caplog):
    caplog.set_level(logging.INFO)
    broken = BrokenHistoryChannel("registration-log", [registered_entry("Jane Doe", "ABC01")])
    cog.bot.channels[-1] = broken

    await cog.on_ready()

    assert cog.form_open
    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert len(form_channel.sent) == 1
    assert (
        "Could not read all the registered tickets from #registration-log (1 read)" in caplog.text
    )
    assert "Restored" not in caplog.text


async def test_a_log_channel_that_could_not_be_read_is_read_again(cog, caplog):
    caplog.set_level(logging.INFO)
    broken = BrokenHistoryChannel("registration-log", [])
    cog.bot.channels[-1] = broken
    await cog.on_ready()
    broken.messages.append(registered_entry("Jane Doe", "ABC01"))

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert "Restored 1 registrations from #registration-log" in caplog.text


async def test_an_entry_that_cannot_be_read_is_skipped(cog, log_channel, monkeypatch, caplog):
    log_channel.messages.append(registered_entry("Jane Doe", "ABC01"))
    unreadable = registered_entry("John Doe", "ABC02")
    unreadable.jump_url = "https://discord.example/unreadable"
    log_channel.messages.append(unreadable)  # the newest, so it is read first
    literal_eval = cog_module.ast.literal_eval

    def fail_on_john(value: str) -> str:
        if "John" in value:
            raise ValueError("malformed")
        return literal_eval(value)

    monkeypatch.setattr(cog_module.ast, "literal_eval", fail_on_john)

    await cog.on_ready()

    assert cog.registration_logger.is_registered(ticket("Jane Doe"))
    assert not cog.registration_logger.is_registered(ticket("John Doe", order="ABC02"))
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
