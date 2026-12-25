import asyncio
import logging
from datetime import UTC, datetime

import alembic.command
import alembic.config
from sqlalchemy import JSON, Index, UniqueConstraint, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app import config

logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

DATABASE_URL = (
    f"postgresql+asyncpg://{config.DB_USER}:{config.DB_PASS}@{config.DB_HOST}:{config.DB_PORT}/{config.DB_NAME}"
)
engine = create_async_engine(DATABASE_URL)
Session = async_sessionmaker(engine, expire_on_commit=False)

CHECK_BUSY = ("running", "repulling")


def utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Posts(Base):
    __tablename__ = "posts"
    __table_args__ = (
        UniqueConstraint("source", "source_post_id"),
        UniqueConstraint("szurubooru_post_id"),
        Index("ix_posts_source_parent_post_id", "source", "parent_post_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    status: Mapped[str] = mapped_column()
    source: Mapped[str] = mapped_column()
    source_post_id: Mapped[int] = mapped_column()
    szurubooru_post_id: Mapped[int] = mapped_column(nullable=True)
    md5: Mapped[str] = mapped_column(index=True)
    image_url: Mapped[str] = mapped_column()
    parent_post_id: Mapped[int] = mapped_column(nullable=True)
    links_pending: Mapped[bool] = mapped_column(default=False)


class Tags(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("tag"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    tag: Mapped[str] = mapped_column()


class Runs(Base):
    __tablename__ = "runs"
    __table_args__ = (UniqueConstraint("uuid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    uuid: Mapped[str] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    source: Mapped[str] = mapped_column()
    tags: Mapped[str] = mapped_column(nullable=True)
    blacklist_tags: Mapped[str] = mapped_column(nullable=True)
    rating: Mapped[str] = mapped_column(nullable=True)
    post_limit: Mapped[int] = mapped_column(nullable=True)
    total: Mapped[int] = mapped_column(nullable=True)
    processed: Mapped[int] = mapped_column(nullable=True)
    skipped: Mapped[int] = mapped_column(nullable=True)
    failed: Mapped[int] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column()
    finished_at: Mapped[datetime] = mapped_column(nullable=True)
    log: Mapped[list] = mapped_column(JSON, nullable=True)
    failed_posts: Mapped[list] = mapped_column(JSON, nullable=True)
    schedule_id: Mapped[int] = mapped_column(nullable=True)
    retry_of: Mapped[int] = mapped_column(nullable=True)


class Schedules(Base):
    __tablename__ = "schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    source: Mapped[str] = mapped_column()
    tags: Mapped[str] = mapped_column()
    blacklist_tags: Mapped[str] = mapped_column()
    rating: Mapped[str] = mapped_column(nullable=True)
    post_limit: Mapped[int] = mapped_column()
    interval_hours: Mapped[int] = mapped_column()
    enabled: Mapped[bool] = mapped_column(default=True)
    last_run_at: Mapped[datetime] = mapped_column(nullable=True)


class IntegrityChecks(Base):
    __tablename__ = "integrity_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    status: Mapped[str] = mapped_column()
    report: Mapped[dict] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(nullable=True)


class SavedSetting(Base):
    __tablename__ = "settings"

    name: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column()


async def migrate():
    await asyncio.to_thread(alembic.command.upgrade, alembic.config.Config("alembic.ini"), "head")


async def close_db():
    await engine.dispose()


async def ping():
    async with Session() as session:
        await session.execute(text("SELECT 1"))


async def get_settings():
    async with Session() as session:
        return {row.name: row.value for row in (await session.execute(select(SavedSetting))).scalars()}


async def save_settings(changes):
    async with Session.begin() as session:
        for name, value in changes.items():
            if value is None:
                await session.execute(delete(SavedSetting).where(SavedSetting.name == name))
            else:
                await session.merge(SavedSetting(name=name, value=value))


async def has_row(table, *conditions):
    async with Session() as session:
        return (await session.execute(select(table.id).where(*conditions).limit(1))).first() is not None


async def write(statement):
    async with Session() as session:
        await session.execute(statement)
        await session.commit()


async def post_exists(source, source_post_id):
    return await has_row(Posts, Posts.source == source, Posts.source_post_id == source_post_id)


async def md5_exists(md5):
    return await has_row(Posts, Posts.md5 == md5)


async def booru_post_for_md5(md5):
    query = select(Posts.szurubooru_post_id).where(Posts.md5 == md5, Posts.szurubooru_post_id.is_not(None)).limit(1)
    async with Session() as session:
        return await session.scalar(query)


async def tag_exists(tag_name):
    return await has_row(Tags, Tags.tag == tag_name)


async def claim_post(source, source_post_id, md5, image_url, status, parent_post_id=None):
    claim = (
        pg_insert(Posts)
        .values(
            source=source,
            source_post_id=source_post_id,
            md5=md5,
            image_url=image_url,
            status=status,
            parent_post_id=parent_post_id,
            links_pending=True,
        )
        .on_conflict_do_nothing(index_elements=["source", "source_post_id"])
        .returning(Posts.id)
    )
    async with Session() as session:
        result = await session.execute(claim)
        await session.commit()
        return result.scalar_one_or_none()


async def release_claims(post_ids):
    """Delete the claims that never got anywhere, and return their ids at the source."""
    if not post_ids:
        return []
    release = delete(Posts).where(Posts.id.in_(post_ids), Posts.status == "queued").returning(Posts.source_post_id)
    async with Session() as session:
        released = (await session.scalars(release)).all()
        await session.commit()
        return released


async def release_stale_claims():
    await write(delete(Posts).where(Posts.status.in_(("queued", "failed"))))


async def mark_interrupted_work():
    await write(update(Runs).where(Runs.status == "running").values(status="interrupted"))
    await write(
        update(IntegrityChecks)
        .where(IntegrityChecks.status.in_(CHECK_BUSY))
        .values(status="error", error="Interrupted by a restart")
    )


async def count_tags():
    async with Session() as session:
        return await session.scalar(select(func.count()).select_from(Tags))


async def store_tag(tag_name):
    await write(pg_insert(Tags).values(tag=tag_name).on_conflict_do_nothing(index_elements=["tag"]))


async def release_rejected(source, source_post_ids):
    await write(
        delete(Posts).where(
            Posts.source == source, Posts.source_post_id.in_(source_post_ids), Posts.status == "rejected"
        )
    )


async def finish_post(id, status, szurubooru_post_id=None):
    await write(update(Posts).where(Posts.id == id).values(status=status, szurubooru_post_id=szurubooru_post_id))


async def posts_with_links_pending(source):
    query = select(Posts).where(Posts.source == source, Posts.links_pending, Posts.status != "queued").order_by(Posts.id)
    async with Session() as session:
        return (await session.scalars(query)).all()


async def family_md5s(source, post_ids):
    query = select(Posts.source_post_id, Posts.md5).where(
        Posts.source == source, or_(Posts.source_post_id.in_(post_ids), Posts.parent_post_id.in_(post_ids))
    )
    async with Session() as session:
        return {row.source_post_id: row.md5 for row in await session.execute(query)}


async def finish_linking(id):
    await write(update(Posts).where(Posts.id == id).values(links_pending=False))


async def get_uploaded_posts():
    async with Session() as session:
        return (await session.scalars(select(Posts).where(Posts.szurubooru_post_id.is_not(None)))).all()


async def get_posts(ids):
    async with Session() as session:
        return (await session.scalars(select(Posts).where(Posts.id.in_(ids)))).all()


async def get_checks():
    async with Session() as session:
        latest = select(IntegrityChecks).order_by(IntegrityChecks.created_at.desc()).limit(20)
        return (await session.scalars(latest)).all()


async def create_check():
    async with Session() as session:
        check = IntegrityChecks(status="running")
        session.add(check)
        await session.commit()
        return check.id


async def mark_check_repulling(id):
    await write(update(IntegrityChecks).where(IntegrityChecks.id == id).values(status="repulling"))


async def finish_check(id, status, report=None, error=None):
    await write(
        update(IntegrityChecks).where(IntegrityChecks.id == id).values(status=status, report=report, error=error)
    )


async def get_runs():
    async with Session() as session:
        return (await session.scalars(select(Runs).order_by(Runs.created_at.desc()).limit(100))).all()


async def create_run(**fields):
    async with Session() as session:
        run = Runs(status="running", **fields)
        session.add(run)
        await session.commit()
        return run.id


async def update_run(id, total, processed, skipped, failed, status, log, failed_posts):
    await write(
        update(Runs)
        .where(Runs.id == id)
        .values(
            total=total,
            processed=processed,
            skipped=skipped,
            failed=failed,
            status=status,
            log=log,
            failed_posts=failed_posts,
            finished_at=utcnow(),
        )
    )


async def get_run(id):
    async with Session() as session:
        return await session.get(Runs, id)


async def oldest_unfinished_post(schedule_id):
    """The lowest id at the source that the schedule's last run found but didn't finish."""
    query = select(Runs.failed_posts).where(Runs.schedule_id == schedule_id).order_by(Runs.id.desc()).limit(1)
    async with Session() as session:
        return min(await session.scalar(query) or [], default=None)


async def get_schedules():
    async with Session() as session:
        return (await session.scalars(select(Schedules).order_by(Schedules.created_at))).all()


async def get_schedule(id):
    async with Session() as session:
        return await session.get(Schedules, id)


async def create_schedule(**fields):
    async with Session() as session:
        schedule = Schedules(**fields)
        session.add(schedule)
        await session.commit()
        return schedule.id


async def set_schedule_enabled(id, enabled):
    await write(update(Schedules).where(Schedules.id == id).values(enabled=enabled))


async def mark_schedule_started(id):
    await write(update(Schedules).where(Schedules.id == id).values(last_run_at=utcnow()))


async def delete_schedule(id):
    await write(delete(Schedules).where(Schedules.id == id))
