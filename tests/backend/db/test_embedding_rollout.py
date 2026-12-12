"""Exercise the operator workflow against PostgreSQL and pgvector."""

import asyncio
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.rag.embeddings import HashingEmbeddingProvider
from app.rag.reembed import REEMBED_LOCK, ReembedError, check, protected_session, rebuild
from app.services.document import DocumentService

from .conftest import alembic_config

pytestmark = pytest.mark.usefixtures("clean_tables")


class AlternateEncoder(HashingEmbeddingProvider):
    space_id = "fixture:alternate"

    def embed_one(self, _text: str) -> list[float]:
        return [1.0] + [0.0] * 383


def test_populated_upgrade_gates_cutover_and_restores_previous_vectors(test_database_url):
    config = alembic_config(test_database_url)
    previous = HashingEmbeddingProvider()
    target = AlternateEncoder()
    query = "Synthetic courier schedule"
    previous_vector = str(previous.embed_one(query))
    assert previous_vector != str(target.embed_one(query))

    async def seed_legacy():
        engine = create_async_engine(test_database_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                document_id = await connection.scalar(text(
                    "INSERT INTO documents (title, content) VALUES ('Handbook', :content) RETURNING id"
                ), {"content": query})
                chunk_id = await connection.scalar(text(
                    "INSERT INTO document_chunks (document_id, ordinal, content, embedding) "
                    "VALUES (:document_id, 0, :content, CAST(:embedding AS vector)) RETURNING id"
                ), {"document_id": document_id, "content": query, "embedding": previous_vector})
                legacy_value = await connection.scalar(text(
                    "SELECT embedding::text FROM document_chunks WHERE id=:chunk_id"
                ), {"chunk_id": chunk_id})
                return document_id, chunk_id, legacy_value
        finally:
            await engine.dispose()

    async def cutover(document_id, chunk_id, legacy_value):
        engine = create_async_engine(test_database_url, poolclass=NullPool)
        smoke = {"query": query, "expected_document_id": document_id}
        try:
            with pytest.raises(ReembedError, match="1 chunks still need"):
                await check(engine, target, target.space_id, **smoke)
            assert await rebuild(engine, target, target.space_id) == 1
            assert await rebuild(engine, target, target.space_id) == 0
            await check(engine, target, target.space_id, **smoke)
            async with engine.connect() as connection:
                after = await connection.scalar(text(
                    "SELECT embedding::text FROM document_chunks WHERE id=:chunk_id"
                ), {"chunk_id": chunk_id})
                assert after != legacy_value
            with pytest.raises(ReembedError, match="expected document was missing"):
                await check(engine, target, target.space_id, query=query, expected_document_id=uuid4())

            # Roll back the data on the upgraded schema before running older app code.
            assert await rebuild(engine, previous, previous.space_id) == 1
            await check(engine, previous, previous.space_id, **smoke)
            async with engine.connect() as connection:
                restored = await connection.scalar(text(
                    "SELECT embedding::text FROM document_chunks WHERE id=:chunk_id"
                ), {"chunk_id": chunk_id})
                assert restored == legacy_value
        finally:
            await engine.dispose()

    command.downgrade(config, "6229d20c7056")
    try:
        legacy = asyncio.run(seed_legacy())
        command.upgrade(config, "head")
        asyncio.run(cutover(*legacy))
    finally:
        command.upgrade(config, "head")


@pytest.mark.anyio
async def test_wrong_target_refused_before_database_access():
    with pytest.raises(ReembedError, match="Expected fixture:alternate"):
        await rebuild(None, HashingEmbeddingProvider(), AlternateEncoder.space_id)


@pytest.mark.anyio
async def test_maintenance_lock_survives_commit_and_releases_on_interruption(engine):
    alternate = AlternateEncoder()
    with pytest.raises(RuntimeError, match="simulated interruption"):
        async with protected_session(engine) as session:
            await session.execute(text("SELECT 1"))
            await session.commit()
            with pytest.raises(ReembedError, match="holds the database lock"):
                await rebuild(engine, alternate, alternate.space_id)
            raise RuntimeError("simulated interruption")
    assert await rebuild(engine, alternate, alternate.space_id) == 0


@pytest.mark.anyio
async def test_backfill_stops_writing_when_lock_connection_dies(engine, monkeypatch):
    previous = HashingEmbeddingProvider()
    target = AlternateEncoder()
    async with engine.begin() as connection:
        document_id = await connection.scalar(text(
            "INSERT INTO documents (title, content) VALUES ('Handbook', 'Routing') RETURNING id"
        ))
        await connection.execute(text(
            "INSERT INTO document_chunks (document_id, ordinal, content, embedding, embedding_space) "
            "SELECT :document_id, ordinal, 'Routing', CAST(:embedding AS vector), :space "
            "FROM generate_series(0, 1) AS ordinal"
        ), {"document_id": document_id, "embedding": str(previous.embed_one("Routing")),
            "space": previous.space_id})

    original_batch = DocumentService.reembed_batch
    lock_connection_dropped = False

    async def drop_lock_after_first_commit(service):
        nonlocal lock_connection_dropped
        updated = await original_batch(service, limit=1)
        if not lock_connection_dropped:
            assert updated == 1
            async with engine.begin() as connection:
                killed = await connection.scalar(text(
                    "SELECT pg_terminate_backend(pid, 5000) FROM pg_locks "
                    "WHERE locktype = 'advisory' AND granted AND objsubid = 1 "
                    "AND classid::bigint = :high AND objid::bigint = :low "
                    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
                ), {"high": REEMBED_LOCK >> 32, "low": REEMBED_LOCK & 0xffffffff})
                assert killed is True
            lock_connection_dropped = True
        return updated

    with monkeypatch.context() as patch:
        patch.setattr(DocumentService, "reembed_batch", drop_lock_after_first_commit)
        with pytest.raises(ReembedError, match="lost its database connection"):
            await rebuild(engine, target, target.space_id)

    async with engine.connect() as connection:
        spaces = list(await connection.scalars(text("SELECT embedding_space FROM document_chunks")))
    assert sorted(spaces) == sorted([target.space_id, previous.space_id])
    assert await rebuild(engine, target, target.space_id) == 1
