# Settings: what to know before changing them

## What it is for

It decides where each setting is kept, who may change it and when a change takes
effect. An admin changes the everyday ones on the Settings page and sees the rest
there with a lock. What a setting does belongs to the page of its own area. The
settings of Discord, Sonarr, Radarr and the other linked services are kept with
those connectors, not here.

## How it flows

`settings_registry.py` has one row per setting. The row says which of two places
owns it:

| | Env file (`dragoncp_env.env`) | Database (`app_settings`) |
|---|---|---|
| Holds | The remote login, the seven media and backup paths, the disks, secrets, limits on who may connect, `TEST_MODE` | What an admin changes while the app runs |
| Changed by | Editing the file on the server, then a restart | The page. The next use sees it |
| Read | Once, at the start | Each time it is needed |

1. `SettingsService.get` answers for both. For a database setting: the saved row,
   else the env file, else the registry's default. For an env setting: the file,
   else the default.
2. At start, `adopt_env_defaults` copies an env value into the database for each
   database setting that has no row yet. From then on the env value does nothing.
3. A save goes through `set_many`, which checks all of it and then writes it in one
   transaction.

The env file is `dragoncp_env.env`, and `env_file.py` is its only reader. What
differs is who looks at a real environment variable, for instance from the service
file:

| Who | A real environment variable |
|---|---|
| `config.get`: paths, remote login and most other settings | Ignored |
| `env_flag` and the logging: `TEST_MODE`, `LOG_LEVEL` and the like | Wins. `app.py` copies the file in with `setdefault` |
| The signing keys, and who may send webhooks | Used when the file has none |

## Rules that must hold

1. The seven paths stay in the env file. The checks on where a sync, rename, repair
   or restore may write measure against them, through `get_destination_paths` or
   one library's own path. Editable from a browser, they would be no limit at all.
   (`test_the_path_boundary_stays_in_the_env_file`)
2. Passwords and signing keys stay in the env file, and are left out of what the
   page receives. Exception: the keys of linked services are in the
   `connector_secret` table. (`test_secrets_stay_in_the_env_file`,
   `test_env_secrets_are_not_sent_to_the_client_at_all`)
3. A database setting is read when it is used, never kept in memory. That is the
   reason it is in the database. (`test_a_db_setting_is_re_read_every_time`)
4. A saved empty value is an answer, not a missing one. A cleared address once came
   back from the env file and kept being used.
   (`test_a_value_can_be_deliberately_cleared`,
   `test_a_cleared_value_survives_a_restart`)
5. One bad value and nothing of the save is written. An unknown or env setting is
   only left out, and the rest is saved.
   (`test_nothing_is_written_when_any_value_in_the_payload_is_invalid`)
6. An env setting in a save is refused by name, never quietly accepted.
   (`test_a_save_that_touched_env_keys_says_which`)
7. A number out of range is moved to the nearest limit by the server. The limits are
   in the registry, so they hold for every caller.
   (`test_numbers_are_clamped_rather_than_rejected`)
8. `TEST_MODE` is read through `test_mode_enabled` and compared with nothing by
   hand. When the banner accepted `true` and the checks wanted `1`, the app
   announced test mode and copied and deleted for real.
   (`test_no_module_compares_test_mode_against_a_literal_again`)
9. The start-up log prints an env value only when the registry knows the setting and
   does not mark it secret or hidden. (`StartupLoggingTests`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Two places, one registry (DCP-37; date not recorded) | Background work has no browser, so it never saw settings kept per browser session. Sixteen looked editable and did nothing | A third place, in the browser session |
| Nothing in the app writes the env file | It is read once, so a write would disagree with the running app. The old writer also dropped every comment | `save_config` |
| Linked services keep their own settings (2.3.0) | Discord needs several destinations, and Sonarr and Radarr each want their own scan times | Five `DISCORD_*` settings |
| No switch for asking Sonarr whether a season is ready (2.3.0) | Whether Sonarr answers decides it. The waiting times are constants in the [sync engine](sync-engine.md) | Three `AUTOSYNC_GATE_*` settings |
| An env value is copied to the database once (`adopt_env_defaults`) | Otherwise moving a setting across changes behaviour the first time someone saves | |
| A failed copy at start does not stop the app | The env value is still the fallback | |

## Traps

- A value that holds a space and then `#` needs quotes, or the rest is a comment.
- `PORT` and `GUNICORN_*` cannot be set in the env file for the real service:
  Gunicorn reads its own settings before it loads the app. Set them in the service
  file.
- The other way round: a path or the remote login set in the service file is
  ignored. `config.get` never looks at the environment.
- A database setting that is still in the env file is dead text. Change it on the
  page.
- Several settings are missing from the registry, so the Settings page does not show
  them: `LOGIN_MAX_ATTEMPTS` and the two beside it, the logging keys,
  `DRAGONCP_LOG_FILE`, `FLASK_DEBUG`, `SOCKETIO_VERBOSE_LOGGING`, and those that
  cannot be in the env file.
- The page writes its own words for some settings, such as the fallback wait, so
  changing the registry's text does not change the screen. A setting that is not in
  `PLACED_KEYS` still shows, under Other settings on System.
- "The next use" has two surprises. `WEBSOCKET_TIMEOUT_MINUTES` applies to the next
  live connection, not to open ones. Switching automatic sync on does not release a
  batch that is already held: that takes another webhook for the folder, or Sync.
- The auto-delete settings of Backups are shown under Syncing for reading only. They
  are changed on the Backups page.
- `app_settings` also holds rows that are not settings: the last scan times
  (`AUTO_SCANNER_LAST_SCAN_` plus the service), and values of settings that are
  gone. Nothing cleans those up.
- `SSH_KEY_PATH` and `SSH_KNOWN_HOSTS_FILE` have limits of their own; see
  [remote connection](remote-connection.md).
- `TEST_MODE` left on in production looks healthy: copies report success and
  nothing arrives. What it covers is on the [testing](testing.md) page.
- `JWT_EXPIRY_HOURS` and `LOGIN_*` that are not a number above zero quietly use the
  default.

## Where to start

| To change | Read |
|---|---|
| Add a setting, move it, its limits and default | `settings_registry.py`: `SETTINGS`, `coerce`. One row stores it, checks it and shows it under Other settings. A place on a tab needs `PLACED_KEYS`; something that must happen on saving needs code in `api_config` (`app.py`), which runs nothing by itself |
| What wins, saving, copying in at start | `services/settings_service.py`: `get`, `set_many`, `adopt_env_defaults`, `describe` |
| Reading the env file | `env_file.py`; `config.py`: `get`, `get_destination_paths` |
| On/off switches from the environment | `env_flags.py`: `env_flag`, `test_mode_enabled` |
| The rows themselves | `models/settings.py`: `write_many` |
| The endpoints | `app.py`: `api_config`; `routes/webhooks.py` for the automatic sync switches |
| Where the page puts a setting | `frontend/src/components/settings/settings-model.ts` |

## Proof

`tests/test_settings_boundary.py`, and `TestModeFlagTests` in
`tests/test_test_mode_and_compaction.py`. The way `auth.py` reads its numbers is in
`AuthConfigParsingTests` in `tests/test_admin_accounts.py`.
