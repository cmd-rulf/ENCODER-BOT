"""
High-speed Pyrofork transfer patches for parallel file uploads and pipelined downloads.
Combines the multi-worker `save_file` concept from Abhinai's Encoding-Bot patch with
proper error propagation, FloodWait retries, cancellation safety, memory-bounded queues,
and a pipelined sliding-window `get_file` implementation.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import io
import logging
import math
from hashlib import md5
from pathlib import PurePath
from typing import AsyncGenerator, BinaryIO, Callable, Dict, Optional, Union

import pyrogram
from pyrogram import StopTransmission, raw
from pyrogram.errors import FloodWait
from pyrogram.file_id import FileId, FileType
from pyrogram.methods.advanced.save_file import SaveFile
from pyrogram.session import Auth, Session

from services.cleanup import get_memory_profile

log = logging.getLogger("encoder_bot")

_PATCHED = False
_ORIG_SAVE_FILE = SaveFile.save_file
_ORIG_GET_FILE = pyrogram.Client.get_file


async def _fast_save_file(
    self: "pyrogram.Client",
    path: Union[str, BinaryIO],
    file_id: Optional[int] = None,
    file_part: int = 0,
    progress: Optional[Callable] = None,
    progress_args: tuple = (),
):
    if path is None:
        return None

    async with self.save_file_semaphore:
        part_size = 512 * 1024

        if isinstance(path, (str, PurePath)):
            fp = open(path, "rb")
        elif isinstance(path, io.IOBase):
            fp = path
        else:
            raise ValueError(
                "Invalid file. Expected a file path as string or a binary (not text) file pointer"
            )

        file_name = getattr(fp, "name", "file.jpg")
        fp.seek(0, io.SEEK_END)
        file_size = fp.tell()
        fp.seek(0)

        if file_size == 0:
            if isinstance(path, (str, PurePath)):
                fp.close()
            raise ValueError("File size equals to 0 B")

        is_premium = bool(getattr(getattr(self, "me", None), "is_premium", False))
        file_size_limit_mib = 4000 if is_premium else 2000
        if file_size > file_size_limit_mib * 1024 * 1024:
            if isinstance(path, (str, PurePath)):
                fp.close()
            raise ValueError(f"Can't upload files bigger than {file_size_limit_mib} MiB")

        file_total_parts = int(math.ceil(file_size / part_size))
        is_big = file_size > 10 * 1024 * 1024

        mem = get_memory_profile()
        max_tx = int(getattr(self, "max_concurrent_transmissions", 6) or 6)
        # Keep in-flight parts bounded (<= 6 on desktop, <= 4 on strict low-mem) so a single
        # MTProto TCP socket is not saturated past TCP.TIMEOUT (10s) on standard uplinks.
        max_cap = 4 if mem.is_strict_low_memory else 6
        workers_count = max(1, min(max_tx, max_cap)) if is_big else max(1, min(3, max_tx))

        is_missing_part = file_id is not None
        file_id = file_id or self.rnd_id()
        md5_sum = md5() if not is_big and not is_missing_part else None

        session = Session(
            self,
            await self.storage.dc_id(),
            await self.storage.auth_key(),
            await self.storage.test_mode(),
            is_media=True,
        )

        queue: asyncio.Queue = asyncio.Queue(maxsize=max(2, workers_count))
        stop_event = asyncio.Event()
        worker_errors: list[BaseException] = []

        async def _upload_worker() -> None:
            while True:
                rpc = await queue.get()
                try:
                    if rpc is None:
                        return
                    if stop_event.is_set():
                        continue
                    for attempt in range(4):
                        try:
                            try:
                                await asyncio.wait_for(session.is_started.wait(), timeout=20.0)
                            except asyncio.TimeoutError:
                                pass
                            await session.invoke(rpc, timeout=30.0)
                            break
                        except FloodWait as fw:
                            wait_s = int(getattr(fw, "value", 5)) + 1
                            if wait_s > 60 or attempt >= 3:
                                raise
                            await asyncio.sleep(wait_s)
                        except (TimeoutError, asyncio.TimeoutError, OSError):
                            if attempt >= 3 or stop_event.is_set():
                                raise
                            await asyncio.sleep(1.0 + attempt)
                except StopTransmission:
                    stop_event.set()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not worker_errors:
                        worker_errors.append(exc)
                    stop_event.set()
                finally:
                    queue.task_done()

        workers = [self.loop.create_task(_upload_worker()) for _ in range(workers_count)]

        try:
            await session.start()
            fp.seek(part_size * file_part)

            while True:
                if stop_event.is_set():
                    if worker_errors:
                        raise worker_errors[0]
                    break

                chunk = fp.read(part_size)
                if not chunk:
                    if not is_big and not is_missing_part and md5_sum is not None:
                        md5_hex = "".join(hex(i)[2:].zfill(2) for i in md5_sum.digest())
                    else:
                        md5_hex = ""
                    break

                if is_big:
                    rpc = raw.functions.upload.SaveBigFilePart(
                        file_id=file_id,
                        file_part=file_part,
                        file_total_parts=file_total_parts,
                        bytes=chunk,
                    )
                else:
                    rpc = raw.functions.upload.SaveFilePart(
                        file_id=file_id,
                        file_part=file_part,
                        bytes=chunk,
                    )

                while not stop_event.is_set():
                    try:
                        await asyncio.wait_for(queue.put(rpc), timeout=1.0)
                        break
                    except asyncio.TimeoutError:
                        continue

                if stop_event.is_set():
                    if worker_errors:
                        raise worker_errors[0]
                    break

                if is_missing_part:
                    await queue.join()
                    if worker_errors:
                        raise worker_errors[0]
                    return None

                if not is_big and not is_missing_part and md5_sum is not None:
                    md5_sum.update(chunk)

                file_part += 1

                if progress:
                    func = functools.partial(
                        progress,
                        min(file_part * part_size, file_size),
                        file_size,
                        *progress_args,
                    )
                    if inspect.iscoroutinefunction(progress):
                        await func()
                    else:
                        await self.loop.run_in_executor(self.executor, func)

            await queue.join()
            if worker_errors:
                raise worker_errors[0]

            if is_big:
                return raw.types.InputFileBig(
                    id=file_id,
                    parts=file_total_parts,
                    name=file_name,
                )
            return raw.types.InputFile(
                id=file_id,
                parts=file_total_parts,
                name=file_name,
                md5_checksum=md5_hex,
            )
        except StopTransmission:
            stop_event.set()
            raise
        finally:
            stop_event.set()
            for w in workers:
                if not w.done():
                    try:
                        queue.put_nowait(None)
                    except asyncio.QueueFull:
                        w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            await session.stop()
            if isinstance(path, (str, PurePath)):
                fp.close()


async def _fast_get_file(
    self: "pyrogram.Client",
    file_id: FileId,
    file_size: int = 0,
    limit: int = 0,
    offset: int = 0,
    progress: Optional[Callable] = None,
    progress_args: tuple = (),
) -> AsyncGenerator[bytes, None]:
    # Delegate small files, thumbnails, or custom ranges directly to Pyrofork's built-in handler
    if (
        offset != 0
        or limit != 0
        or not file_size
        or file_size <= 2 * 1024 * 1024
        or file_id.file_type in (FileType.CHAT_PHOTO, FileType.PHOTO)
    ):
        async for chunk in _ORIG_GET_FILE(self, file_id, file_size, limit, offset, progress, progress_args):
            yield chunk
        return

    cdn_fallback = False

    async with self.get_file_semaphore:
        location = raw.types.InputDocumentFileLocation(
            id=file_id.media_id,
            access_hash=file_id.access_hash,
            file_reference=file_id.file_reference,
            thumb_size=file_id.thumbnail_size,
        )

        chunk_size = 1024 * 1024
        total_chunks = max(1, int(math.ceil(file_size / chunk_size)))
        dc_id = file_id.dc_id

        mem = get_memory_profile()
        max_tx = int(getattr(self, "max_concurrent_transmissions", 8) or 8)
        window = 3 if mem.is_strict_low_memory else max(3, min(6, max(3, max_tx // 2)))

        session = Session(
            self,
            dc_id,
            await Auth(self, dc_id, await self.storage.test_mode()).create()
            if dc_id != await self.storage.dc_id()
            else await self.storage.auth_key(),
            await self.storage.test_mode(),
            is_media=True,
        )

        in_flight: Dict[int, asyncio.Task] = {}

        async def _emit_progress(done_bytes: int) -> None:
            if not progress:
                return
            func = functools.partial(
                progress,
                min(done_bytes, file_size),
                file_size,
                *progress_args,
            )
            if inspect.iscoroutinefunction(progress):
                await func()
            else:
                await self.loop.run_in_executor(self.executor, func)

        async def _fetch_part(part_idx: int) -> bytes:
            part_offset = part_idx * chunk_size
            for attempt in range(4):
                res = await session.invoke(
                    raw.functions.upload.GetFile(
                        location=location,
                        offset=part_offset,
                        limit=chunk_size,
                    ),
                    sleep_threshold=30,
                )
                if isinstance(res, raw.types.upload.File):
                    return res.bytes
                if isinstance(res, raw.types.upload.FileCdnRedirect):
                    raise RuntimeError("Unexpected mid-stream CDN redirect")
                if attempt >= 3:
                    raise RuntimeError(f"Unexpected GetFile response type: {type(res).__name__}")
            return b""

        try:
            await session.start()

            if dc_id != await self.storage.dc_id():
                exported_auth = await self.invoke(
                    raw.functions.auth.ExportAuthorization(dc_id=dc_id)
                )
                await session.invoke(
                    raw.functions.auth.ImportAuthorization(
                        id=exported_auth.id,
                        bytes=exported_auth.bytes,
                    )
                )

            # Probe first chunk so CDN redirects fall back cleanly without duplicate yields
            r0 = await session.invoke(
                raw.functions.upload.GetFile(
                    location=location,
                    offset=0,
                    limit=chunk_size,
                ),
                sleep_threshold=30,
            )

            if isinstance(r0, raw.types.upload.FileCdnRedirect):
                cdn_fallback = True
            elif isinstance(r0, raw.types.upload.File):
                first_bytes = r0.bytes
                yield first_bytes
                await _emit_progress(chunk_size)

                if len(first_bytes) == chunk_size and total_chunks > 1:
                    next_to_schedule = 1
                    while next_to_schedule < min(total_chunks, 1 + window):
                        in_flight[next_to_schedule] = asyncio.create_task(_fetch_part(next_to_schedule))
                        next_to_schedule += 1

                    for yield_idx in range(1, total_chunks):
                        task = in_flight.pop(yield_idx)
                        chunk_bytes = await task
                        if next_to_schedule < total_chunks:
                            in_flight[next_to_schedule] = asyncio.create_task(_fetch_part(next_to_schedule))
                            next_to_schedule += 1
                        if not chunk_bytes:
                            break
                        yield chunk_bytes
                        await _emit_progress((yield_idx + 1) * chunk_size)
                        if len(chunk_bytes) < chunk_size:
                            break
        except (pyrogram.StopTransmission, FloodWait, asyncio.CancelledError):
            raise
        except Exception as exc:
            log.warning("Pipelined get_file encountered error: %s", exc)
            raise
        finally:
            for t in in_flight.values():
                t.cancel()
            if in_flight:
                await asyncio.gather(*in_flight.values(), return_exceptions=True)
            await session.stop()

    if cdn_fallback:
        async for chunk in _ORIG_GET_FILE(self, file_id, file_size, limit, offset, progress, progress_args):
            yield chunk


def apply_pyro_speed_patches() -> bool:
    """Applies high-speed parallel upload/download patches for legacy Pyrofork;
    Kurigram natively provides pooled 4-worker `save_file` and 8-window pipelined `get_file`.
    """
    global _PATCHED
    if _PATCHED or hasattr(pyrogram.Client, "get_session"):
        return False
    SaveFile.save_file = _fast_save_file  # type: ignore[method-assign]
    pyrogram.Client.save_file = _fast_save_file  # type: ignore[method-assign]
    pyrogram.Client.get_file = _fast_get_file  # type: ignore[method-assign]
    _PATCHED = True
    return True
