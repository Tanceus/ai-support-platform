"""Operator commands, run with the owner role: python -m app.cli <command>"""

import argparse
import asyncio
import getpass

import asyncpg

from app.core.config import Settings, get_settings
from app.core.security import hash_password


async def _connect(settings: Settings) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_owner,
        password=settings.db_owner_password,
        ssl="require" if settings.db_ssl else None,
    )


async def provision(settings: Settings) -> None:
    """Enable login for the runtime roles and set their passwords."""
    conn = await _connect(settings)
    try:
        for role, password in (
            ("app_user", settings.db_app_password),
            ("worker_user", settings.db_worker_password),
            ("platform_user", settings.db_platform_password),
        ):
            # ALTER ROLE takes no parameters; format() quotes both values safely.
            statement = await conn.fetchval(
                "SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', $1::text, $2::text)",
                role,
                password,
            )
            await conn.execute(statement)
    finally:
        await conn.close()


async def create_platform_admin(settings: Settings, email: str, password: str) -> None:
    conn = await _connect(settings)
    try:
        await conn.execute(
            "INSERT INTO platform_admins (email, password_hash) VALUES ($1, $2)",
            email.lower(),
            await hash_password(password),
        )
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("provision")
    commands.add_parser("create-platform-admin").add_argument("email")
    args = parser.parse_args()
    settings = get_settings()
    if args.command == "provision":
        asyncio.run(provision(settings))
    else:
        password = getpass.getpass("Password (12 characters or more): ")
        if len(password) < 12:
            parser.error("The password is too short.")
        asyncio.run(create_platform_admin(settings, args.email, password))


if __name__ == "__main__":
    main()
