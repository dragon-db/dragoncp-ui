# DragonCP React Frontend

Frontend client for DragonCP admin operations.

What to know before changing it: [the frontend page](../docs/areas/frontend.md). The map of
all pages is [docs/README.md](../docs/README.md).

## Working on it

```bash
npm install
npm run dev        # dev server, proxies /api to the local backend on :5050
npm run dev:prod   # same, but proxies to the production backend on :5000
npm run serve:prod # built files on :5181 — use this one on a phone
npm run build
npm run lint
```

Reach for `serve:prod` when you are testing on a phone. A dev server page
reloads itself whenever you switch back to the browser, because the dev client
answers its dropped websocket with `location.reload()`.
