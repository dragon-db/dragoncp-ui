# A public address

Read this before you give production a public address or change one, when the page works
at home but not from outside, or to check that a stranger cannot start a sync. The beta
never gets one.

**Never write such an address down,** here or anywhere else. Below, `$PUBLIC` stands for it,
as `https://` plus the name, without a slash at the end. It belongs in `CORS_ORIGINS` in
the production env file, and in no other place. `AGENTS.local.md` has the rest.

## How a request arrives

Public name → a tunnel → its service on this machine → `http://localhost:5000` → the app.

- One port carries `/`, `/api` and `/socket.io`. A public page with a private API is not
  possible: the visitor's browser is what calls the API.
- Which name goes to which port is set in the provider's dashboard, not in a file here.
  Only the operator can change it.
- Everything from a tunnel reaches the app as this machine's own address. So that
  address must never be trusted, and `ProxyFix` must not be added.

## What must be set

In production's `dragoncp_env.env`. It is read once, so restart afterwards when nothing
is copying ([deploy](deploy.md), "Put it on production", steps 2 and 6).

| Setting | Value | If it is wrong |
|---|---|---|
| `CORS_ORIGINS` | Every address the app is opened at, exactly as in the browser. The public one without a port | The page loads, but live updates connect and drop again and again, with a bare 400 and no CORS message |
| `WEBHOOK_ALLOWED_IPS` | The whole range of the private network, not one machine | Too narrow: syncs silently stop starting. Too wide, or this machine's own address: strangers can start them |
| `DRAGONCP_PASSWORD_HASH` | A hash, and no `DRAGONCP_PASSWORD` beside it | |
| `TEST_MODE` | `0` | Syncs only rehearse |

Also: at least one enabled [named account](accounts.md). Port 5000 must answer from
outside only through a tunnel.

## Check it

Run these on this machine, first with `T=http://localhost:5000`, then with `T=$PUBLIC`.

1. **The tunnel runs.** `systemctl is-active <its service>` says `active`.
2. **Live updates.**

   ```bash
   for o in "$PUBLIC" https://not-listed.example; do
     curl -sS -o /dev/null -w '%{http_code}\n' -H "Origin: $o" \
       "$T/socket.io/?EIO=4&transport=polling"
   done
   ```

   Good: 401, then 400. 401 only says "sign in first". First line 400: the address is
   missing from `CORS_ORIGINS` or written differently.
3. **The receivers refuse a stranger.**

   ```bash
   for r in movies series anime; do
     curl -sS -X POST -H 'Content-Type: application/json' -d '{"eventType":"Test"}' \
       "$T/api/webhook/$r"; echo
   done
   ```

   Good: `WEBHOOK_IP_REJECTED` three times (`WEBHOOK_AUTH_FAILED` if `WEBHOOK_SECRET` is
   set too). Bad: "TEST webhook received". Then correct `WEBHOOK_ALLOWED_IPS` and restart
   at once. Always send `Test`: it stores nothing if it does get in.
4. **The Seerr receiver** has its own password. `curl -sS -X POST "$T/api/webhook/seerr"`
   must answer with an error, 401 or 403.
5. **The rest wants a sign-in.**
   `curl -sS -o /dev/null -w '%{http_code}\n' "$T/api/runtime/status"` says 401. What is
   open on purpose stands at the top of
   [the endpoint list](../generated/endpoints.md).
6. **Port 5000 is closed from outside.** You cannot see this from here. Ask the operator
   to open this network's public address with `:5000` on a phone without wifi and without
   the private network. Good: no answer.

## When the address changes

1. The operator adds the new name in the provider's dashboard, to `http://localhost:5000`.
2. Add the new address to `CORS_ORIGINS`. Leave the old one until the end.
3. Restart production, then do checks 2 and 3 with the new `$PUBLIC`.
4. Discord messages link to the app: ask the operator to change **App URL** in
   Integrations, Discord, if the old address is there.
5. Everybody signs in again: a browser keeps the sign-in per address.
6. Remove the old name from `CORS_ORIGINS` and restart once more. The operator removes it
   in the dashboard.

No new build is needed. The page uses the address it was opened at, so leave
`VITE_API_URL` and `VITE_WS_URL` unset.

## When it fails only from outside

| You see | Do |
|---|---|
| An error page of the provider, while `localhost:5000` answers 200 | Check 1. If the service is active, the operator looks at the route in the dashboard |
| The provider's page about a timeout | The request took longer than the tunnel waits, see [runtime](../areas/runtime.md) |
| "Live updates" come and go | Check 2 |
| An old version of the page | Something other than production answers. Find what listens on the port the tunnel uses |
