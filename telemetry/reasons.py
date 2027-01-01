#!/usr/bin/env python3
"""
Why something was not done, as one of a few fixed words.

The sentence beside it is for a person and goes with its record. This word is what the
totals are kept under, so "how often was the disk full this year" has an answer. The
code that decides gives the word itself where it knows it; everything else is
recognised here, and what is not is `other`.
"""

import re
from typing import Optional, Tuple

OTHER = 'other'
_WORD = re.compile(r'^[a-z][a-z0-9_]{1,39}$')

#: The first one that fits. Ours first: a sentence of the app can quote a service.
_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ('test_mode', r'test mode|rehears'),
    ('login_refused', r'refuses? our login|login (?:was|is) refused|permission denied \([a-z,-]+\)|'
                      r'authentication fail|too many authentication|host key verif|'
                      r'rejected the (?:credentials|key)|wrong .{0,20}password'),
    ('database_busy', r'database (?:table )?is locked|database is busy'),
    ('disk_full', r'no space left|disk (?:is )?full|not enough (?:free )?space|quota exceeded'),
    ('rate_limited', r'rate.?limit|too many requests'),
    ('timeout', r'timed? ?out|did not answer within|no answer (?:in|after)|took too long'),
    ('no_answer', r'could not reach|not reach|no answer|does not answer|did not answer|unreachable|'
                  r'connection (?:refused|reset|closed|unexpectedly)|no route to host|'
                  r'could not resolve|network is'),
    ('server_error', r'server error|\b50\d\b'),
    ('no_permission', r'permission denied|not permitted|read-only file system|may not (?:read|write)'),
    ('watched', r'is watching|being watched|playback'),
    ('cancelled', r'cancel|stopped by|pressed stop|^stopped\b|was stopped|paused'),
    ('restart', r'restart|shut ?down'),
    ('switched_off', r'switched off|turned off|\bis off\b|disabled'),
    ('not_set_up', r'not configured|not set up|is not connected|no .{1,40} (?:is|are) set\b|no webhook'),
    ('needs_a_person', r'needs? a person|waiting for a person|manual sync|by hand'),
    ('busy', r'another (?:copy|run|sync|transfer|file manager)|in progress|is busy|in use|'
             r'still (?:running|stopping)|every slot|has not (?:ended|stopped)'),
    ('changed_meanwhile', r'changed (?:while|since|on the disk)|not as it was reviewed|moved on'),
    ('already_there', r'already (?:there|exists|here|has|named|alerted|backed|on its way)|up to date|'
                      r'nothing to (?:do|copy|change|sync)'),
    ('not_found', r'not found|no longer (?:exists|available|there)|does not exist|no such|is gone|missing'),
    ('copy_failed', r'rsync'),
)
_KNOWN = tuple((word, re.compile(pattern, re.I)) for word, pattern in _PATTERNS)


def kind_of(reason: Optional[str], code: Optional[str] = None) -> str:
    """The fixed word for a reason. Empty when there is none."""
    if code and _WORD.match(code):
        return code
    if not reason:
        return ''
    said = str(reason)[:600]
    return next((word for word, pattern in _KNOWN if pattern.search(said)), OTHER)


def of_status(status: Optional[int], error: Optional[str] = None) -> str:
    """The fixed word for an answer of an outside service that was not a good one."""
    if status is None:
        return kind_of(error) if kind_of(error) == 'timeout' else 'no_answer'
    if status in (401, 403):
        return 'login_refused'
    if status == 404:
        return 'not_found'
    if status == 429:
        return 'rate_limited'
    return 'server_error' if status >= 500 else 'request_refused'
