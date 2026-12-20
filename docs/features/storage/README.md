# Storage monitor

How full every disk is, on the media server and on the remote server, and who
gets told when one fills. Added in 2.4.0 (TASK-037).

The remote server filling to 100% stops its downloads and imports, and its own
disk API used to go down at the same moment. This reads the figure two ways so
it is never lost, and says so on Discord before the disk is full.

## What it reads

One scheduler job, **Storage check**, runs every 15 minutes and 45 seconds
after a start. It reads each disk once and stores the reading.

| Disk | How it is read |
| --- | --- |
| Local Disk 1 to 3 | The filesystem's own counters for `DISK_PATH_1..3` (what `df` reads). |
| Backup disk | The same, for `BACKUP_PATH`, only when it is on a different disk from the three above. |
| Remote server | Its disk API first (`DISK_API_ENDPOINT`). When that fails: `quota -w` over the shared SSH session. |

The remote figure is the account's **quota**, never `df`: the remote server's
disk is shared between accounts and `df` there reports the whole host.

Why the disk API goes first: one HTTPS call, no SSH login, and it also carries
the month's traffic. SSH is the fallback so that a normal day costs no logins
at all. The fallback uses the browse session Explore uses, with its rules: one
attempt per check, never a retry, and nothing at all while that session is
paused after a refused login. See
[never hammer the remote server](../explore/README.md).

Sizes are shown in binary units (GiB, TiB), the ones `df -h` and `quota` count
in. Before 2.4.0 the remote figure was multiplied by 1.074 and labelled "GB",
so it never matched what the remote server itself reported.

A page never asks a disk. The dashboard reads the stored figures, so opening
it reaches neither a disk nor the remote server. Readings are kept 90 days.

## On the dashboard

The **Storage** strip shows one cell per disk, plus **Remote traffic** when
the disk API has answered. Each cell: percent, bar, used and free, how the
remote figure was read ("via disk API" or "via SSH") and how long ago, a line
for the last 7 days, and "full in about N days" when the disk is filling (at
the last week's pace, shown up to 90 days).

A cell never disappears. Its three states:

| State | When | Looks like |
| --- | --- | --- |
| Live | Read in the last 45 minutes | Normal |
| Last known | The newest reading failed, or is older than 45 minutes | Amber, "last read 2 h ago" |
| Can't be read | No good reading in 24 hours | Red, with the reason in the pop-up |

The bar turns amber at the warning line and red at the critical line: the
same two numbers the alerts use.

**Details and alerts** (or any cell) opens the pop-up; on a phone it rises
from the bottom. It holds:

- every disk in full, with its mount point and device, the change over 24
  hours, and the reason when the last reading failed;
- **Read the disks now**: at most once a minute;
- the disk API's state and **Restart disk API**, which runs
  `DISK_API_RESTART_COMMAND` on the remote server over SSH and reads again 20
  seconds later;
- the alert settings below.

## Alerts

| Message | When | Pings |
| --- | --- | --- |
| Disk at the warning line | A disk reaches 90% | Always |
| Disk at the critical line | A disk reaches 95% | Always |
| Reminder | At each reminder time, while any disk is at or above the warning line | Always |
| Disk cannot be read | No reading for 30 minutes (remote: disk API and SSH both failing) | Always |
| Remote traffic nearly used up | The month's traffic reaches 90%. Once per period | Always |
| Disk API down | The disk API has not answered for 30 minutes; the figure is read over SSH | No |
| Back below the warning line | A disk recovers, or can be read again | No |

- A disk crossing a line is announced at once, one message per disk.
- **Reminders** go out at 09:00 and 18:00 by default, in the media server's
  time zone. One message lists every disk still over the line. A disk that
  crossed in the same check is not repeated in it.
- A disk leaves a band two points under its line (in at 90%, out below 88%),
  so one sitting on the line does not flap.
- The same conditions open an entry under Notifications → Alerts, which
  closes by itself on recovery. Dismissing it there does not stop the Discord
  reminders.
- Which band each disk is in and which reminder went out last are stored in
  the database. A restart or a deploy sends nothing twice. A reminder whose
  time passed more than 3 hours ago, because the app was down, is dropped.
- **Alerts only.** A full disk does not pause or refuse a sync.

### The ping is compulsory

The four messages marked "Always" ping on every send; the rule cannot be
changed on the Discord page (operator, 2026-12-06). Who is pinged:

1. whoever is chosen on that message's row under Discord → Routing;
2. else whoever its webhook pings;
3. else everyone saved under "who Discord can ping", so it cannot go out
   silently.

Which channel the messages go to is set on the same Routing table, like every
other message. A row can still be switched off there.

### Settings

In the pop-up, under **Alerts**. Saved at once, read on the next check.

| Setting | Default | Meaning |
| --- | --- | --- |
| Send storage alerts | on | Off: disks are still read and shown, nothing is announced |
| Warning line | 90% | 50 to 98 |
| Critical line | 95% | Always above the warning line |
| Traffic warning | 90% | Of the month's traffic |
| Reminder times | 09:00, 18:00 | Up to 6 a day; none means no reminders |
| Alerts per disk | on | Switch one disk off: still read and shown |

In the environment file: `DISK_PATH_1..3`, `DISK_API_ENDPOINT`,
`DISK_API_TOKEN`, `DISK_API_RESTART_COMMAND`. See
[configuration](../../reference/configuration.md).

## On a test instance

The monitor only reads, so it runs the same in test mode. Its Discord messages
end with "(Sent by the test instance.)". A test instance next to production
sends its own copy of every alert: switch **Send storage alerts** off on one
of them.

## Where the code is

| Part | File |
| --- | --- |
| The three readers | `services/storage/readers.py` |
| The check, bands, reminders, messages | `services/storage/service.py` |
| Readings and state | `models/storage.py` (`storage_reading`, `storage_state`) |
| API | `routes/storage.py` |
| Dashboard | `frontend/src/components/dashboard/storage-strip.tsx`, `storage-dialog.tsx`, `remote-breakdown.tsx` |
| Tests | `tests/test_storage.py` |

## Freeing remote space

Deleting from the remote server has its own page, **Library → Remote space**,
and two docs: [`remote-space.md`](remote-space.md) for seasons and films,
[`leftover-downloads.md`](leftover-downloads.md) for what qBittorrent and
SABnzbd still hold (2.4.1).

## Where the remote space went (2.4.1)

Under the strip, and in the pop-up, one bar splits the remote server's used
space: library only copy, library still seeding, leftover downloads, private
torrents, other downloads, everything else. It is measured every 6 hours while
a download client is connected, and the panel says how old the figure is. See
[leftover downloads](leftover-downloads.md#on-the-dashboard-where-the-remote-space-went).

When the remote disk is over its warning line, the alert and each reminder
also say how much the leftover downloads would free ("Can be freed").

## The media server's own files

Since 2.4.3 the files and folders in the three libraries can be cut, copied,
pasted, renamed, merged and deleted from Explore's **Local** view (the Remote |
Local switch on each Explore page): [`file-manager.md`](file-manager.md).
Files can also be uploaded there from a phone or computer:
[`uploads.md`](uploads.md).
