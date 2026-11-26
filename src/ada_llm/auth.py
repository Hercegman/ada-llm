"""API keys and tenant resolution.

A key identifies exactly one tenant. The tenant is never taken from the request
body, so a caller cannot ask for someone else's catalogue.

CLI: python -m ada_llm.auth {create-key|list-keys|revoke-key}
"""

import argparse
import hashlib
import secrets
import sys
from dataclasses import dataclass

import psycopg

from ada_llm.config import get_settings

KEY_PREFIX = "ada_"


@dataclass(frozen=True)
class TenantContext:
    tenant_id: int
    slug: str
    key_id: int | None = None


def hash_key(key: str) -> str:
    """Keys are long random strings, so a fast hash is enough. No salt or stretching
    is needed, unlike for passwords people choose."""
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> tuple[str, str]:
    """Return (key, prefix). The prefix is safe to store and show."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, key[:12]


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


async def resolve_key(conn: psycopg.AsyncConnection, key: str) -> TenantContext | None:
    """Find the tenant of a key. Works for the restricted role through ada_resolve_key."""
    if not key.startswith(KEY_PREFIX):
        return None
    cur = await conn.execute("SELECT * FROM ada_resolve_key(%s)", (hash_key(key),))
    found = await cur.fetchone()
    return TenantContext(found[1], found[2], found[0]) if found else None


async def scope_to_tenant(conn: psycopg.AsyncConnection, tenant_id: int) -> None:
    """Tell row-level security which tenant this connection may see."""
    await conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    await conn.commit()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ada_llm.auth", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-key", help="create a key, printed once")
    create.add_argument("--tenant", required=True)
    create.add_argument("--name", required=True, help="who will use it, for example bff")
    listing = sub.add_parser("list-keys", help="list keys without secrets")
    listing.add_argument("--tenant")
    revoke = sub.add_parser("revoke-key", help="revoke by prefix")
    revoke.add_argument("--prefix", required=True)
    return parser


def create_key(conn: psycopg.Connection, tenant: str, name: str) -> str | None:
    key, prefix = generate_key()
    cur = conn.execute(
        "INSERT INTO api_keys (tenant_id, name, prefix, key_hash) "
        "SELECT id, %s, %s, %s FROM tenants WHERE slug = %s RETURNING id",
        (name, prefix, hash_key(key), tenant),
    )
    return key if cur.fetchone() else None


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    with psycopg.connect(get_settings().database_url) as conn:
        if args.command == "create-key":
            key = create_key(conn, args.tenant, args.name)
            if key is None:
                print(f"No such tenant: {args.tenant}", file=sys.stderr)
                return 1
            print(key)
            print("Store it now. It is not shown again.", file=sys.stderr)
        elif args.command == "list-keys":
            rows = conn.execute(
                "SELECT t.slug, k.name, k.prefix, k.created_at::date, k.last_used_at::date, "
                "k.revoked_at IS NOT NULL FROM api_keys k JOIN tenants t ON t.id = k.tenant_id "
                "WHERE %(t)s::text IS NULL OR t.slug = %(t)s ORDER BY t.slug, k.id",
                {"t": args.tenant},
            ).fetchall()
            for slug, name, prefix, created, used, revoked in rows:
                state = "revoked" if revoked else "active"
                print(f"{slug}\t{name}\t{prefix}...\t{state}\tcreated {created}\tused {used}")
        else:
            cur = conn.execute(
                "UPDATE api_keys SET revoked_at = now() "
                "WHERE prefix = %s AND revoked_at IS NULL RETURNING id",
                (args.prefix,),
            )
            if not cur.fetchall():
                print(f"No active key with prefix {args.prefix}", file=sys.stderr)
                return 1
            print("Revoked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
