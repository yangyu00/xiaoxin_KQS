import aiomysql


class AsyncGbaseDB:
    def __init__(self, db_name):
        self.config = {
            "host": "134.84.27.38",
            "port": 5258,
            "user": "operation",
            "password": "Pass1wd@EFB",
            "db": db_name,
            "charset": "utf8mb4",
            "cursorclass": aiomysql.DictCursor,
            "autocommit": True
        }
        self.pool = None

    async def create_pool(self):
        if not self.pool:
            self.pool = await aiomysql.create_pool(**self.config)
        return self.pool

    async def close(self):
        if self.pool:
            self.pool.close()
            await self.pool.wait_closed()


async def get_asyncDB(db_name):
    db_instance = AsyncGbaseDB(db_name)
    pool = await db_instance.create_pool()
    return pool, db_instance


class AsyncGbaseDB2:
    def __init__(self, db_name):
        self.config = {
            "host": "134.85.16.139",
            "port": 5258,
            "user": "busiopera",
            "password": "Busiopera#2025",
            "db": db_name,
            "charset": "utf8mb4",
            "cursorclass": aiomysql.DictCursor,
            "autocommit": True
        }
        self.pool = None

    async def create_pool(self):
        if not self.pool:
            self.pool = await aiomysql.create_pool(**self.config)
        return self.pool

    async def close(self):
        if self.pool:
            self.pool.close()
            await self.pool.wait_closed()


async def get_asyncDB2(db_name):
    db_instance = AsyncGbaseDB2(db_name)
    pool = await db_instance.create_pool()
    return pool, db_instance
