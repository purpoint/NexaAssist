"""Rebuild knowledge-base vectors in the configured database and embedding space."""

import argparse
import asyncio

from app.db.engine import dispose_engine
from app.db.session import get_sessionmaker
from app.rag.factory import get_embedding_provider
from app.services.document import DocumentService


async def rebuild() -> None:
    embedder = get_embedding_provider()
    factory = get_sessionmaker()
    total = 0
    try:
        async with factory() as session:
            documents = DocumentService(session, embedder)
            while updated := await documents.reembed_batch():
                total += updated
                print(f"Re-embedded {total} chunks into {embedder.space_id}", flush=True)
    finally:
        await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    if not parser.parse_args().apply:
        parser.error("Pass --apply to write embeddings to the configured database")
    asyncio.run(rebuild())


if __name__ == "__main__":
    main()
