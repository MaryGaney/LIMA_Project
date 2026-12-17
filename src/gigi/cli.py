"""
Command-line interface for the Gigi Social Robot.

Commands:
    gigi start        Start the background daemon (Bluetooth + TCP server).
    gigi verify       Run hardware and cognitive subsystem tests.
    gigi calibrate    Run the interactive motor calibration wizard.
    gigi demo         Run a demonstration of robot capabilities.
    gigi virtual      Start the Virtual Robot Console (test activities without hardware).
    gigi run          Run one activity in this terminal (for example mentor_checkin).
    gigi lima         Start the LIMA web app (student check-ins + mentor/staff portal).
    gigi lima-user    Manage LIMA staff accounts.

Usage examples:
    Start the robot service:
        gigi start

    Verify all subsystems, or specify one or more subsystem names:
        gigi verify
        gigi verify all
        gigi verify <subsystem> [<subsystem> ...]

    Launch interactive motor calibration:
        gigi calibrate

    Run the robot demonstration:
        gigi demo

Command-specific dependencies are imported lazily when their handlers run.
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


def cmd_virtual(args):
    import os

    os.environ["GIGI_VIRTUAL"] = "1"
    from gigi.virtual.console.app import main as console_main

    console_main(host=args.host, port=args.port, activity=args.activity, open_browser=not args.no_browser)


def cmd_lima(args):
    from gigi.mentor.portal.app import main as lima_main

    lima_main(host=args.host, port=args.port, virtual=args.virtual)


def cmd_lima_user(args):
    import getpass

    from gigi.mentor.store import MentorStore

    store = MentorStore()
    if args.action == "list":
        for u in store.list_staff():
            print(f"{u['id']:>3}  {u['username']:<20} {u['role']:<7} {'active' if u['active'] else 'deactivated'}")
        return
    if not args.username:
        sys.exit("username is required")
    password = getpass.getpass(f"Password for {args.username} (10+ characters): ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    if args.action == "add":
        store.add_staff(args.username, args.name or args.username, args.role, password)
        print(f"Added {args.role} '{args.username}'.")
    elif args.action == "passwd":
        match = [u for u in store.list_staff() if u["username"] == args.username.lower()]
        if not match:
            sys.exit("No such user.")
        store.set_staff_password(match[0]["id"], password)
        print("Password changed.")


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
    robot = GigiRobot(wakeup=True, activity="Demo")
    robot.run_character(
        viseme_data={"text": "Hello! I am Gigi the social robot.", "file": None},
        movement_data="wave_hello",
    )


def cmd_run(args):
    """Run a registered Gigi activity as a script in this process.

    Unknown activities print the available names and exit with status 1.
    """
    activity = args.activity.lower()
    import runpy
    from gigi.core.daemon import scan_files

    demos, _, _ = scan_files()
    info = demos.get(activity)
    if info is None:
        available = ", ".join(sorted(demos))
        print(
            f"Unknown activity '{args.activity}'. Available activities: {available}",
            file=sys.stderr,
        )
        raise SystemExit(1)

    runpy.run_path(info["path"], run_name="__main__")


def main():
    """Parse command-line arguments and dispatch the selected command.

    Reads arguments from ``sys.argv`` and supports ``start``, ``verify``,
    ``calibrate``, ``virtual``, ``lima``, ``lima-user``, ``demo``, and ``run``.
    Verification accepts zero or more subsystem names, defaulting to ``["all"]``.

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

    # virtual
    parser_virtual = subparsers.add_parser("virtual", help="Start the Virtual Robot Console (no hardware needed)")
    parser_virtual.add_argument("--host", default="127.0.0.1", help="Host address (keep localhost)")
    parser_virtual.add_argument("--port", type=int, default=5050, help="Port number")
    parser_virtual.add_argument("--activity", default=None, help="Activity to start immediately, e.g. mentor_checkin_monthly_checkin")
    parser_virtual.add_argument("--no-browser", action="store_true", help="Do not open a browser window")
    parser_virtual.set_defaults(func=cmd_virtual)

    # lima web app
    parser_lima = subparsers.add_parser("lima", help="Start the LIMA web app (check-ins + mentor portal)")
    parser_lima.add_argument("--host", default="127.0.0.1", help="Use 0.0.0.0 on the robot to serve the LAN")
    parser_lima.add_argument("--port", type=int, default=5080, help="Port number")
    parser_lima.add_argument("--virtual", action="store_true", help="Start check-ins on the Virtual Robot Console")
    parser_lima.set_defaults(func=cmd_lima)

    parser_lu = subparsers.add_parser("lima-user", help="Manage LIMA staff accounts")
    parser_lu.add_argument("action", choices=["add", "passwd", "list"])
    parser_lu.add_argument("username", nargs="?")
    parser_lu.add_argument("--role", choices=["mentor", "staff", "admin"], default="mentor")
    parser_lu.add_argument("--name", help="Display name")
    parser_lu.set_defaults(func=cmd_lima_user)

    # demo
    parser_demo = subparsers.add_parser("demo", help="Run demonstration")
    parser_demo.set_defaults(func=cmd_demo)

    # run
    parser_run = subparsers.add_parser("run", help="Run a Gigi activity in this terminal (e.g., mentor_checkin)")
    parser_run.add_argument("activity", help="Activity name (e.g., mentor_checkin, alive_mode)")
    parser_run.set_defaults(func=cmd_run)

    args = parser.parse_args()
    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
