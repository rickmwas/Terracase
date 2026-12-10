"""One-off: drain all queued background jobs (dev helper)."""
import asyncio
import sys

from app.worker import process_next_job


async def main() -> None:
    processed = 0
    while await process_next_job():
        processed += 1
    print(f"Drained {processed} job(s).")


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
