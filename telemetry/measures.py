#!/usr/bin/env python3
"""
Numbers that outlive their records: what is added up per day, and how.

A record's details go after `EVENT_DAYS`. What `MEASURED` names is kept for good in
`app_stat_day`: how often, how much, and how the values were spread. Only fixed words
and numbers get there, never a title, a path or an id, so the table stays small.

A spread is a few counters, not the values. Each counter covers a step of 19 percent
(2 to the power of 1/4), so a percentile read from it is right to about a tenth, for
milliseconds and for terabytes alike, and the counters of many days can be added.
"""

import math
import re
from typing import Any, Dict, Iterable, Mapping, NamedTuple, Optional, Tuple

#: Counters for each doubling of a value.
STEPS = 4
#: The counter of nothing at all: 0 bytes, 0 ms.
NOTHING = 'zero'
#: Below this a value counts as this small. Nothing here needs a millionth.
SMALLEST = -40

Spread = Dict[str, int]


def step_of(value: float) -> str:
    """The counter a value belongs to."""
    if value <= 0:
        return NOTHING
    return str(max(SMALLEST, math.ceil(round(math.log2(value) * STEPS, 9))))


def add_spread(into: Spread, more: Mapping[str, int], times: int = 1) -> Spread:
    """`more` added to `into`, or taken out again with `times=-1`."""
    for step, count in more.items():
        left = into.get(step, 0) + times * count
        if left > 0:
            into[step] = left
        else:
            into.pop(step, None)
    return into


def percentile(spread: Mapping[str, int], share: float, low: Optional[float] = None,
               high: Optional[float] = None) -> Optional[float]:
    """The value that `share` (0 to 1) of the values do not exceed, to about a tenth."""
    total = sum(spread.values())
    if total <= 0:
        return None
    wanted = max(1, math.ceil(share * total))
    seen = 0
    for step in sorted(spread, key=lambda key: -math.inf if key == NOTHING else int(key)):
        seen += spread[step]
        if seen >= wanted:
            found = 0.0 if step == NOTHING else 2 ** ((int(step) - 0.5) / STEPS)
            if low is not None:
                found = max(found, low)
            if high is not None:
                found = min(found, high)
            return round(found, 1) if found < 100 else float(round(found))
    return None


def percentiles(spread: Mapping[str, int], low: Optional[float] = None,
                high: Optional[float] = None) -> Dict[str, Optional[float]]:
    return {name: percentile(spread, share, low, high)
            for name, share in (('p50', 0.5), ('p95', 0.95), ('p99', 0.99))}


class Sum(NamedTuple):
    """
    Values added up: how many, their sum, the lowest, the highest, how they were spread.

    Values without a lowest and a highest: these two are no longer known. That stays so
    whatever is added, because a limit that may be wrong is worse than none.
    """
    n: int = 0
    total: float = 0
    low: Optional[float] = None
    high: Optional[float] = None
    spread: Spread = {}  # never changed in place

    def plus(self, more: 'Sum') -> 'Sum':
        ends = [part for part in (self, more) if part.spread]
        known = bool(ends) and all(part.low is not None and part.high is not None
                                   for part in ends)
        return Sum(self.n + more.n, self.total + more.total,
                   min(part.low for part in ends) if known else None,
                   max(part.high for part in ends) if known else None,
                   add_spread(dict(self.spread), more.spread))

    def minus(self, more: 'Sum') -> 'Sum':
        """Without the lowest and the highest: `more` may have been one of them."""
        return Sum(self.n - more.n, self.total - more.total, None, None,
                   add_spread(dict(self.spread), more.spread, -1))


def one(value: Optional[float] = None) -> Sum:
    """One value. None: it happened, and there is nothing to add up."""
    return Sum(1) if value is None else Sum(1, value, value, value, {step_of(value): 1})


class Measured(NamedTuple):
    #: Facts that say which kind of it this was. Fixed words of the code only: they
    #: are kept for good, and each combination is a row per day.
    by: Tuple[str, ...] = ()
    #: Facts that are added up.
    sums: Tuple[str, ...] = ()


#: What is kept for good of each record. One that is not here is only counted, by
#: outcome and kind of reason.
MEASURED: Dict[str, Measured] = {
    'app.started': Measured((), ('away_seconds',)),
    'app.stopped': Measured((), ('up_seconds',)),
    'records.lost': Measured(('why',), ('records', 'lines')),
    'sync.closed': Measured(('kind', 'source', 'media_type', 'state'), (
        'total_seconds', 'ready_seconds', 'safety_seconds', 'queue_seconds',
        'transfer_seconds', 'videos_planned', 'old_versions_moved',
        'webhooks', 'questions_to_sonarr')),
    'queue.waits': Measured(('for',)),
    'queue.promoted': Measured(('waited_for',), ('waited_seconds',)),
    'copy.started': Measured(('route', 'kind')),
    # By outcome too, so what a broken pass brought is never added to what a good one did.
    'copy.pass': Measured(('route',), ('bytes', 'file_bytes', 'network_bytes', 'seconds',
                                       'mb_per_second', 'files')),
    'copy.ended': Measured(('route', 'state'), (
        'seconds', 'bytes', 'good_pass_bytes', 'failed_pass_bytes', 'files', 'passes',
        'failed_passes', 'mb_per_second')),
    'copy.dry_run': Measured(('route',), ('took_ms',)),
    'login.opened': Measured(('how',)),
    'login.failed': Measured(('how', 'kind')),
    'route.chosen': Measured(('route',)),
    'fast_server.answer': Measured(('now',)),
    'activity.recorded': Measured(('action', 'by')),
    'track_edit.file': Measured(('how',), ('bytes',)),
    'track_edit.finished': Measured(('kind',), ('done', 'failed', 'skipped')),
    'media_tools.checked': Measured(('side',), ('seconds',)),
    'media_tools.read': Measured(('side', 'tool')),
    'media_tools.not_read': Measured(('side', 'tool')),
    'files.step': Measured(('action',), ('files', 'bytes')),
    'files.finished': Measured(('action',), ('done', 'failed', 'skipped', 'files', 'bytes')),
    'remote_space.item': Measured((), ('files', 'bytes', 'freed_bytes')),
    'remote_space.finished': Measured((), ('done', 'failed', 'skipped', 'freed_bytes')),
    'downloads.item': Measured(('client',), ('files', 'bytes', 'freed_bytes')),
    'downloads.finished': Measured((), ('done', 'failed', 'skipped', 'freed_bytes')),
    'downloads.measured': Measured((), ('files', 'seconds')),
    'downloads.client_changed': Measured(('now',)),
    'history.indexed': Measured((), ('done', 'failed', 'listed')),
    'history.fixed': Measured((), ('done', 'failed', 'fixed')),
    'titles.scanned': Measured((), ('done', 'failed')),
    'rename.webhook': Measured((), ('done', 'failed', 'skipped', 'changed', 'already_named', 'not_here')),
    'rename.finished': Measured(('asked_by',), ('done', 'failed')),
    'rename.undone': Measured((), ('done', 'failed')),
    'titles.checked': Measured(('asked_by',)),
    'explore.remote_read': Measured(('library',), ('files', 'seconds')),
    'explore.dry_run': Measured((), ('seasons', 'files')),
    'explore.plan_run': Measured(('operation',), ('done', 'failed', 'skipped')),
    'explore.repaired': Measured((), ('done', 'failed', 'replaced', 'removed')),
    'storage.level_changed': Measured(('disk', 'now')),
    'storage.not_read': Measured(('disk',)),
    'storage.read': Measured(('disk', 'from')),
    'live.closed': Measured(('transport', 'why'), ('open_seconds',)),
    'live.opened': Measured(('transport', 'how')),
    'web.refused': Measured(('request', 'status')),
    'web.failed': Measured(('request', 'status')),
    'browser.error': Measured(('kind',)),
    'integration.failed': Measured(('status',)),
    'integration.recovered': Measured((), ('down_seconds', 'failed_calls')),
    'prowlarr.searched': Measured(('state',), ('indexers_answered', 'indexers_failed', 'releases',
                                       'seconds')),
    'notification.sent': Measured(('about',), ('took_ms',)),
    'notification.not_sent': Measured(('about',)),
    'notification.dropped': Measured(('about',)),
    'alert.opened': Measured(('kind', 'severity')),
    'alert.repeated': Measured(('kind',)),
    'alert.kept_quiet': Measured(('kind',)),
    'alert.answered': Measured(('kind', 'action')),
    'alert.cause_ended': Measured(('kind',)),
    'jellyfin.scan_asked': Measured((), ('waited_seconds', 'asked_for_by_count')),
    'webhook.received': Measured(('source', 'event_type', 'answer')),
    'scanner.scan': Measured(('source', 'mode'), ('seconds', 'found', 'started', 'alerted',
                                                  'held_back', 'failed')),
    'scanner.decided': Measured(('source', 'action')),
    'scanner.title_asked': Measured(('source',), ('started',)),
    'job.finished': Measured(('job',), ('took_ms',)),
    'job.skipped': Measured(('job',)),
    # The Backup Engine's own list. What it did to files is in its closing record.
    'run.closed': Measured(('kind', 'state'), ('actual', 'failed', 'skipped', 'bytes',
                                               'seconds')),
}

#: The word for a value that is no fixed word, such as one a service made up.
OTHER = 'other'
#: `GET /api/things`, `sonarr_import`, or a few plain small words.
_WORD = re.compile(r'^(?:(?:[A-Z]{3,7} )?[\w.:$/<>{}*-]{1,80}|[a-z]{1,20}(?: [a-z_-]{1,20}){1,3})$')


def _word(value: Any) -> str:
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    text = str(value)
    return text if _WORD.match(text) else OTHER


def number(value: Any) -> Optional[float]:
    """A value that can be added up, or None. A true is not a 1."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def of(name: str, facts: Optional[Mapping[str, Any]]) -> Tuple[str, Dict[str, float]]:
    """Which kind of it this was, and the numbers that are kept for good."""
    measured = MEASURED.get(name)
    if measured is None or not facts:
        return '', {}
    kind = ' · '.join(_word(facts[key]) for key in measured.by if facts.get(key) not in (None, ''))
    return kind, {key: found for key in measured.sums
                  if (found := number(facts.get(key))) is not None}


def joined(parts: Iterable[str]) -> str:
    return ' · '.join(part for part in parts if part)
