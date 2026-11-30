import argparse
import asyncio
import getpass
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.core.config import get_settings
from app.db.session import Database
from app.logstore.context import RequestContext, request_context
from app.logstore.pipeline import shutdown_logging
from app.logstore.setup import start_logging
from app.modules.users.service import create_user, get_user_by_email, reset_password, unlock_user


async def _with_session(action: Callable[[AsyncSession], Awaitable[None]]) -> None:
    db = Database(get_settings().database_url)
    try:
        async with db.session() as session:
            await action(session)
    finally:
        await db.dispose()


async def _create_admin(session: AsyncSession, email: str, password: str) -> None:
    await create_user(session, None, email=email, full_name="Administrator", role="admin", password=password)


async def _reset_password(session: AsyncSession, email: str, password: str) -> None:
    user = await get_user_by_email(session, email)
    await reset_password(session, None, user.id, password, None)
    await unlock_user(session, None, user.id, None)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    descriptions = {"create-admin": "create an admin user", "reset-password": "set a new temporary password"}
    for name, help_text in descriptions.items():
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--email", required=True)
        command.add_argument("--password", help="prompted when omitted")
    args = parser.parse_args()
    password = args.password or getpass.getpass("Temporary password: ")
    if not password:
        parser.error("password must not be empty")
    action = _create_admin if args.command == "create-admin" else _reset_password
    start_logging(get_settings())
    request_context.set(RequestContext(f"cli-{uuid.uuid4().hex}", "cli"))
    try:
        asyncio.run(_with_session(lambda session: action(session, args.email, password)))
    except ApiError as exc:
        parser.exit(1, f"error: {exc.detail}\n")
    finally:
        shutdown_logging()
    print(f"{args.command} done for {args.email}; a password change is required on next sign-in")


if __name__ == "__main__":
    main()
