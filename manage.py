"""Command-line administration for the incident database.

    python manage.py init-db                       create tables
    python manage.py create-user USERNAME "Full Name" [--admin] [--email E]
    python manage.py set-password USERNAME
    python manage.py list-users
    python manage.py seed-demo                     sample tickets (empty database only)

Uses the same DATABASE_URL as the web app. Passwords are read without echo.
"""

import argparse
import getpass
import sys

from sqlalchemy import func, select

from incidents import db, security, service
from incidents.models import Ticket, User


def _password():
    pw = getpass.getpass("Password: ")
    if pw != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    return pw


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db")
    cu = sub.add_parser("create-user")
    cu.add_argument("username")
    cu.add_argument("full_name")
    cu.add_argument("--admin", action="store_true")
    cu.add_argument("--email")
    sp = sub.add_parser("set-password")
    sp.add_argument("username")
    sub.add_parser("list-users")
    sub.add_parser("seed-demo")
    args = p.parse_args(argv)

    db.configure()
    if not db.ensure_ready():
        sys.exit("Database is not reachable. Check DATABASE_URL.")

    try:
        with db.session_scope() as s:
            if args.cmd == "init-db":
                print("Tables are ready.")
            elif args.cmd == "create-user":
                u = service.create_user(s, args.username, args.full_name, _password(),
                                        "admin" if args.admin else "engineer", args.email)
                security.record(s, "user_created", "success", "Create user (command line)", actor="cli",
                                target=u.username, details=f"Created {u.role} account with manage.py")
                print(f"Created {u.role} '{u.username}'.")
            elif args.cmd == "set-password":
                u = s.scalar(select(User).where(func.lower(User.username) == args.username.lower()))
                if u is None:
                    sys.exit("No such user.")
                service.set_password(u, _password())
                security.record(s, "password_reset", "success", "Reset password (command line)", actor="cli",
                                target=u.username, details="Password reset with manage.py; existing sessions signed out")
                print("Password updated.")
            elif args.cmd == "list-users":
                for u in service.list_engineers(s, include_inactive=True):
                    print(f"{u.id:>4}  {u.username:<20} {u.role:<9} {'active' if u.is_active else 'inactive':<9} {u.full_name}")
            elif args.cmd == "seed-demo":
                if s.scalar(select(func.count()).select_from(Ticket)):
                    sys.exit("Tickets already exist; demo data is only loaded into an empty database.")
                from incidents.demo import seed
                seed(s)
                print("Demo tickets created.")
    except service.ServiceError as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
