"""Acceso a Postgres: un pool asíncrono y dos helpers. SQL a mano, sin ORM."""
import os

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

# Por socket Unix con el usuario del sistema (peer). En producción: DATABASE_URL.
DSN = os.environ.get("DATABASE_URL", "dbname=conjuntos")

pool = AsyncConnectionPool(DSN, min_size=2, max_size=10, open=False,
                           kwargs={"row_factory": dict_row})


async def rows(sql, params=()):
    async with pool.connection() as c:
        return await (await c.execute(sql, params)).fetchall()


async def row(sql, params=()):
    async with pool.connection() as c:
        return await (await c.execute(sql, params)).fetchone()
