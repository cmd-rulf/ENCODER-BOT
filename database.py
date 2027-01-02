"""
Asynchronous MongoDB persistence layer using Motor.
Manages collections: users, groups, jobs, daily_usage, admin_settings, admins, force_sub_channels, batches, sessions.
"""

from __future__ import annotations

import copy
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List, Optional
from zoneinfo import ZoneInfo

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from config import config
from utils.logger import logger


DEFAULT_USER_SETTINGS: Dict[str, Any] = {
    "default_codec": "libx264",
    "default_format": "mp4",
    "default_crf": 23,
    "default_preset": "medium",
    "default_resolution": "original",
    "aspect_ratio": "source",
    "reframe": "pass",
    "default_audio_codec": "aac",
    "audio_bitrate": "128k",
    "audio_channels": "stereo",
    "sample_rate": 48000,
    "preferred_sub_lang": "eng",
    "force_subtitle": False,
    "force_sub_hardcode": False,
    "remove_metadata": False,
    "custom_thumb_file_id": "",
    "watermark_pref": {
        "enabled": False,
        "type": "text",
        "text": "",
        "image_path": "",
        "opacity": 0.7,
        "font_size": 24,
        "position": "bottom_right",
        "margin": 20,
        "moving": False,
        "start_sec": 0,
        "end_sec": 0,
    },
    "auto_encode": False,
    "notify_pref": True,
}


DEFAULT_GROUP_SETTINGS: Dict[str, Any] = {
    "encoding_enabled": True,
    "delivery_mode": config.GROUP_DELIVERY_MODE,  # group | private | ask
    "allowed_codecs": ["libx264", "libx265", "libsvtav1"],
    "allowed_formats": ["mp4", "mkv", "avi"],
    "max_file_size_mb": 0,  # 0 = use user/global limit
    "daily_jobs_per_member": 0,  # 0 = use user/global limit
    "max_concurrent_jobs": config.GROUP_MAX_CONCURRENT_JOBS,
    "max_batch_size": 0,  # 0 = use user/global limit
    "allowed_commands": ["encode", "dl", "ddl", "batch", "merge", "af"],
    "force_sub_enabled": False,
    "notifications_enabled": True,
    "allow_override_global": False,
}


DEFAULT_ADMIN_PERMISSIONS: Dict[str, Dict[str, bool]] = {
    "owner": {
        "manage_users": True,
        "manage_limits": True,
        "manage_premium": True,
        "manage_groups": True,
        "manage_channels": True,
        "manage_encoding": True,
        "manage_maintenance": True,
        "manage_access": True,
        "broadcast": True,
        "view_stats": True,
        "manage_admins": True,
    },
    "super_admin": {
        "manage_users": True,
        "manage_limits": True,
        "manage_premium": True,
        "manage_groups": True,
        "manage_channels": True,
        "manage_encoding": True,
        "manage_maintenance": True,
        "manage_access": True,
        "broadcast": True,
        "view_stats": True,
        "manage_admins": False,
    },
    "moderator": {
        "manage_users": True,
        "manage_limits": False,
        "manage_premium": False,
        "manage_groups": True,
        "manage_channels": False,
        "manage_encoding": False,
        "manage_maintenance": False,
        "manage_access": False,
        "broadcast": False,
        "view_stats": True,
        "manage_admins": False,
    },
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Database:
    """Async MongoDB wrapper providing atomic quota, user, group, job, and admin operations."""

    _USER_TOUCH_CACHE_MAX = 1000
    _ADMIN_CACHE_MAX = 200
    _GROUP_CACHE_MAX = 300

    def __init__(self, uri: str | None = None, db_name: str | None = None) -> None:
        self.uri = uri or config.MONGO_URI
        self.db_name = db_name or config.DATABASE_NAME
        self.client: Optional[AsyncIOMotorClient] = None
        self.db: Optional[AsyncIOMotorDatabase] = None
        self._cache_ttl: float = 8.0
        self._admin_settings_cache: Optional[tuple[float, Dict[str, Any]]] = None
        self._admin_cache: Dict[int, tuple[float, Optional[Dict[str, Any]]]] = {}
        self._group_cache: Dict[int, tuple[float, Optional[Dict[str, Any]]]] = {}
        self._user_touch_cache: Dict[int, tuple[float, Dict[str, Any]]] = {}

    @staticmethod
    def _cache_set(cache: Dict[int, Any], key: int, value: Any, max_size: int) -> None:
        if key in cache:
            cache.pop(key, None)
        cache[key] = value
        while len(cache) > max_size:
            cache.pop(next(iter(cache)), None)

    async def connect(self) -> None:
        self.client = AsyncIOMotorClient(
            self.uri,
            serverSelectionTimeoutMS=10000,
            connectTimeoutMS=10000,
            maxPoolSize=15,
            minPoolSize=1,
            maxIdleTimeMS=60000,
            retryWrites=True,
            tz_aware=True,
        )
        self.db = self.client[self.db_name]
        await self.client.admin.command("ping")
        await self._create_indexes()
        await self._seed_defaults()
        logger.info("Connected to MongoDB database '%s' (pool=1..15).", self.db_name)

    async def close(self) -> None:
        if self.client:
            self.client.close()
            self.client = None
            self.db = None

    async def _create_indexes(self) -> None:
        assert self.db is not None
        await self.db.users.create_index([("user_id", ASCENDING)], unique=True)
        await self.db.users.create_index([("premium_status", ASCENDING)])
        await self.db.users.create_index([("banned", ASCENDING)])
        await self.db.users.create_index([("last_active", DESCENDING)])
        await self.db.users.create_index([("banned", ASCENDING), ("premium_status", ASCENDING)])

        await self.db.groups.create_index([("group_id", ASCENDING)], unique=True)
        await self.db.groups.create_index([("authorized", ASCENDING)])

        await self.db.jobs.create_index([("job_id", ASCENDING)], unique=True)
        await self.db.jobs.create_index([("user_id", ASCENDING), ("status", ASCENDING)])
        await self.db.jobs.create_index([("group_id", ASCENDING), ("status", ASCENDING)])
        await self.db.jobs.create_index([("status", ASCENDING), ("created_at", ASCENDING)])
        await self.db.jobs.create_index([("created_at", DESCENDING)])
        await self.db.jobs.create_index([("batch_id", ASCENDING)])

        await self.db.daily_usage.create_index(
            [("user_id", ASCENDING), ("date", ASCENDING)], unique=True
        )
        await self.db.daily_usage.create_index([("date", ASCENDING)])

        await self.db.admins.create_index([("user_id", ASCENDING)], unique=True)
        await self.db.force_sub_channels.create_index(
            [("channel_id", ASCENDING), ("group_id", ASCENDING)], unique=True
        )
        await self.db.batches.create_index([("batch_id", ASCENDING)], unique=True)
        await self.db.batches.create_index([("user_id", ASCENDING)])
        await self.db.sessions.create_index([("session_id", ASCENDING)], unique=True)
        await self.db.sessions.create_index(
            [("expires_at", ASCENDING)], expireAfterSeconds=0
        )

    async def _seed_defaults(self) -> None:
        assert self.db is not None
        now = utcnow()
        default_admin_settings = {
            "_id": "global",
            "free_file_size_limit": config.FREE_MAX_FILE_SIZE_MB,
            "free_daily_limit": config.FREE_DAILY_FILE_LIMIT,
            "free_concurrent_limit": config.FREE_MAX_CONCURRENT_JOBS,
            "free_batch_limit": config.FREE_MAX_BATCH_SIZE,
            "free_allowed_codecs": ["libx264", "libx265", "libsvtav1"],
            "free_allowed_formats": ["mp4", "mkv", "avi"],
            "free_allowed_resolutions": ["original", "1080p", "720p", "540p", "480p", "360p"],
            "free_allow_ddl": True,
            "free_allow_batch": True,
            "free_allow_merge": True,
            "free_max_merge_files": config.FREE_MAX_MERGE_FILES,
            "free_allow_af": True,
            "free_allow_subtitles": True,
            "free_allow_watermark": True,
            "free_allow_metadata": True,
            "free_allow_advanced": False,
            "free_allow_10bit": False,
            "free_allow_custom_res": False,
            "free_max_duration_sec": 0,
            "premium_file_size_limit": config.PREMIUM_MAX_FILE_SIZE_MB,
            "premium_daily_limit": config.PREMIUM_DAILY_FILE_LIMIT,
            "premium_concurrent_limit": config.PREMIUM_MAX_CONCURRENT_JOBS,
            "premium_batch_limit": config.PREMIUM_MAX_BATCH_SIZE,
            "premium_max_merge_files": config.PREMIUM_MAX_MERGE_FILES,
            "concurrent_job_limit": config.MAX_CONCURRENT_JOBS,
            "max_ffmpeg_processes": config.MAX_FFMPEG_PROCESSES,
            "max_queue_size": config.MAX_QUEUE_SIZE,
            "max_encoding_duration": config.MAX_ENCODING_DURATION,
            "hw_accel_enabled": True,
            "auto_cleanup": True,
            "timezone": config.TIMEZONE,
            "default_codec": "libx264",
            "default_format": "mp4",
            "default_crf": 23,
            "default_preset": "medium",
            "default_resolution": "original",
            "maintenance_mode": config.MAINTENANCE_MODE,
            "stop_new_jobs": False,
            "pm_mode_enabled": config.PM_MODE_ENABLED,
            "inline_mode_enabled": config.INLINE_MODE_ENABLED,
            "group_mode_enabled": config.GROUP_MODE_ENABLED,
            "force_subscription_settings": {
                "enabled": False,
                "message": (
                    "🔒 <b>ACCESS RESTRICTED</b>\n\n"
                    "Please join all required channels below to use the bot."
                ),
            },
            "force_sub_default_lang": "eng",
            "force_sub_global_enabled": False,
            "admin_unrestricted_bypass": True,
            "global_stats": {
                "total_encoded": 0,
                "total_downloads": 0,
                "total_uploads": 0,
                "total_bytes_saved": 0,
            },
            "updated_at": now,
        }
        await self.db.admin_settings.update_one(
            {"_id": "global"},
            {"$setOnInsert": default_admin_settings},
            upsert=True,
        )

        # Backfill any newly added fields on existing admin_settings docs without overwriting admin edits
        existing = await self.db.admin_settings.find_one({"_id": "global"}) or {}
        missing_updates: Dict[str, Any] = {}
        for k, v in default_admin_settings.items():
            if k not in existing:
                missing_updates[k] = v
        if not existing.get("av1_seeded"):
            cur_codecs = list(existing.get("free_allowed_codecs") or ["libx264", "libx265"])
            if "libsvtav1" not in cur_codecs:
                cur_codecs.append("libsvtav1")
                missing_updates["free_allowed_codecs"] = cur_codecs
            missing_updates["av1_seeded"] = True
        if missing_updates:
            await self.db.admin_settings.update_one({"_id": "global"}, {"$set": missing_updates})

        # Seed owner & initial admins if not yet registered
        if config.OWNER_ID:
            await self.db.admins.update_one(
                {"user_id": config.OWNER_ID},
                {
                    "$set": {
                        "role": "owner",
                        "permissions": copy.deepcopy(DEFAULT_ADMIN_PERMISSIONS["owner"]),
                    },
                    "$setOnInsert": {"added_by": config.OWNER_ID, "added_at": now},
                },
                upsert=True,
            )
        for admin_id in config.ADMIN_IDS:
            if admin_id == config.OWNER_ID:
                continue
            await self.db.admins.update_one(
                {"user_id": admin_id},
                {
                    "$setOnInsert": {
                        "user_id": admin_id,
                        "role": "super_admin",
                        "permissions": copy.deepcopy(DEFAULT_ADMIN_PERMISSIONS["super_admin"]),
                        "added_by": config.OWNER_ID or admin_id,
                        "added_at": now,
                    }
                },
                upsert=True,
            )

    # ------------------------------------------------------------------
    # Admin Settings (short-TTL cached; invalidated on write)
    # ------------------------------------------------------------------
    async def get_admin_settings(self) -> Dict[str, Any]:
        assert self.db is not None
        now_m = time.monotonic()
        if self._admin_settings_cache and (now_m - self._admin_settings_cache[0]) < self._cache_ttl:
            return copy.deepcopy(self._admin_settings_cache[1])
        doc = await self.db.admin_settings.find_one({"_id": "global"})
        if not doc:
            await self._seed_defaults()
            doc = await self.db.admin_settings.find_one({"_id": "global"})
        doc = doc or {}
        self._admin_settings_cache = (now_m, copy.deepcopy(doc))
        return doc

    async def update_admin_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        assert self.db is not None
        updates = dict(updates)
        updates["updated_at"] = utcnow()
        doc = await self.db.admin_settings.find_one_and_update(
            {"_id": "global"},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
            upsert=True,
        )
        self._admin_settings_cache = (time.monotonic(), copy.deepcopy(doc))
        return doc

    async def increment_global_stat(self, field: str, amount: int = 1) -> None:
        assert self.db is not None
        await self.db.admin_settings.update_one(
            {"_id": "global"},
            {"$inc": {f"global_stats.{field}": amount}},
        )

    async def get_today_str(self) -> str:
        settings = await self.get_admin_settings()
        tz_name = settings.get("timezone", config.TIMEZONE) or "UTC"
        if tz_name.upper() == "UTC":
            return datetime.now(timezone.utc).strftime("%Y-%m-%d")
        try:
            tz: Any = ZoneInfo(tz_name)
        except Exception:
            tz = timezone.utc
        return datetime.now(tz).strftime("%Y-%m-%d")

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------
    async def ensure_user(
        self,
        user_id: int,
        username: str | None = None,
        first_name: str | None = None,
    ) -> Dict[str, Any]:
        assert self.db is not None
        now_m = time.monotonic()
        cached = self._user_touch_cache.get(user_id)
        if cached and (now_m - cached[0]) < 60.0:
            doc = cached[1]
            if (doc.get("username") or "") == (username or "") and (doc.get("first_name") or "User") == (first_name or "User"):
                return await self._check_premium_expiry(copy.deepcopy(doc))

        now = utcnow()
        doc = await self.db.users.find_one_and_update(
            {"user_id": user_id},
            {
                "$set": {
                    "username": username or "",
                    "first_name": first_name or "User",
                    "last_active": now,
                },
                "$setOnInsert": {
                    "user_id": user_id,
                    "premium_status": False,
                    "premium_expiry": None,
                    "banned": False,
                    "user_settings": copy.deepcopy(DEFAULT_USER_SETTINGS),
                    "registered_at": now,
                    "stats": {
                        "encoded_count": 0,
                        "downloads_count": 0,
                        "uploads_count": 0,
                        "bytes_saved": 0,
                    },
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        doc = await self._check_premium_expiry(doc)
        self._cache_set(self._user_touch_cache, user_id, (now_m, copy.deepcopy(doc)), self._USER_TOUCH_CACHE_MAX)
        return doc

    async def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        doc = await self.db.users.find_one({"user_id": user_id})
        if not doc:
            return None
        return await self._check_premium_expiry(doc)

    async def _check_premium_expiry(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        assert self.db is not None
        if doc.get("premium_status") and doc.get("premium_expiry") is not None:
            expiry = doc["premium_expiry"]
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if expiry <= utcnow():
                doc = await self.db.users.find_one_and_update(
                    {"user_id": doc["user_id"]},
                    {"$set": {"premium_status": False, "premium_expiry": None}},
                    return_document=ReturnDocument.AFTER,
                )
        return doc

    async def update_user_settings(self, user_id: int, updates: Dict[str, Any]) -> Dict[str, Any]:
        assert self.db is not None
        self._user_touch_cache.pop(user_id, None)
        set_doc = {f"user_settings.{k}": v for k, v in updates.items()}
        return await self.db.users.find_one_and_update(
            {"user_id": user_id},
            {"$set": set_doc},
            return_document=ReturnDocument.AFTER,
        )

    async def reset_user_settings(self, user_id: int) -> Dict[str, Any]:
        assert self.db is not None
        self._user_touch_cache.pop(user_id, None)
        return await self.db.users.find_one_and_update(
            {"user_id": user_id},
            {"$set": {"user_settings": copy.deepcopy(DEFAULT_USER_SETTINGS)}},
            return_document=ReturnDocument.AFTER,
        )

    async def set_user_ban(self, user_id: int, banned: bool) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        self._user_touch_cache.pop(user_id, None)
        return await self.db.users.find_one_and_update(
            {"user_id": user_id},
            {"$set": {"banned": banned}},
            return_document=ReturnDocument.AFTER,
        )

    async def set_user_premium(
        self,
        user_id: int,
        enabled: bool,
        days: Optional[int] = None,
        extend: bool = False,
    ) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        self._user_touch_cache.pop(user_id, None)
        user = await self.get_user(user_id)
        if not user:
            return None
        if not enabled:
            return await self.db.users.find_one_and_update(
                {"user_id": user_id},
                {"$set": {"premium_status": False, "premium_expiry": None}},
                return_document=ReturnDocument.AFTER,
            )
        if days is None or days <= 0:
            expiry = None  # Permanent premium
        else:
            base = utcnow()
            if extend and user.get("premium_status") and user.get("premium_expiry"):
                cur_exp = user["premium_expiry"]
                if cur_exp.tzinfo is None:
                    cur_exp = cur_exp.replace(tzinfo=timezone.utc)
                if cur_exp > base:
                    base = cur_exp
            expiry = base + timedelta(days=days)
        return await self.db.users.find_one_and_update(
            {"user_id": user_id},
            {"$set": {"premium_status": True, "premium_expiry": expiry}},
            return_document=ReturnDocument.AFTER,
        )

    async def increment_user_stat(self, user_id: int, field: str, amount: int = 1) -> None:
        assert self.db is not None
        await self.db.users.update_one(
            {"user_id": user_id},
            {"$inc": {f"stats.{field}": amount}},
        )

    async def list_users(
        self,
        filter_query: Optional[Dict[str, Any]] = None,
        skip: int = 0,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        assert self.db is not None
        cursor = (
            self.db.users.find(filter_query or {})
            .sort("last_active", DESCENDING)
            .skip(skip)
            .limit(limit)
        )
        return await cursor.to_list(length=limit)

    async def iter_user_ids(self, filter_query: Optional[Dict[str, Any]] = None) -> List[int]:
        assert self.db is not None
        cursor = self.db.users.find(filter_query or {}, {"user_id": 1}).batch_size(500)
        return [d["user_id"] async for d in cursor]

    async def iter_user_ids_stream(
        self, filter_query: Optional[Dict[str, Any]] = None, batch_size: int = 500
    ) -> AsyncIterator[int]:
        """Memory-efficient async cursor streaming for broadcasts to large user bases."""
        assert self.db is not None
        cursor = self.db.users.find(filter_query or {}, {"user_id": 1}).batch_size(batch_size)
        async for doc in cursor:
            yield doc["user_id"]

    async def iter_authorized_group_ids_stream(self, batch_size: int = 200) -> AsyncIterator[int]:
        assert self.db is not None
        cursor = self.db.groups.find({"authorized": True}, {"group_id": 1}).batch_size(batch_size)
        async for doc in cursor:
            yield doc["group_id"]

    async def count_users(self, filter_query: Optional[Dict[str, Any]] = None) -> int:
        assert self.db is not None
        return await self.db.users.count_documents(filter_query or {})

    # ------------------------------------------------------------------
    # Admins
    # ------------------------------------------------------------------
    async def get_admin(self, user_id: int) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        now_m = time.monotonic()
        cached = self._admin_cache.get(user_id)
        if cached and (now_m - cached[0]) < self._cache_ttl:
            return copy.deepcopy(cached[1])
        doc = await self.db.admins.find_one({"user_id": user_id})
        self._cache_set(self._admin_cache, user_id, (now_m, copy.deepcopy(doc)), self._ADMIN_CACHE_MAX)
        return doc

    async def list_admins(self) -> List[Dict[str, Any]]:
        assert self.db is not None
        return await self.db.admins.find({}).sort("added_at", ASCENDING).to_list(length=100)

    async def upsert_admin(
        self,
        user_id: int,
        role: str,
        added_by: int,
        permissions: Optional[Dict[str, bool]] = None,
    ) -> Dict[str, Any]:
        assert self.db is not None
        perms = permissions or copy.deepcopy(
            DEFAULT_ADMIN_PERMISSIONS.get(role, DEFAULT_ADMIN_PERMISSIONS["moderator"])
        )
        doc = await self.db.admins.find_one_and_update(
            {"user_id": user_id},
            {
                "$set": {"role": role, "permissions": perms},
                "$setOnInsert": {"user_id": user_id, "added_by": added_by, "added_at": utcnow()},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        self._cache_set(self._admin_cache, user_id, (time.monotonic(), copy.deepcopy(doc)), self._ADMIN_CACHE_MAX)
        return doc

    async def remove_admin(self, user_id: int) -> bool:
        assert self.db is not None
        if user_id == config.OWNER_ID:
            return False
        res = await self.db.admins.delete_one({"user_id": user_id})
        self._admin_cache.pop(user_id, None)
        return res.deleted_count > 0

    async def update_admin_permissions(
        self, user_id: int, permissions: Dict[str, bool]
    ) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        doc = await self.db.admins.find_one_and_update(
            {"user_id": user_id},
            {"$set": {"permissions": permissions}},
            return_document=ReturnDocument.AFTER,
        )
        self._cache_set(self._admin_cache, user_id, (time.monotonic(), copy.deepcopy(doc)), self._ADMIN_CACHE_MAX)
        return doc

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------
    async def get_group(self, group_id: int) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        now_m = time.monotonic()
        cached = self._group_cache.get(group_id)
        if cached and (now_m - cached[0]) < self._cache_ttl:
            return copy.deepcopy(cached[1])
        doc = await self.db.groups.find_one({"group_id": group_id})
        self._cache_set(self._group_cache, group_id, (now_m, copy.deepcopy(doc)), self._GROUP_CACHE_MAX)
        return doc

    async def authorize_group(
        self, group_id: int, group_title: str, authorized_by: int
    ) -> Dict[str, Any]:
        assert self.db is not None
        now = utcnow()
        doc = await self.db.groups.find_one_and_update(
            {"group_id": group_id},
            {
                "$set": {
                    "group_title": group_title or f"Group {group_id}",
                    "authorized": True,
                    "authorized_by": authorized_by,
                    "authorized_at": now,
                },
                "$setOnInsert": {
                    "group_id": group_id,
                    "group_settings": copy.deepcopy(DEFAULT_GROUP_SETTINGS),
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        self._cache_set(self._group_cache, group_id, (time.monotonic(), copy.deepcopy(doc)), self._GROUP_CACHE_MAX)
        return doc

    async def unauthorize_group(self, group_id: int) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        doc = await self.db.groups.find_one_and_update(
            {"group_id": group_id},
            {"$set": {"authorized": False}},
            return_document=ReturnDocument.AFTER,
        )
        self._cache_set(self._group_cache, group_id, (time.monotonic(), copy.deepcopy(doc)), self._GROUP_CACHE_MAX)
        return doc

    async def update_group_settings(self, group_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        set_doc = {f"group_settings.{k}": v for k, v in updates.items()}
        doc = await self.db.groups.find_one_and_update(
            {"group_id": group_id},
            {"$set": set_doc},
            return_document=ReturnDocument.AFTER,
        )
        self._cache_set(self._group_cache, group_id, (time.monotonic(), copy.deepcopy(doc)), self._GROUP_CACHE_MAX)
        return doc

    async def list_authorized_groups(self, skip: int = 0, limit: int = 20) -> List[Dict[str, Any]]:
        assert self.db is not None
        return (
            await self.db.groups.find({"authorized": True})
            .sort("authorized_at", DESCENDING)
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )

    async def count_groups(self, authorized_only: bool = True) -> int:
        assert self.db is not None
        query = {"authorized": True} if authorized_only else {}
        return await self.db.groups.count_documents(query)

    # ------------------------------------------------------------------
    # Daily Usage & Atomic Quota
    # ------------------------------------------------------------------
    async def get_daily_usage(self, user_id: int, date_str: str | None = None) -> Dict[str, Any]:
        assert self.db is not None
        if not date_str:
            date_str = await self.get_today_str()
        doc = await self.db.daily_usage.find_one({"user_id": user_id, "date": date_str})
        if not doc:
            return {
                "user_id": user_id,
                "date": date_str,
                "accepted_jobs": 0,
                "completed_jobs": 0,
                "failed_jobs": 0,
                "cancelled_jobs": 0,
            }
        return doc

    async def reserve_daily_quota(
        self, user_id: int, daily_limit: int, date_str: str | None = None
    ) -> tuple[bool, Dict[str, Any]]:
        """
        Atomically increments accepted_jobs if current accepted_jobs < daily_limit (or daily_limit == 0 for unlimited).
        Prevents race conditions from parallel commands or batch submissions.
        """
        assert self.db is not None
        if not date_str:
            date_str = await self.get_today_str()

        # Ensure record exists first without overwriting counts
        await self.db.daily_usage.update_one(
            {"user_id": user_id, "date": date_str},
            {
                "$setOnInsert": {
                    "user_id": user_id,
                    "date": date_str,
                    "accepted_jobs": 0,
                    "completed_jobs": 0,
                    "failed_jobs": 0,
                    "cancelled_jobs": 0,
                }
            },
            upsert=True,
        )

        if daily_limit <= 0:
            doc = await self.db.daily_usage.find_one_and_update(
                {"user_id": user_id, "date": date_str},
                {"$inc": {"accepted_jobs": 1}},
                return_document=ReturnDocument.AFTER,
            )
            return True, doc

        doc = await self.db.daily_usage.find_one_and_update(
            {"user_id": user_id, "date": date_str, "accepted_jobs": {"$lt": daily_limit}},
            {"$inc": {"accepted_jobs": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if doc is None:
            current = await self.get_daily_usage(user_id, date_str)
            return False, current
        return True, doc

    async def release_daily_quota(
        self, user_id: int, date_str: str, count_as_cancelled: bool = True
    ) -> None:
        """Releases a previously reserved daily slot when a job is cancelled before starting or rejected."""
        assert self.db is not None
        inc_doc: Dict[str, int] = {"accepted_jobs": -1}
        if count_as_cancelled:
            inc_doc["cancelled_jobs"] = 1
        await self.db.daily_usage.update_one(
            {"user_id": user_id, "date": date_str, "accepted_jobs": {"$gt": 0}},
            {"$inc": inc_doc},
        )

    async def record_job_outcome_usage(self, user_id: int, date_str: str, outcome: str) -> None:
        """outcome: 'completed_jobs' | 'failed_jobs' | 'cancelled_jobs'"""
        assert self.db is not None
        if outcome not in {"completed_jobs", "failed_jobs", "cancelled_jobs"}:
            return
        await self.db.daily_usage.update_one(
            {"user_id": user_id, "date": date_str},
            {
                "$inc": {outcome: 1},
                "$setOnInsert": {
                    "user_id": user_id,
                    "date": date_str,
                    "accepted_jobs": 0,
                },
            },
            upsert=True,
        )

    async def reset_user_daily_usage(self, user_id: int, date_str: str | None = None) -> None:
        assert self.db is not None
        if not date_str:
            date_str = await self.get_today_str()
        await self.db.daily_usage.update_one(
            {"user_id": user_id, "date": date_str},
            {
                "$set": {
                    "accepted_jobs": 0,
                    "completed_jobs": 0,
                    "failed_jobs": 0,
                    "cancelled_jobs": 0,
                }
            },
            upsert=True,
        )

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    async def create_job(self, job_doc: Dict[str, Any]) -> Dict[str, Any]:
        assert self.db is not None
        doc = dict(job_doc)
        doc.setdefault("created_at", utcnow())
        doc.setdefault("completed_at", None)
        doc.setdefault("started_at", None)
        doc.setdefault("quota_reserved", False)
        await self.db.jobs.insert_one(doc)
        return doc

    async def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        return await self.db.jobs.find_one({"job_id": job_id})

    async def update_job(self, job_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        return await self.db.jobs.find_one_and_update(
            {"job_id": job_id},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )

    async def mark_quota_reserved_once(self, job_id: str, date_str: str) -> bool:
        """Atomically marks quota_reserved=True only if it wasn't already reserved."""
        assert self.db is not None
        res = await self.db.jobs.find_one_and_update(
            {"job_id": job_id, "quota_reserved": {"$ne": True}},
            {"$set": {"quota_reserved": True, "quota_date": date_str}},
        )
        return res is not None

    async def clear_quota_reserved_once(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Atomically clears quota_reserved=False only if currently True and job hasn't started processing."""
        assert self.db is not None
        return await self.db.jobs.find_one_and_update(
            {"job_id": job_id, "quota_reserved": True, "started_at": None},
            {"$set": {"quota_reserved": False}},
            return_document=ReturnDocument.BEFORE,
        )

    async def count_active_jobs_for_user(
        self, user_id: int, include_queued: bool = True
    ) -> int:
        assert self.db is not None
        statuses = ["downloading", "encoding", "uploading"]
        if include_queued:
            statuses.append("queued")
        return await self.db.jobs.count_documents(
            {
                "user_id": user_id,
                "status": {"$in": statuses},
            }
        )

    async def count_active_jobs_for_group(
        self, group_id: int, include_queued: bool = True
    ) -> int:
        assert self.db is not None
        statuses = ["downloading", "encoding", "uploading"]
        if include_queued:
            statuses.append("queued")
        return await self.db.jobs.count_documents(
            {
                "group_id": group_id,
                "status": {"$in": statuses},
            }
        )

    async def list_jobs(
        self,
        query: Optional[Dict[str, Any]] = None,
        sort_dir: int = ASCENDING,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        assert self.db is not None
        return (
            await self.db.jobs.find(query or {})
            .sort("created_at", sort_dir)
            .limit(limit)
            .to_list(length=limit)
        )

    async def mark_interrupted_jobs_on_startup(self) -> int:
        """Marks any leftover active/queued jobs from a previous dyno lifecycle as interrupted."""
        assert self.db is not None
        res = await self.db.jobs.update_many(
            {"status": {"$in": ["queued", "downloading", "encoding", "uploading"]}},
            {
                "$set": {
                    "status": "interrupted",
                    "error_message": "Interrupted by bot restart.",
                    "completed_at": utcnow(),
                }
            },
        )
        return res.modified_count

    # ------------------------------------------------------------------
    # Force Sub Channels
    # ------------------------------------------------------------------
    async def add_force_sub_channel(
        self,
        channel_id: int | str,
        channel_title: str,
        invite_url: str,
        added_by: int,
        button_label: str = "",
        group_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        assert self.db is not None
        return await self.db.force_sub_channels.find_one_and_update(
            {"channel_id": channel_id, "group_id": group_id},
            {
                "$set": {
                    "channel_title": channel_title,
                    "invite_url": invite_url,
                    "button_label": button_label or f"Join {channel_title}",
                    "enabled": True,
                },
                "$setOnInsert": {
                    "channel_id": channel_id,
                    "group_id": group_id,
                    "added_by": added_by,
                    "added_at": utcnow(),
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )

    async def remove_force_sub_channel(
        self, channel_id: int | str, group_id: Optional[int] = None
    ) -> bool:
        assert self.db is not None
        res = await self.db.force_sub_channels.delete_one(
            {"channel_id": channel_id, "group_id": group_id}
        )
        return res.deleted_count > 0

    async def list_force_sub_channels(
        self, group_id: Optional[int] = None, enabled_only: bool = False
    ) -> List[Dict[str, Any]]:
        assert self.db is not None
        query: Dict[str, Any] = {"group_id": group_id}
        if enabled_only:
            query["enabled"] = True
        return await self.db.force_sub_channels.find(query).to_list(length=50)

    # ------------------------------------------------------------------
    # Batches & UI Sessions
    # ------------------------------------------------------------------
    async def create_batch(self, batch_doc: Dict[str, Any]) -> Dict[str, Any]:
        assert self.db is not None
        doc = dict(batch_doc)
        doc.setdefault("created_at", utcnow())
        await self.db.batches.insert_one(doc)
        return doc

    async def get_batch(self, batch_id: str) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        return await self.db.batches.find_one({"batch_id": batch_id})

    async def update_batch(self, batch_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        return await self.db.batches.find_one_and_update(
            {"batch_id": batch_id},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )

    async def set_session(
        self, session_id: str, data: Dict[str, Any], ttl_seconds: int = 1800
    ) -> None:
        assert self.db is not None
        now = utcnow()
        await self.db.sessions.update_one(
            {"session_id": session_id},
            {
                "$set": {
                    "session_id": session_id,
                    "data": data,
                    "updated_at": now,
                    "expires_at": now + timedelta(seconds=ttl_seconds),
                }
            },
            upsert=True,
        )

    async def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        assert self.db is not None
        doc = await self.db.sessions.find_one({"session_id": session_id})
        return doc.get("data") if doc else None

    async def delete_session(self, session_id: str) -> None:
        assert self.db is not None
        await self.db.sessions.delete_one({"session_id": session_id})

    # ------------------------------------------------------------------
    # Statistics Aggregations
    # ------------------------------------------------------------------
    async def get_period_stats(self, days: int = 1) -> Dict[str, Any]:
        assert self.db is not None
        since = utcnow() - timedelta(days=days)
        pipeline = [
            {"$match": {"created_at": {"$gte": since}}},
            {
                "$group": {
                    "_id": None,
                    "total_jobs": {"$sum": 1},
                    "completed": {
                        "$sum": {"$cond": [{"$eq": ["$status", "completed"]}, 1, 0]}
                    },
                    "failed": {"$sum": {"$cond": [{"$eq": ["$status", "failed"]}, 1, 0]}},
                    "cancelled": {
                        "$sum": {"$cond": [{"$eq": ["$status", "cancelled"]}, 1, 0]}
                    },
                    "total_input_bytes": {
                        "$sum": {
                            "$cond": [
                                {"$eq": ["$status", "completed"]},
                                {"$ifNull": ["$file_size", 0]},
                                0,
                            ]
                        }
                    },
                    "total_output_bytes": {
                        "$sum": {
                            "$cond": [
                                {"$eq": ["$status", "completed"]},
                                {"$ifNull": ["$output_size", 0]},
                                0,
                            ]
                        }
                    },
                }
            },
        ]
        res = await self.db.jobs.aggregate(pipeline).to_list(length=1)
        summary = res[0] if res else {
            "total_jobs": 0,
            "completed": 0,
            "failed": 0,
            "cancelled": 0,
            "total_input_bytes": 0,
            "total_output_bytes": 0,
        }
        codec_pipe = [
            {"$match": {"created_at": {"$gte": since}, "status": "completed"}},
            {"$group": {"_id": "$encoding_settings.video_codec", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 5},
        ]
        format_pipe = [
            {"$match": {"created_at": {"$gte": since}, "status": "completed"}},
            {"$group": {"_id": "$encoding_settings.output_format", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 5},
        ]
        summary["top_codecs"] = await self.db.jobs.aggregate(codec_pipe).to_list(length=5)
        summary["top_formats"] = await self.db.jobs.aggregate(format_pipe).to_list(length=5)
        return summary


db = Database()
