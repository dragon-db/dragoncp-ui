"""
What DragonCP says about itself: log lines, named records, numbers over time and
the report. Rules and reasons: `docs/areas/logs-and-records.md`.
"""

from telemetry.context import afresh, carry, working_on
from telemetry.jobs import job_ended, job_step
from telemetry.recorder import FAILED, OK, SKIPPED, event, event_later, tally

__all__ = ['FAILED', 'OK', 'SKIPPED', 'afresh', 'carry', 'event', 'event_later', 'job_ended',
           'job_step', 'tally', 'working_on']
