"""Serve the browser-based activity planner and its Flask REST API.

This module is the web entry point for Gigi's interaction-planning layer. It
connects the web UI to a shared :class:`LLMClient`, :class:`StrategyCatalog`, and
:class:`ActivityPlanner`. Planning requests use the configured language-model
backend and strategy catalog; this module does not directly control robot
hardware or execute the generated robot actions.

Routes:
    GET /:
        Render the activity-planner UI.
    GET /api/strategies:
        Return the available interaction strategies.
    POST /api/generate:
        Generate a plan from a JSON payload containing ``description``.
    POST /api/save:
        Save a nonempty JSON payload as ``activity_plan.json``.

Dependencies:
    Flask provides routing, JSON responses, and template/static-file serving.
    Flask-CORS enables cross-origin requests using its default configuration.
    The Gigi interaction components provide language-model access and planning.
    The UI requires ``templates/index.html`` and its associated static assets.
    Saving requires write access to the configured data directory, or to the
    current working directory when ``DATA_DIR`` is unavailable or ``None``.

Design:
    Components are initialized once at module import and shared by requests.
    Persistence deliberately uses a fixed filename to match the existing UI
    contract. Each successful save replaces the previous plan; it is not a
    versioned or concurrency-safe storage service.

    Running this file directly starts Flask's development server with debugging
    enabled on port 5000. Production deployments should use a WSGI server and
    provide appropriate authentication and cross-origin restrictions externally.

Example:
    Serve the application through Flask::

        flask --app gigi.interaction.web.app run --port 5000

    Generate a plan::

        curl -X POST http://localhost:5000/api/generate \\
            -H "Content-Type: application/json" \\
            -d '{"description": "A collaborative classroom activity"}'
"""

import os
import json
from pathlib import Path
from typing import Any, TypeAlias

from flask import (
    Flask,
    Response,
    request,
    jsonify,
    render_template,
    send_from_directory,
)
try:
    from flask_cors import CORS
except ImportError:
    CORS = lambda app: app

from gigi.interaction.llm.client import LLMClient
from gigi.interaction.strategies import StrategyCatalog
from gigi.interaction.planner import ActivityPlanner

# --- Optional persistence configuration ---

try:
    from gigi.core.config import DATA_DIR
except ImportError:
    # Allow the UI to run without the optional core data-directory setting.
    DATA_DIR = None


# --- Application and shared planning components ---

APIResponse: TypeAlias = Response | tuple[Response, int]

app: Flask = Flask(__name__, static_folder='static', template_folder='templates')
CORS(app)

# Reuse the configured client and catalog rather than rebuilding them per request.
llm_client: LLMClient = LLMClient()
catalog: StrategyCatalog = StrategyCatalog()
planner: ActivityPlanner = ActivityPlanner(llm_client, catalog)


# --- Web UI ---

@app.route('/')
def index() -> str:
    """Render the activity-planner web UI.

    HTTP:
        GET /. No request body is required.

    Args:
        None. Flask supplies the active request context.

    Returns:
        str: Rendered ``index.html`` content, served as HTML with HTTP 200.

    Raises:
        jinja2.TemplateNotFound: If ``templates/index.html`` is unavailable.
        jinja2.TemplateError: If template rendering fails.

    Example:
        Open ``http://localhost:5000/`` in a browser.
    """
    return render_template('index.html')


# --- Strategy and plan-generation API ---

@app.route('/api/strategies', methods=['GET'])
def get_strategies() -> Response:
    """Return the interaction strategies available to the planner.

    HTTP:
        GET /api/strategies. No request body is required.

    Args:
        None. Flask supplies the active request context.

    Returns:
        Response: HTTP 200 with a JSON array of strategy objects. Each object
        contains ``id``, ``name``, ``trigger``, ``target_soft_skills``,
        ``robot_actions``, and ``example_behaviors``. Field values retain the
        catalog's representations. An empty catalog produces ``[]``.

    Raises:
        Exception: Catalog-access or serialization failures propagate to
            Flask's error handling, normally resulting in HTTP 500.

    Example:
        Request ``GET /api/strategies`` to populate the UI's strategy list.
    """
    return jsonify([
        {
            "id": s.id,
            "name": s.name,
            "trigger": s.trigger,
            "target_soft_skills": s.target_soft_skills,
            "robot_actions": s.robot_actions,
            "example_behaviors": s.example_behaviors,
        }
        for s in catalog.get_all_strategies()
    ])


@app.route('/api/generate', methods=['POST'])
def generate_plan() -> APIResponse:
    """Generate an activity plan from the submitted description.

    HTTP:
        POST /api/generate with ``Content-Type: application/json``.

    Args:
        None. The request body is expected to be a JSON object containing
        ``description``, normally a nonempty string. For compatibility, this
        endpoint checks its truthiness but does not enforce a string type.

    Returns:
        Response | tuple[Response, int]: HTTP 200 with the JSON-serialized
        planner result when it is truthy; HTTP 400 with
        ``{"error": "Description is required"}`` when the description is
        missing or falsey; or HTTP 500 with
        ``{"error": "Failed to generate plan"}`` when the planner returns a
        falsey result.

    Raises:
        werkzeug.exceptions.HTTPException: Flask rejects malformed JSON or an
            unsupported content type according to the installed Flask version.
        AttributeError: A decoded body that lacks ``get`` cannot be read as a
            description object; the failure propagates to Flask.
        Exception: Planner and serialization failures propagate to Flask's
            error handling rather than being converted to the falsey-result
            error response.

    Example:
        Submit ``{"description": "Practice teamwork through a group puzzle"}``
        as the JSON request body.
    """
    data: Any = request.get_json(silent=True)
    if data is None or not isinstance(data, dict):
        return jsonify({"error": "Description is required"}), 400

    description: Any = data.get('description')
    if not description:
        return jsonify({"error": "Description is required"}), 400

    plan: Any = planner.generate_plan(description)
    if plan:
        return jsonify(plan)
    else:
        return jsonify({"error": "Failed to generate plan"}), 500


# --- Plan persistence API ---

@app.route('/api/save', methods=['POST'])
def save_plan() -> APIResponse:
    """Persist the submitted JSON payload as ``activity_plan.json``.

    HTTP:
        POST /api/save with ``Content-Type: application/json``.

    Args:
        None. The request body contains the plan to save. Any truthy decoded
        JSON value is accepted; no plan-schema validation is performed.
        Falsey values, including empty objects and arrays, are rejected.

    Returns:
        Response | tuple[Response, int]: HTTP 200 with ``status`` set to
        ``"success"``, a ``message`` naming the saved file, and ``path``
        containing its resolved absolute path. HTTP 400 returns
        ``{"error": "No data received"}`` for a falsey payload. Directory,
        path-resolution, serialization, and write failures return HTTP 500
        with ``{"error": "<exception message>"}``.

    Raises:
        werkzeug.exceptions.HTTPException: Request JSON parsing occurs before
            the persistence error handler. Flask therefore handles malformed
            JSON or unsupported content types according to its version.

    Notes:
        The destination is ``Path(DATA_DIR)`` when configured, otherwise
        ``Path.cwd()``. Missing directories are created before resolving the
        filename. Opening in write mode replaces any existing plan; writes
        are not atomic, and a failed write may leave an incomplete file.

    Example:
        Submit the JSON returned by ``POST /api/generate`` to
        ``POST /api/save``.
    """
    data: Any = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "No data received"}), 400

    try:
        # Preserve the configured-directory/current-directory fallback contract.
        save_dir: Path = Path(DATA_DIR) if DATA_DIR is not None else Path.cwd()
        save_dir.mkdir(parents=True, exist_ok=True)
        save_path: Path = (save_dir / 'activity_plan.json').resolve()

        # Retain the existing overwrite behavior and indented JSON format.
        with save_path.open('w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)

        return jsonify({
            "status": "success",
            "message": f"Plan saved to {save_path}",
            "path": str(save_path),
        })
    except Exception as e:
        # Convert persistence failures into the API's established error shape.
        return jsonify({"error": str(e)}), 500


# --- Local development entry point ---

if __name__ == '__main__':
    # The debug server is for local development, not production deployment.
    debug_mode = os.getenv('FLASK_DEBUG', '0').lower() in ('1', 'true', 'yes')
    app.run(debug=debug_mode, port=5000)
