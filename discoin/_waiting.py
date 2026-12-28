import asyncio
import time


def now() -> float:
    return time.monotonic()


async def wait(seconds: float) -> None:
    await asyncio.sleep(seconds)
