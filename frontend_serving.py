#!/usr/bin/env python3
"""Same-origin serving for the production React application."""

import json
import logging
from pathlib import Path

from flask import abort, current_app, jsonify, send_from_directory
from werkzeug.exceptions import NotFound

import timeutil


logger = logging.getLogger('dragoncp.frontend')
FRONTEND_DIST_DIR = Path(__file__).resolve().parent / 'frontend' / 'dist'


def serve_frontend(frontend_path: str, dist_dir: Path = FRONTEND_DIST_DIR):
    """Serve a built file or the SPA shell for an extensionless client route."""
    if frontend_path in {'api', 'socket.io'} or frontend_path.startswith(
        ('api/', 'socket.io/')
    ):
        abort(404)

    if not (dist_dir / 'index.html').is_file():
        logger.error('React frontend build is missing at %s', dist_dir)
        return jsonify({
            'status': 'error',
            'code': 'FRONTEND_BUILD_MISSING',
            'message': (
                'The React frontend has not been built. Run npm ci and npm run '
                'build in frontend/.'
            ),
        }), 503

    if frontend_path:
        try:
            response = send_from_directory(dist_dir, frontend_path)
            if frontend_path.startswith('assets/'):
                # send_from_directory applies no-cache by default, which beats
                # everything below it: the browser revalidates every asset on
                # every load. Hashed filenames make that revalidation pointless.
                response.cache_control.no_cache = None
                response.cache_control.public = True
                response.cache_control.max_age = 31536000
                response.cache_control.immutable = True
            return response
        except NotFound:
            # Missing asset-like paths should be real 404s. Only extensionless
            # navigation paths are TanStack Router routes that need the shell.
            if frontend_path.startswith('assets/') or Path(frontend_path).suffix:
                raise

    response = current_app.response_class(
        _shell_with_config(dist_dir / 'index.html'), mimetype='text/html')
    response.cache_control.no_cache = True
    return response


CONFIG_ELEMENT_ID = 'dragoncp-config'


def _shell_with_config(index_path: Path) -> str:
    """The SPA shell with the server's display rule placed inside it.

    A JSON data block, not a script that runs: the page reads it before its
    first render, so every time on screen follows the rule the backend
    declares (timeutil.DISPLAY_RULE) without a request or a copy of its own.
    """
    html = index_path.read_text(encoding='utf-8')
    payload = json.dumps({'time_rule': timeutil.display_rule()}).replace('<', '\\u003c')
    block = f'<script type="application/json" id="{CONFIG_ELEMENT_ID}">{payload}</script>'
    if '</head>' in html:
        return html.replace('</head>', f'{block}</head>', 1)
    return block + html
