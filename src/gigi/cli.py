"""
Command-line interface for the Gigi Social Robot.

Commands:
    gigi start        Start the background daemon (Bluetooth + TCP server).
    gigi verify       Run hardware and cognitive subsystem tests.
    gigi calibrate    Run the interactive motor calibration wizard.
    gigi web          Start the web-based Activity Planner.
    gigi demo         Run a demonstration of robot capabilities.

Usage examples:
    Start the robot service:
        gigi start

    Verify all subsystems, or specify one or more subsystem names:
        gigi verify
        gigi verify all
        gigi verify <subsystem> [<subsystem> ...]

    Launch interactive motor calibration:
        gigi calibrate

    Start the web planner on the default port (5000) or a custom port:
        gigi web
        gigi web --port 8080
        gigi web --host 127.0.0.1 --port 8080 --debug

    Run the robot demonstration:
        gigi demo

Command-specific dependencies are imported lazily when their handlers run.
The web planner defaults to host 0.0.0.0, port 5000, and debug mode disabled.
Verification exits with status 0 on success or 1 on failure. Invoking the CLI
without a subcommand prints help and exits with status 1; invalid arguments
are handled by argparse, which normally exits with status 2.
"""

import sys
import argparse
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("gigi.cli")


def cmd_start(args):
    """Start the background robot daemon.

    Lazily imports the daemon entry point and invokes it to run the Bluetooth
    and TCP service. This handler does not explicitly set an exit code;
    exceptions or exits from the daemon propagate to the caller.

    Args:
        args (argparse.Namespace): Parsed CLI arguments. This command has no
            command-specific options and does not use the namespace.

    Returns:
        None: If the daemon entry point returns normally.
    """
    print("Starting Gigi Robot Service...")
    from gigi.core.daemon import main as daemon_main
    daemon_main()


def cmd_verify(args):
    """Run verification for the requested subsystems and exit.

    Lazily imports the verification runner. An empty subsystem list falls back
    to verifying all subsystems.

    Args:
        args (argparse.Namespace): Parsed CLI arguments with a ``subsystem``
            attribute containing zero or more subsystem names. The CLI default
            is ``["all"]``.

    Raises:
        SystemExit: With status 0 if verification succeeds, or status 1 if it
            fails. Exceptions from the verification runner propagate unchanged.
    """
    from gigi.verification.cli import run_verification
    targets = args.subsystem if args.subsystem else ["all"]
    success = run_verification(targets)
    sys.exit(0 if success else 1)


def cmd_calibrate(args):
    """Run the interactive motor calibration wizard.

    Lazily imports and invokes the hardware calibration entry point. This
    handler does not explicitly set an exit code; exceptions or exits from the
    wizard propagate to the caller.

    Args:
        args (argparse.Namespace): Parsed CLI arguments. This command has no
            command-specific options and does not use the namespace.

    Returns:
        None: If the calibration entry point returns normally.
    """
    from gigi.verification.hardware.calibrate_motors import main as calibrate_main
    calibrate_main()


def cmd_web(args):
    """Start the web-based Activity Planner.

    Lazily imports the web application and runs its server using the supplied
    host, port, and debug settings. This handler does not explicitly set an
    exit code; exceptions or exits from the server propagate to the caller.

    Args:
        args (argparse.Namespace): Parsed CLI arguments with ``host`` (str,
            default ``"0.0.0.0"``), ``port`` (int, default 5000), and ``debug``
            (bool, default False) attributes.

    Returns:
        None: If the web server returns normally.
    """
    print(f"Starting Gigi Web Activity Planner on port {args.port}...")
    from gigi.interaction.web.app import app
    app.run(host=args.host, port=args.port, debug=args.debug)


def cmd_demo(args):
    """Run a greeting and movement demonstration.

    Lazily imports the robot class, initializes the ``fuzzy`` character with
    wakeup enabled and activity ``"Demo"``, and requests a greeting with the
    ``wave_hello`` movement. This handler does not explicitly set an exit code;
    exceptions or exits from the robot operations propagate to the caller.

    Args:
        args (argparse.Namespace): Parsed CLI arguments. This command has no
            command-specific options and does not use the namespace.

    Returns:
        None: If the demonstration completes normally.
    """
    print("Running Gigi Capabilities Demo...")
    from gigi.core.robot import GigiRobot
    robot = GigiRobot(character_name="fuzzy", wakeup=True, activity="Demo")
    robot.run_character(
        viseme_data={"text": "Hello! I am Gigi the social robot.", "file": None},
        movement_data="wave_hello",
    )


def cmd_run(args):
    """Run Werewolf Peer or another registered interactive Gigi activity.

    Dependencies are imported lazily. Werewolf Peer prints its summary as JSON
    and exits successfully. Other registered activities run as scripts.
    Unknown activities print the available names and exit with status 1.
    """
    activity = args.activity.lower()
    if activity in ("werewolf_peer", "werewolf"):
        import json
        from gigi.activities.werewolf_peer.werewolf_peer import play_werewolf_peer

        summary = play_werewolf_peer(
            server_url=args.server_url,
            room_code=args.room_code,
            gigi_role=args.gigi_role,
            condition=args.condition,
            max_steps=args.max_steps,
            connect_gigi_hardware=args.connect_gigi_hardware,
            use_live_vlm=args.use_live_vlm,
            listen_live=args.listen_live,
            output_json=args.output_json,
        )
        print(json.dumps(summary, indent=2))
        sys.exit(0)

    import runpy
    from gigi.core.daemon import scan_files

    demos, _, _ = scan_files()
    info = demos.get(activity)
    if info is None:
        available = ", ".join(sorted(set(demos) | {"werewolf_peer"}))
        print(
            f"Unknown activity '{args.activity}'. Available activities: {available}",
            file=sys.stderr,
        )
        raise SystemExit(1)

    runpy.run_path(info["path"], run_name="__main__")


def main():
    """Parse command-line arguments and dispatch the selected command.

    Reads arguments from ``sys.argv`` and supports ``start``, ``verify``,
    ``calibrate``, ``web``, and ``demo``. Verification accepts zero or more
    subsystem names, defaulting to ``["all"]``. The web command accepts
    ``--host`` (default ``"0.0.0.0"``), ``--port`` (integer, default 5000),
    and ``--debug`` (disabled by default).

    Command handlers lazily import their dependencies only after dispatch.
    This function takes no arguments and does not import those dependencies
    itself.

    Returns:
        None: If the selected handler returns normally. Normal completion
            leaves the process with the default successful exit status.

    Raises:
        SystemExit: With status 1 after printing help if no command is given.
            Argument parsing exits with status 0 for requested help or status
            2 for invalid arguments. Verification exits with status 0 on
            success or 1 on failure. Handler exits propagate unchanged.
    """
    parser = argparse.ArgumentParser(description="Gigi Robot CLI")
    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # start
    parser_start = subparsers.add_parser("start", help="Start Gigi background daemon")
    parser_start.set_defaults(func=cmd_start)

    # verify
    parser_verify = subparsers.add_parser("verify", help="Verify hardware and AI subsystems")
    parser_verify.add_argument("subsystem", nargs="*", default=["all"], help="Subsystems to verify")
    parser_verify.set_defaults(func=cmd_verify)

    # calibrate
    parser_calib = subparsers.add_parser("calibrate", help="Calibrate robot motors")
    parser_calib.set_defaults(func=cmd_calibrate)

    # web
    parser_web = subparsers.add_parser("web", help="Start web activity planner")
    parser_web.add_argument("--host", default="0.0.0.0", help="Host address")
    parser_web.add_argument("--port", type=int, default=5000, help="Port number")
    parser_web.add_argument("--debug", action="store_true", help="Enable debug mode")
    parser_web.set_defaults(func=cmd_web)

    # demo
    parser_demo = subparsers.add_parser("demo", help="Run demonstration")
    parser_demo.set_defaults(func=cmd_demo)

    # run
    parser_run = subparsers.add_parser(
        "run", help="Run an interactive Gigi activity (e.g., werewolf_peer)"
    )
    parser_run.add_argument(
        "activity",
        default="werewolf_peer",
        nargs="?",
        help="Activity name (e.g., werewolf_peer, story_game, mastermind)",
    )
    parser_run.add_argument(
        "--server-url", default="embedded", help="WerewolfAppServer URL or embedded"
    )
    parser_run.add_argument(
        "--room-code", default="GIGI-STUDY", help="Werewolf room code"
    )
    parser_run.add_argument(
        "--gigi-role",
        default="Troublemaker",
        choices=["Troublemaker", "Robber", "Seer", "Werewolf"],
    )
    parser_run.add_argument("--condition", default="C3_Social_VLA_Fun_Gigi_Peer")
    parser_run.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Maximum discussion/polling steps",
    )
    parser_run.add_argument("--connect-gigi-hardware", action="store_true")
    parser_run.add_argument("--use-live-vlm", action="store_true")
    parser_run.add_argument("--listen-live", action="store_true")
    parser_run.add_argument("--output-json", default=None)
    parser_run.set_defaults(func=cmd_run)

    args = parser.parse_args()
    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
