# SikkoMikkobot

Companion bot of an anarchist Discord server. No government simulation: no
moderation apparatus, no economy, no taxation, no citizenship pipeline, no
behavioral logging. One institution only: **each member holds one personal
voice room.** Ground-up, self-contained implementation with zero historical
baggage in the shipped tree.

Distributed under `UNLICENSE` (public domain). Self-hosting with your own
token is the intended mode of deployment.

## Design principles

- No roles checked, no onboarding, no identity gates. Everyone equal.
- Exactly one room per member, enforced by a database uniqueness constraint.
- Authority is scoped to the room: the owner governs their channel alone.
- Persistent state lives in SQLite (WAL); static settings in TOML; no JSON
  serialization islands.
- Default interface language is English. Communities switch per-guild via
  `/room locale`; catalogs are TOML files under `locales/`.
- Member-facing copy is kept formal. No chattiness in product strings.

## Architecture

| Layer | File | Responsibility |
|---|---|---|
| Entry point | `bot.py` | Bootstrap, extension loading, guild-scoped command sync |
| Configuration | `config.py`, `config.toml`, `.env` | Validated, clamped, single secret |
| Persistence | `storage.py` | Async SQLite: `rooms` (constrained), `meta` (KV) |
| Internationalization | `i18n.py`, `locales/*.toml` | Catalog lookup with default fallback, guild overrides in `meta` |
| Domain | `rooms/service.py` | Policies and guards; raises typed errors |
| Interface | `rooms/cog.py` | `/room` group, localized names, listeners |

No message capture, no usage journals, no profiling. Process diagnostics only.

## Commands

Canonical names are English; Turkish aliases ship through Discord-native
command localization and appear automatically for clients using Turkish.

| Command | Alias (tr) | Effect |
|---|---|---|
| `/room create [name]` | `/oda kur` | Establish your room. One per member, forever. |
| `/room delete` | `/oda sil` | Dismantle your room. |
| `/room rename <name>` | `/oda ad` | Rename your room. |
| `/room limit <1-99>` | `/oda limit` | Cap occupancy. |
| `/room lock` | `/oda kilit` | Toggle the entrance lock. |
| `/room permit <member>` | `/oda izin` | Grant entry. |
| `/room evict <member>` | `/oda yasak` | Disconnect and bar a member. |
| `/room revoke <member>` | `/oda cikar` | Withdraw a grant. |
| `/room transfer <member>` | `/oda devret` | Hand over ownership. |
| `/room status` | `/oda bilgi` | Show room state. |
| `/room locale [code]` | `/oda dil` | Switch guild interface language (persisted). |

Rooms deleted manually through the Discord client are reconciled by a
listener; the entitlement frees instantly.

Adding a language: copy `locales/en.toml` to `locales/<code>.toml`, translate
every value, restart. Register both in Discord's name localizations only when
adding commands (see `rooms/cog.py`).

## Setup

1. Python 3.12+, then `python -m venv .venv && .venv/bin/pip install -r requirements.txt`
2. `cp .env.example .env` and place your bot token under `DISCORD_TOKEN`.
3. `cp config.example.toml config.toml`, then set `guild_id`; point
   `category_id` at an existing category or leave `0` to let the bot create
   `category_name` on first room.
4. Grant the bot Manage Channels and Manage Roles in the target guild.
5. `.venv/bin/python bot.py`

## Verification

```bash
.venv/bin/python tests/smoke_test.py
```

## Experimental: assembly-driven maintainer daemon

The `unstable` branch hosts an opt-in system where the guild amends the bot
itself through votes. The flow:

1. `/propose open` opens a proposal (modal: title, body, kind `code` or `action`).
2. A public embed with persistent Aye/Nay buttons is posted. Any member votes.
3. When the aye count reaches the configured threshold (default 2/3 of
   non-bot members) the proposal is marked `passed`.
4. A background daemon polls for `passed` proposals. For `action` proposals it
   executes an allowlisted Discord call (ban, kick, timeout, announce). For
   `code` proposals it prepares an isolated git worktree, generates the diff
   via a Chutes-hosted model, runs the smoke tests inside the worktree, opens
   a **draft** pull request against `unstable`, and announces the PR link.
5. The human maintainer reviews the draft PR and merges on approval.

Activation requires `CHUTES_API_KEY` in `.env` and `[ai] enabled = true` in
`config.toml`. Without those the voting layer runs but the daemon sleeps.
