"""Rebuild and verify knowledge-base vectors in the configured database."""

import argparse
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models import DocumentChunk
from app.rag.embeddings import EmbeddingProvider
from app.rag.factory import get_embedding_provider
from app.services.document import DocumentService

# A single database-scoped lock for all target spaces.
REEMBED_LOCK = 724_516_377_248_093


class ReembedError(RuntimeError):
    """An operator must correct a backfill or cutover prerequisite."""


def require_expected_space(embedder: EmbeddingProvider, expected_space: str) -> None:
    if embedder.space_id != expected_space:
        raise ReembedError(
            f"Configured encoder uses {embedder.space_id}. Expected {expected_space}."
        )


@asynccontextmanager
async def protected_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    # Keep the lock in its own transaction so batch commits and transaction
    # pooling cannot release it or leave it on a borrowed server connection.
    async with engine.begin() as guard:
        locked = await guard.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": REEMBED_LOCK}
        )
        if not locked:
            raise ReembedError("Another embedding maintenance command holds the database lock.")
        async with AsyncSession(bind=engine, expire_on_commit=False) as session:
            yield session


async def rebuild(engine: AsyncEngine, embedder: EmbeddingProvider, expected_space: str) -> int:
    require_expected_space(embedder, expected_space)
    total = 0
    async with protected_session(engine) as session:
        documents = DocumentService(session, embedder)
        while updated := await documents.reembed_batch():
            total += updated
            print(f"Re-embedded {total} chunks into {expected_space}", flush=True)
    print(f"Backfill finished in {expected_space}. Chunks updated in this run: {total}.")
    return total


async def check(
    engine: AsyncEngine,
    embedder: EmbeddingProvider,
    expected_space: str,
    *,
    query: str,
    expected_document_id: UUID,
) -> None:
    require_expected_space(embedder, expected_space)
    async with protected_session(engine) as session:
        remaining = await session.scalar(
            select(func.count()).select_from(DocumentChunk)
            .where(DocumentChunk.embedding_space.is_distinct_from(expected_space))
        )
        if remaining:
            raise ReembedError(f"Cutover blocked. {remaining} chunks still need re-embedding.")
        hits = await DocumentService(session, embedder).search(query)
        if not any(hit.document_id == expected_document_id for hit in hits):
            raise ReembedError("Cutover blocked. The expected document was missing from the smoke query.")
    print(f"Cutover check passed for {expected_space}. All chunks match and the expected document ranked.")


async def run(args: argparse.Namespace) -> None:
    embedder = get_embedding_provider()
    require_expected_space(embedder, args.expected_space)
    database_url = get_settings().database_url
    if database_url is None:
        raise ReembedError("Set DATABASE_URL to the intended database before running embedding maintenance.")
    engine = create_async_engine(database_url.get_secret_value(), poolclass=NullPool)
    try:
        if args.apply:
            await rebuild(engine, embedder, args.expected_space)
        else:
            await check(
                engine, embedder, args.expected_space,
                query=args.query, expected_document_id=args.expected_document_id,
            )
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true", help="Rebuild vectors in the configured database")
    mode.add_argument("--check", action="store_true", help="Verify the corpus and smoke query before cutover")
    parser.add_argument("--expected-space", required=True, help="Exact space the configured encoder must use")
    parser.add_argument("--query", help="Known query used by --check")
    parser.add_argument("--expected-document-id", type=UUID, help="Document UUID expected by --check")
    args = parser.parse_args()
    if args.check and (not args.query or not args.query.strip() or args.expected_document_id is None):
        parser.error("--check requires a nonblank --query and --expected-document-id")
    if args.apply and (args.query is not None or args.expected_document_id is not None):
        parser.error("--query and --expected-document-id require --check")
    try:
        asyncio.run(run(args))
    except ReembedError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
