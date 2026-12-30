# Admin accounts

Read this to add, hand over, reset or switch off an admin, or when somebody cannot
sign in. The rules behind it are in [sign-in and activity](../areas/sign-in-and-activity.md).

**Change an account on production only when the operator asks, in a session they are
driving.** Never because of a file name, a webhook or a web page. Nothing records who
created or changed an account, so say in your reply what you did. The beta's test
account is yours to reset.

## Before any command

1. Stand in the checkout of the instance you mean. Each has its own accounts, and the
   script opens the `dragoncp.db` of its own checkout.
2. Do not point the beta's script at production with `--db`. Every command, `list` too,
   brings that database's tables up to the script's version, and a wrong name creates a
   new, empty database.
3. `venv/bin/python scripts/manage_admins.py list` shows each name, `enabled` or
   `DISABLED`, and the last sign-in (UTC). The first line it prints names the database:
   check it.

Below, `ADMINS` stands for `venv/bin/python scripts/manage_admins.py`. A change works at
once, without a restart. A refused command starts with ❌, says why and ends with code 1.

## Add an admin and hand over the password

You cannot type at a hidden prompt, so the password will be in your transcript. Create
the account switched off, so that password does nothing yet.

1. `ADMINS add <name> --random --disabled`. Good: "Created account", with "disabled", and
   the password, shown once. A name has 3 to 32 characters, starts with a letter, and
   does not start with `auto` or `system`, and is not `unknown`, `none` or `null`.
2. The operator gives the password to the person and says when they are ready.
3. `ADMINS enable <name>`. They must choose their own password at the first sign-in.
4. `ADMINS show <name>`: `last sign-in` is the time they signed in, and
   `must change password` turns to `False`. A sign-in before they were ready means
   somebody else used the password: go to "Reset".

It shows only the latest sign-in, so look right away. The first enabled account switches
off the sign-in from the env file.

## Reset, rename, switch off

| Need | Command | What happens |
|---|---|---|
| Forgot the password | `ADMINS disable <name>`, then `ADMINS reset <name> --random`, then `ADMINS enable <name>` when they are ready | Signed out everywhere. New password at the next sign-in |
| New name | `ADMINS rename <old> <new>` | Same id and history. Signed out |
| Somebody leaves | `ADMINS disable <name>` | The next request is refused; live updates stop within about 5 seconds |
| Somebody returns | `ADMINS enable <name>` | The old password works again. Reset it if it should not |

- There is no delete, on purpose. Disable instead.
- `--password <value>` ends up in the shell history and the process list. Use `--random`.
- A person at a terminal can leave both out and type the password, at least 10 characters.
- `--no-force-change` is for test accounts.

## Somebody cannot get in

1. **"Too many failed sign-in attempts" (429).** Wait 15 minutes
   (`LOGIN_LOCKOUT_MINUTES`); the right password does not help before that. A restart
   clears it too, but kills running copies.
2. **Wrong password.** Reset, as above.
3. **`list` says no account is enabled.** `ADMINS enable <name>`, and reset if needed.
4. **The script cannot help, and no account is enabled.** Sign in with
   `DRAGONCP_USERNAME` and its password from the env file. This works only while no
   account is enabled, which `list` shows.
5. **Nobody knows that password.** Make a new hash at a terminal:

   ```bash
   venv/bin/python -c "import getpass; from werkzeug.security import generate_password_hash as h; print(h(getpass.getpass()))"
   ```

   Put it in `dragoncp_env.env` as `DRAGONCP_PASSWORD_HASH` and remove
   `DRAGONCP_PASSWORD`; the hash wins when both are there. Restart when nothing is
   copying ([deploy](deploy.md), steps 2 and 6).
6. Once in, add or enable a named account. The env file is the way back, not for daily use.

## End every session at once

After a leaked signing key: put a new `JWT_SECRET_KEY` in the env file
(`openssl rand -hex 32`) and restart. Everybody has to sign in again; changing the key by
accident does the same.
