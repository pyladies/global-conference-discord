# Europython Discord

A suite of tools for managing the EuroPython Conference Discord server:

* [src/europython_discord](./src/europython_discord): Discord bot
* [scripts/configure-guild.py](./scripts/configure-guild.py): Configure channels and roles of a Discord server
* [scripts/export-members.py](./scripts/export-members.py): Export a list of all server members and their roles
* [scripts/pretix-mock.py](./scripts/pretix-mock.py): Mock Pretix server for development purposes

The scripts work standalone and only require an Auth token. Please find more documentation in the respective files.

The bot has the following extensions ("Cogs"):

* Ping: To check if the bot is running, write `$ping` in any channel. The bot will respond with `Pong!`.
* Guild Statistics: As an organizer, write `$participants` in an organizer-only channel. The bot will respond with a list of roles, and the number of members per role.
* Registration: On startup, the bot posts a registration form, or updates the one it posted before instead of posting it again. New users must register using their Pretix ticket data. On success, the bot assigns the appropriate roles. Each attempt is written to the registration log channel, which is also where the bot looks up the tickets that are already registered when it starts. The bot needs the Read Message History permission in the registration form and registration log channels: without it in the log channel the form stays closed, and without it in the form channel the form is not posted.
* Programme Notifications: Before each session, or when it starts if it has a YouTube stream, the bot posts a session summary.
* Workshops: In the workshops registration channel, participants register for (and unregister from) the workshops listed in [`workshops.toml`](./workshops.toml). The workshops report channel lists the registered participants per workshop; the bot stores the registrations in those messages, so they must not be edited or deleted.

## Screenshots
### Registration Channel:
![Registration Channel](docs/img/registration-channel.png)

### Registration Form:
![Registration Form](docs/img/registration-form.png)

### Programme Notification:
![Programme Notification](docs/img/programme-notification.png)

## Configuration

All configuration is server-agnostic. You can set up your own Discord server and use the included configuration.

Arguments and environment variables:

* Argument `--config-file`: Path to .toml configuration file
* Environment variable `DISCORD_BOT_TOKEN`: Discord bot auth token (with Admin and `GUILD_MEMBERS` privileges)
* Environment variable `PRETIX_TOKEN`: Pretix access token (preferably read-only)
* Environment variable `PORTAL_CONFERENCE`: Conference slug on the PyLadiesCon portal, such as
  `2026`. The bot reads the program from `<api_base_url>/<slug>/sessions/` and posts
  each session in its room's Discord channel, taken from the room's Discord id in the portal admin.
  Without it, program notifications are off. When the bot starts, and again whenever a room's
  Discord id changes, its log names each room's channel (`Room 'Main Stage' posts in #main-stage`)
  and warns about a room with no id, an id it cannot find, or a channel where it lacks View Channel,
  Send Messages or Embed Links.
* Environment variable `PROGRAM_REFRESH_MINUTES` (optional, default `1`): Minutes between fetches of
  the program from the portal. A change in the portal admin, such as a room's Discord id, reaches the
  bot within this time.

Included example configuration files:

* [`prod-config.toml`](./prod-config.toml) or [`test-config.toml`](./test-config.toml): Prod/Test configuration
* [`test-livestreams.toml`](./test-livestreams.toml): Test livestream URL configuration

Cache files (will be created if necessary):

* `registered_log.txt`: List of registered users
* `pretix_cache.json`: Local cache of Pretix ticket data
* `schedule_cache.json`: Local cache of the portal's program

## Usage

This section describes how to install and run the bot.
Please see below for development and EuroPython-specific deployment instructions.

With pip:

```shell
# create and activate virtual environment (optional, but recommended)
python -m venv .venv
. .venv/bin/activate  # Windows: .venv/Scripts/activate

# install this package (use '-e' for 'editable mode' if you plan to modify the code)
pip install .

# set environment variables
export DISCORD_BOT_TOKEN=...  # Windows: $env:DISCORD_BOT_TOKEN = '...'
export PRETIX_TOKEN=...  # Windows: $env:PRETIX_TOKEN = '...'
export PORTAL_CONFERENCE=2026  # Windows: $env:PORTAL_CONFERENCE = '2026'

# run the bot with a given config file
run-bot --config-file your-config-file.toml
```

With uv:

```shell
# install dependencies in virtual environment
uv sync

# set environment variables
export DISCORD_BOT_TOKEN=...  # Windows: $env:DISCORD_BOT_TOKEN = '...'
export PRETIX_TOKEN=...  # Windows: $env:PRETIX_TOKEN = '...'
export PORTAL_CONFERENCE=2026  # Windows: $env:PORTAL_CONFERENCE = '2026'

# run the bot with a given config file
uv run run-bot --config-file your-config-file.toml
```

## Development Setup

NOTE: This project uses [uv](https://docs.astral.sh/uv/) to manage Python versions and dependencies.
  If you don't plan to add/remove/update dependencies, you can also use [pip](https://pip.pypa.io/en/stable/), and any Python version >= 3.9.

### Discord Server and Bot Setup

Follow [Discord Server and Bot Setup](docs/discord-server-bot-setup.md)
if you don't yet have a Bot and Server for developing the bot.

Expected outcome: You have a Discord Bot Token and can run a Discord Bot on a Discord Server.

### Discord Server Configuration

Follow [Discord Server Configuration](docs/discord-server-configuration.md)
to configure your existing Discord Server with the expected channels, roles and messages.

Expected outcome: A Discord Server ready to be used for this bot.


> ![WARNING]
> You cannot test the Registration Cog as the owner user of the Discord Server.
> You'll need to invite a new user to your server to test the registration flow. You can use the mock Pretix server from below.

### Pretix Integration

This bot connects to a Pretix instance to obtain a list of valid tickets.

Follow [Pretix Client Setup](docs/pretix-client-setup.md) to either connect to a real Pretix instance,
or to use a mock.

### Python environment setup

* Using `uv`
    * Install `uv` as documented [here](https://docs.astral.sh/uv/getting-started/installation/)
    * Activate virtual environment: `. .venv/bin/activate` (macOS, Linux) or `.venv/Scripts/activate` (Windows)
    * Run `uv sync --dev` to create/update a virtual environment with all dependencies according to [uv.lock](./uv.lock).
* Using `pip`
    * Create a virtual environment: `python3 -m venv .venv` (might require `apt install python3-venv` or similar on some systems)
    * Activate virtual environment: `. .venv/bin/activate` (macOS, Linux) or `.venv/Scripts/activate` (Windows)
    * Ensure `pip` version is >= 25.1.0: `python3 -m pip install --upgrade pip` (earlier versions don't support [PEP 735](https://peps.python.org/pep-0735/) Dependency Groups)
    * Install all dependencies according to [pyproject.toml](pyproject.toml): `python3 -m pip install -e . --group dev`
* Run `pre-commit install` to install the [pre-commit](https://pre-commit.com/) hooks.
* Run `pre-commit run --all-files` to verify your setup. All checks should pass.

### Run the bot

To run the bot, use the following:

```shell
# set environment variables
export DISCORD_BOT_TOKEN=...  # Windows: $env:DISCORD_BOT_TOKEN = '...'
export PRETIX_TOKEN=...  # Windows: $env:PRETIX_TOKEN = '...'
export PORTAL_CONFERENCE=2026  # Windows: $env:PORTAL_CONFERENCE = '2026'

# run the bot with a given config file
run-bot --config your-config-file.toml
```

### Test the program notifications

Run the tests. They need no Discord server and no network:

```shell
uv run pytest
```

To see the announcements in Discord before the conference, do a dry run with simulated time. The
bot then acts as if the clock were at `simulated_start_time` and announces the sessions of the real
program from the portal.

> [!WARNING]
> Do the dry run on a test server with a test bot token, never on the conference server. In
> simulated time the bot deletes the recent messages in the room channels and in the channel of
> each session type, such as `workshops`, when it starts, and its announcements look like real
> ones.

1. Set up a test server and bot as described above. The server needs the channel named in
   `main_notification_channel_name` of [test-config.toml](./test-config.toml), and the text
   channels named under `kind_channel_names` there (`workshops`).
2. Start the mock Pretix server in another terminal, as in
   [Pretix Client Setup](docs/pretix-client-setup.md):

   ```shell
   python scripts/pretix-mock.py --port 8080
   ```

   Without it the announcements still work, but the log fills with Pretix connection errors.
3. In `test-config.toml`, set `simulated_start_time` to about half an hour before the session you
   want to see. The simulated clock starts with the process, before the bot has logged in, so a
   session that starts too soon after it is missed. The sprints start at
   `2026-12-07T15:00:00+00:00`, so `2026-12-07T14:30:00+00:00` shows their announcement first.
4. Keep `fast_mode = true` to make one real second count as one simulated minute. A whole
   conference day then takes 24 minutes. Set it to `false` to run at normal speed.
5. Run the bot with the test configuration:

   ```shell
   export DISCORD_BOT_TOKEN=...  # the test bot's token
   export PRETIX_TOKEN=pretix-mock-token
   export PORTAL_CONFERENCE=2026
   uv run run-bot --config-file test-config.toml
   ```

What to expect:

* Each session is announced in the main notification channel about five simulated minutes before
  it starts. A session with a YouTube link in the portal is announced when it starts instead, at
  the time of its slot on the schedule, so that the link is posted when the stream is on. The
  sprints of a slot share one post there.
* A room's channel only gets a post if the room's Discord id in the portal belongs to a channel on
  the test server. For a room with no id yet, the log says `No Discord channel id set for room ...`.
  For a room with the id of a channel on the conference server, it says
  `Discord channel ... not found`. Either way the bot carries on.
* A workshop is announced in the channel named for `WORKSHOP` under `kind_channel_names` in the
  config file (`workshops`), and then not in its own room's channel. If the test server has no
  such channel, the log says `Channel #workshops for WORKSHOP sessions not found` and the
  workshop is announced in its room's channel as before.
* The "Stream" field of an announcement links to the room's channel. Discord shows the link to
  anyone who can see that channel, also when it is on another server: for a room with the id of a
  channel on the conference server, someone who is on that server sees its name and can click
  through. For a room with no id the field shows the room's name. In the combined "Sprint
  Sessions" post, each sprint in the list has the link to its own channel.
* To try the room and sprint channels, put a test channel's id on the room in the portal for the
  time of the dry run, and set it back afterwards. The portal is the live source for the
  production bot, so only do this while that bot is not running. The bot does not clear sprint
  channels at startup, so posts from earlier dry runs stay there.
* The log says `Schedule fetched successfully.` every real minute. `Error fetching schedule` with a
  404 means `PORTAL_CONFERENCE` is not the conference's slug on the portal.

### Working with `uv`

This is a list of useful commands when working with `uv`.
Please refer to the [uv documentation](https://docs.astral.sh/uv) or `uv help` for details.

```shell
# activate uv-generated virtual environment ("venv")
. .venv/bin/activate  # Windows: '.venv/Scripts/activate'

# create/synchronize venv based on uv.lock file
uv sync
uv sync --dev  # include dev dependencies

# execute command inside uv-generated venv (can be skipped if venv is activated)
uv run [command]

# add package
uv add [package]
uv add --dev [package]  # as dev dependency

# upgrade packages
uv lock --upgrade

# remove package
uv remove [package]
```

### Development tools

* Run everything: `pre-commit run --all-files`
* Format code: `ruff format`
* Check code format: `ruff format --check`
* Fix imports: `ruff check --select I001,F401 --fix`
* Check code style: `ruff check .`
* Run tests: `pytest`

## Deployment on cabotage

The bot can run on [PSF cabotage](https://github.com/cabotage/cabotage-app), the platform that also
hosts [pyladiescon-portal](https://github.com/pyladies/pyladiescon-portal).
Cabotage builds the [`Dockerfile`](./Dockerfile) and runs each [`Procfile`](./Procfile) line as its
own process. The bot is a single long-running worker with no HTTP server, so the whole deployment is
the one line in `Procfile`:

```
worker-bot: run-bot --config-file prod-config.toml
```

The `worker` name prefix matters: cabotage gives `web*` processes a TLS sidecar and expects them to
serve traffic, `job*` processes require a cron `SCHEDULE`, and `release*`/`postdeploy*` run once per
deploy. `worker*` is the plain long-running shape.

### One-time setup

1. Ask PSF infrastructure to create the project/application on
   [cabotage](https://cabotage.us-east-2.psfhosted.computer/) and install the cabotage GitHub App on
   this repository.
2. In the cabotage application, set the two secrets as environment variables: `DISCORD_BOT_TOKEN`
   and `PRETIX_TOKEN`, plus `PORTAL_CONFERENCE` for the year's conference slug. No `.secrets` file
   exists in the container.
3. Set the auto-deploy branch to `main`. Every merge to `main` then builds and deploys automatically.
4. **After the first deploy, scale `worker-bot` to exactly 1 replica.** New processes start at zero
   replicas and cabotage never scales them on its own, so the first deploy reports success without
   running the bot. Keep it at one replica: two bots would double-post notifications and race on
   registration.
5. In the [Discord Developer Portal](https://discord.com/developers/applications), under Bot >
   Privileged Gateway Intents, enable **Server Members Intent** and **Message Content Intent**. The
   bot requests both and will not connect without them.

### Runtime constraints on cabotage

* Processes run as `nobody` with only `/tmp` writable. All cache files in `prod-config.toml`
  (`registered_log.txt`, `pretix_cache.json`, `schedule_cache.json`) point at `/tmp` for that reason;
  do not change them back to relative paths.
* **State is ephemeral.** `/tmp` is wiped on every deploy or restart. The Pretix and schedule caches
  rebuild themselves from the APIs. The registered-tickets log resets too, so on startup the
  bot reads the registered tickets back from the successful registrations in the registration log
  channel. **Do not delete the bot's messages in that channel**: a ticket whose message is gone can be
  registered again after the next restart. Until the channel is read and the tickets are fetched
  from Pretix, the button of the form asks to try again in a minute; the bot tries both again every
  minute, so look at the log if the form stays closed.
* Configuration is the committed `prod-config.toml` baked into the image, together with
  `livestreams.toml` and any other runtime `*.toml` file in the repository root (`test-*.toml` files
  are excluded). Changing any of them means a merge to `main` and the automatic redeploy that follows.
  Channel and role names are not secrets.

### Running locally with Docker

```shell
docker build --tag europython-discord .
docker run --rm \
    --env DISCORD_BOT_TOKEN=$DISCORD_BOT_TOKEN \
    --env PRETIX_TOKEN=$PRETIX_TOKEN \
    --env PORTAL_CONFERENCE=$PORTAL_CONFERENCE \
    europython-discord
```

The image runs as `nobody` and writes state to `/tmp`, mirroring the cabotage runtime.

## Deployment on a VPS (Ansible)

For the EuroPython conference, this bot is deployed on a VPS.
It uses Ansible to configure the VPS, and Docker Compose to run the bot.
The deployment process is executed via a GitHub Action.

Related files:

* In this repository:
    * [.github/workflows/deploy.yml](./.github/workflows/deploy.yml): GitHub Action
    * [ansible/deploy-playbook.yml](./ansible/deploy-playbook.yml): Ansible Playbook
    * [Dockerfile](./Dockerfile): Docker container recipe
    * [compose.yaml](./compose.yaml): Docker Compose recipe
    * [prod-config.toml](./prod-config.toml): Prod bot configuration
    * [workshops.toml](./workshops.toml): Workshops configuration
* On the VPS:
    * NOTE: Read-only files are in `/root`, Cache files created by the bot are in `/home/bot`
    * `/root/.secrets`: Contains `DISCORD_BOT_TOKEN`, `PRETIX_TOKEN` and `PORTAL_CONFERENCE`
    * `/root/livestreams.toml`: Livestream URL configuration
    * `/home/bot/registered_log.txt`: Registration log
    * `/home/bot/pretix_cache.json`: Pretix cache
    * `/home/bot/schedule_cache.json`: Program cache
