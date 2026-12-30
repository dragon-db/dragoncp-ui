# DragonCP Web UI

DragonCP copies new films and episodes from a rented remote server, where they
are downloaded, to the media server at home, where Jellyfin plays them. It runs
by itself from Sonarr and Radarr webhooks and keeps a record of every file.

Private software for one to three admins on one installation. Start with
[what DragonCP is for](docs/architecture/purpose.md): the two servers, the rules
that must hold, and the words used everywhere else.

## Access

- The whole app is behind its own sign-in.
- Sonarr and Radarr reach the webhook receivers over the private network only.

## Features

- 🎨 **Modern Dark Theme UI** - Beautiful, responsive design with dark theme
- 📱 **Mobile Friendly** - Optimized for both desktop and mobile devices
- 🔌 **SSH Connection Management** - Easy server connection with password or SSH key support
- 🎬 **Media Type Support** - Movies, TV Shows, and Anime
- 📁 **Folder Browsing** - Navigate through media folders and seasons
- 🎯 **Flexible Transfer Options**:
  - Sync entire folders/seasons
  - Manual episode selection and sync
  - Download single episodes
- 📊 **Real-time Transfer Monitoring** - Live progress updates and logs
- ⚙️ **Configuration Management** - Easy setup of paths and settings
- 🔄 **WebSocket Support** - Real-time communication for transfer updates
- 🐍 **Virtual Environment Support** - Automatic venv detection and creation
- 🗄️ **Database Persistence** - Transfer history and progress tracking
- 🔄 **Transfer Management** - Resume, cancel, and restart transfers
- 💾 **Disk Usage Monitoring** - Real-time storage space tracking

## Documentation

The docs are written for the AI agents that develop this app.

- [What DragonCP is for](docs/architecture/purpose.md): the two servers and the
  rules no change may break.
- [The map](docs/README.md): one short page for each part of the app.
- [The rules for every coding agent](AGENTS.md), and [the standard](docs/STANDARD.md) for
  docs and comments.

Every check in one command: `venv/bin/python scripts/check.py`. Releases, the test
instance and going back: [deploy](docs/operations/deploy.md).

## For whom

Written for one installation and its own folder layout. It is not made to be installed
anywhere else, and nothing in it is kept for that.
