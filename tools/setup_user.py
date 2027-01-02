#!/usr/bin/env python3
"""
setup_user.py
~~~~~~~~~~~~~
Create or update admin users for the mempaper application.

Usage:
    python tools/setup_user.py              # interactive: list users, add/update one
    python tools/setup_user.py --list       # list existing users and exit
    python tools/setup_user.py --delete <username>  # remove a user
    python tools/setup_user.py --stdin      # non-interactive: read "username\\npassword" from stdin
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from managers.config_manager import ConfigManager
from managers.secure_password_manager import SecurePasswordManager


_PASSWORD_RULES = (
    (r'(?s).{16}', "at least 16 characters"),
    (r'[A-Z]', "an uppercase letter"),
    (r'[a-z]', "a lowercase letter"),
    (r'[0-9]', "a number"),
    (r'[^A-Za-z0-9]', "a special character"),
)
_PASSWORD_ATTEMPTS = 3


def _password_problem(password: str) -> str | None:
    """What a password is missing, None if it will do."""
    missing = [what for pattern, what in _PASSWORD_RULES if not re.search(pattern, password)]
    return f"Password needs: {', '.join(missing)}." if missing else None


def _ask(question: str, read=input) -> str:
    """Read an answer. Ctrl+C or the end of the input ends the program."""
    try:
        return read(question)
    except (EOFError, KeyboardInterrupt):
        print("\nAborted.")
        sys.exit(0)


def _confirm(question: str) -> None:
    """End the program unless the answer is yes."""
    if _ask(f"{question} [y/N]: ").strip().lower() != "y":
        print("Aborted.")
        sys.exit(0)


def _ask_password() -> str:
    """Read a password twice, until it meets the rules and both match."""
    for _ in range(_PASSWORD_ATTEMPTS):
        password = _ask("Password (min 16 chars, mixed case, number, special char): ", getpass.getpass)
        problem = _password_problem(password)
        if not problem and password != _ask("Confirm password: ", getpass.getpass):
            problem = "Passwords do not match."
        if not problem:
            return password
        print(problem)
    print("Too many failed attempts.")
    sys.exit(1)


def _get_managers():
    config_manager = ConfigManager()
    # Disable file watching — this is a standalone CLI script, not the running app
    config_manager.stop_file_watching()
    pm = SecurePasswordManager(config_manager)
    pm._migrate_to_multi_user()
    return config_manager, pm


def cmd_list(pm: SecurePasswordManager) -> None:
    users = pm.list_users()
    if not users:
        print("No users configured.")
    else:
        print(f"{len(users)} user(s) configured:")
        for name in users:
            print(f"  - {name}")


def cmd_create(pm: SecurePasswordManager) -> None:
    users = pm.list_users()
    if users:
        print(f"Existing users: {', '.join(users)}")
    print()

    username = _ask("Username: ").strip()
    if not username:
        print("Username cannot be empty.")
        sys.exit(1)
    if username in users:
        _confirm(f"User '{username}' already exists. Update password?")
    password = _ask_password()

    if pm.create_user(username, password):
        print(f"User '{username}' saved successfully.")
    else:
        print("Failed to save user.")
        sys.exit(1)


def cmd_create_noninteractive(pm: SecurePasswordManager, username: str, password: str) -> None:
    """Create a user non-interactively (called by install.sh via --stdin)."""
    if username in pm.list_users():
        print(f"User '{username}' already exists — skipping.")
        sys.exit(2)
    problem = _password_problem(password)
    if problem:
        print(problem, file=sys.stderr)
        sys.exit(1)
    if pm.create_user(username, password):
        print(f"User '{username}' created successfully.")
    else:
        print("Failed to create user.", file=sys.stderr)
        sys.exit(1)


def cmd_delete(pm: SecurePasswordManager, config_manager: ConfigManager, username: str) -> None:
    users = pm.list_users()
    if username not in users:
        print(f"User '{username}' not found. Existing users: {', '.join(users) or 'none'}")
        sys.exit(1)

    if len(users) == 1:
        print("Cannot delete the last user — the application would be inaccessible.")
        sys.exit(1)

    _confirm(f"Delete user '{username}'?")

    with config_manager.config_lock:
        u = dict(config_manager.config.get('admin_users') or {})
        u.pop(username, None)
        config_manager.config['admin_users'] = u
    config_manager.save_config()
    print(f"User '{username}' deleted.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Manage mempaper admin users"
    )
    parser.add_argument("--list", action="store_true", help="List configured users and exit")
    parser.add_argument("--delete", metavar="USERNAME", help="Delete a user")
    parser.add_argument("--stdin", action="store_true",
                        help="Non-interactive create: read 'username\\npassword' from stdin")
    args = parser.parse_args()

    config_manager, pm = _get_managers()

    if args.stdin:
        lines = sys.stdin.read().splitlines()
        username = lines[0].strip() if len(lines) > 0 else ''
        password = lines[1].strip() if len(lines) > 1 else ''
        if not username or not password:
            print("--stdin requires two lines: username\\npassword", file=sys.stderr)
            sys.exit(1)
        cmd_create_noninteractive(pm, username, password)
    elif args.list:
        cmd_list(pm)
    elif args.delete:
        cmd_delete(pm, config_manager, args.delete)
    else:
        cmd_create(pm)


if __name__ == "__main__":
    main()
