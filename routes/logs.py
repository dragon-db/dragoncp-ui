#!/usr/bin/env python3
"""
The log, the story behind one job, the report, and errors that a page reports.

Reading is in `telemetry/log_files.py`, `chain.py` and `report.py`.
"""

import logging
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file

import timeutil
from auth import require_auth
from logging_setup import get_log_file_path, get_records_file_path
from telemetry import browser, chain, log_files, services
from telemetry.report import Report, as_text, reader


logs_bp = Blueprint("logs", __name__)
logger = logging.getLogger("dragoncp.routes.logs")

DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
MAX_ID = 120
#: The report compares with the period before, and hourly numbers are kept for a year.
MAX_REPORT_DAYS = 180


def _parse_limit(value: str) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return min(limit, MAX_LIMIT) if limit >= 1 else DEFAULT_LIMIT


@logs_bp.route("/logs", methods=["GET"])
@require_auth
def api_logs():
    level = (request.args.get("level") or "ERROR").strip().upper()
    if level != "ALL" and level not in log_files.LEVELS:
        level = "ERROR"
    service = (request.args.get("service") or "").strip()
    if service not in services.SERVICES:
        service = ""
    limit = _parse_limit(request.args.get("limit"))
    path = get_records_file_path()
    found = log_files.read(path, level=level, service=service, limit=limit,
                           search=request.args.get("search") or "",
                           job=(request.args.get("job") or "").strip()[:MAX_ID])
    changed = path.stat().st_mtime if path.is_file() else None
    return jsonify({
        "status": "success",
        "log_file": get_log_file_path().name,
        "level": level,
        "service": service,
        "limit": limit,
        "entries": found.entries,
        "looked_back_to": timeutil.to_wire(found.since),
        "everything": found.everything,
        "last_modified": timeutil.to_wire(datetime.fromtimestamp(changed).astimezone())
        if changed else None,
        "services": services.as_list(),
    })


@logs_bp.route("/logs/chain", methods=["GET"])
@require_auth
def api_logs_chain():
    """Everything recorded about one job and what it belongs to."""
    job = (request.args.get("id") or "").strip()
    if not job or len(job) > MAX_ID:
        return jsonify({"status": "error", "message": "Say which job"}), 400
    entries = chain.chain(_rows(), job)
    return jsonify({"status": "success", "id": job, "entries": entries,
                    "cut": len(entries) >= chain.MOST})


@logs_bp.route("/logs/report", methods=["GET"])
@require_auth
def api_logs_report():
    """How the app behaved: JSON for an AI, or `format=text` for a person."""
    try:
        days = float(request.args.get("days") or 7)
    except ValueError:
        days = 7.0
    days = min(MAX_REPORT_DAYS, days) if days > 0 else 7.0
    report = Report(_rows(), days=days, names=request.args.get("names") == "1",
                    version=(request.args.get("version") or "").strip() or None,
                    log_file=get_records_file_path()).build()
    if request.args.get("format") == "text":
        return Response(as_text(report), mimetype="text/plain")
    answer = jsonify({"status": "success", "report": report})
    if request.args.get("download") == "1":
        name = f"dragoncp-report-{datetime.now():%Y-%m-%d}.json"
        answer.headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return answer


def _rows():
    return reader(current_app.config["DATABASE_PATH"])


@logs_bp.route("/logs/download", methods=["GET"])
@require_auth
def api_logs_download():
    """The readable file, or with `for=programs` the one with every detail."""
    wanted: Path = (get_records_file_path() if request.args.get("for") == "programs"
                    else get_log_file_path())
    if not wanted.exists():
        return jsonify({"status": "error", "message": "Log file is not available."}), 404
    logger.info("The log file %s was downloaded", wanted.name)
    return send_file(wanted, as_attachment=True, download_name=wanted.name, mimetype="text/plain")


@logs_bp.route("/browser-errors", methods=["POST"])
@require_auth
def api_browser_error():
    """An open page says what broke in it."""
    if (request.content_length or browser.MAX_BYTES + 1) > browser.MAX_BYTES:
        return jsonify({"status": "error", "message": "Too long"}), 413
    sent = request.get_json(silent=True)
    if not isinstance(sent, dict):
        return jsonify({"status": "error", "message": "Nothing to write down"}), 400
    return jsonify({"status": "success", "saved": browser.reported(sent)})
