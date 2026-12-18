"""
YouTube download rate limiter and playlist staggering service.

Provides anti-bot detection measures for YouTube downloads:
- Playlist staggering: Progressive delays when dispatching videos
- User rate limiting: Redis-based per-user quotas
- Pre-download jitter: Random delays before downloads

All features degrade gracefully if Redis is unavailable.
"""

from __future__ import annotations

import logging
import random
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import redis_tls_kwargs
from app.services.media_sources import youtube_policy

if TYPE_CHECKING:
    from redis import Redis
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def calculate_playlist_delays(video_count: int) -> list[int]:
    """Calculate staggered delays for playlist videos.

    Progressive delays with jitter to avoid simultaneous requests:
    - Video 1: 0s (immediate)
    - Video 2: 5-10s
    - Video 3: 10-20s
    - Video 4: 15-30s
    - Video 5+: 20-40s (capped at max)

    Args:
        video_count: Number of videos in playlist

    Returns:
        List of countdown delays in seconds (cumulative)
    """
    if not settings.YOUTUBE_PLAYLIST_STAGGER_ENABLED:
        return [0] * video_count

    min_delay = settings.YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS
    max_delay = settings.YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS
    increment = settings.YOUTUBE_PLAYLIST_STAGGER_INCREMENT

    delays = [0]  # First video dispatches immediately
    cumulative = 0

    for i in range(1, video_count):
        # Progressive delay: increases with video index
        base_delay = min(min_delay + (i * increment), max_delay)

        # Add jitter: -20% to +50% of base delay
        jitter_range = int(base_delay * 0.7)
        jitter = random.randint(-jitter_range // 3, jitter_range)  # noqa: S311 - jitter / test randomness, not crypto  # nosec B311

        delay = max(min_delay, base_delay + jitter)
        cumulative += delay
        delays.append(cumulative)

    logger.info(
        f"Calculated stagger for {video_count} videos: "
        f"first=0s, last={cumulative}s (~{cumulative // 60}min)"
    )

    return delays


class YouTubeRateLimiter:
    """Redis-based rate limiter for YouTube downloads."""

    def __init__(self) -> None:
        self._redis: Redis | None = None

    @property
    def redis(self) -> Redis | None:
        """Lazy Redis connection."""
        if self._redis is None:
            try:
                import redis as sync_redis

                self._redis = sync_redis.Redis(
                    host=settings.REDIS_HOST,
                    port=int(settings.REDIS_PORT),
                    password=settings.REDIS_PASSWORD or None,
                    db=1,  # Use cache DB (separate from Celery broker)
                    decode_responses=True,
                    socket_timeout=2,
                    **redis_tls_kwargs(),
                    socket_connect_timeout=2,
                )
                self._redis.ping()
            except (RedisError, OSError, ValueError, TypeError) as e:
                logger.warning(f"Redis rate limiter unavailable: {e}", exc_info=True)
                self._redis = None
        return self._redis

    def check_rate_limit(
        self, user_id: int, db: Session | None = None
    ) -> tuple[bool, str, int | None]:
        """Check if user can queue another download.

        ``db`` is the request's session; a caller without one passes none.

        Returns:
            (allowed, reason, retry_after_seconds). ``retry_after_seconds`` is
            derived from the oldest still-counted entry in the tripped window
            (when it expires the count drops below the limit again) — never a
            guess or the configured window length. ``None`` when allowed, or
            when it could not be determined (e.g. the zset raced empty between
            the count and this lookup).
        """
        policy = youtube_policy.current_youtube_policy(db)
        if not policy.user_rate_limit_enabled:
            return (True, "", None)

        try:
            client = self.redis
            if client is None:
                # Graceful degradation: allow if Redis unavailable
                logger.warning("Rate limiter check failed: Redis unavailable. Allowing request.")
                return (True, "", None)

            now = datetime.now(UTC).timestamp()

            # Check hourly limit
            hour_key = f"youtube:ratelimit:hour:{user_id}"
            hour_ago = now - 3600

            # Remove expired entries
            client.zremrangebyscore(hour_key, 0, hour_ago)

            # Count current hour
            hourly_count = client.zcount(hour_key, hour_ago, now)

            if hourly_count >= policy.user_rate_limit_per_hour:
                return (
                    False,
                    f"Hourly limit exceeded ({policy.user_rate_limit_per_hour}/hour). "
                    f"Try again in a few minutes.",
                    self._seconds_until_oldest_expires(client, hour_key, 3600, now),
                )

            # Check daily limit
            day_key = f"youtube:ratelimit:day:{user_id}"
            day_ago = now - 86400

            client.zremrangebyscore(day_key, 0, day_ago)
            daily_count = client.zcount(day_key, day_ago, now)

            if daily_count >= policy.user_rate_limit_per_day:
                return (
                    False,
                    f"Daily limit exceeded ({policy.user_rate_limit_per_day}/day). "
                    f"Try again tomorrow.",
                    self._seconds_until_oldest_expires(client, day_key, 86400, now),
                )

            return (True, "", None)

        except (RedisError, OSError, ValueError, TypeError) as e:
            # Graceful degradation: allow if Redis check fails
            logger.warning(f"Rate limiter check failed: {e}. Allowing request.", exc_info=True)
            return (True, "", None)

    @staticmethod
    def _seconds_until_oldest_expires(
        client: Redis, key: str, window_seconds: int, now: float
    ) -> int | None:
        """Seconds until the OLDEST entry still counted in ``key`` ages out of
        the window — the moment the count drops back under the limit.

        Args:
            client: The already-resolved Redis client.
            key: The zset key for this window.
            window_seconds: The window's length (3600 or 86400).
            now: The same ``time.time()``-equivalent timestamp used to count.

        Returns:
            Seconds to wait (floored at 1), or ``None`` if the zset raced
            empty between the count and this read.
        """
        try:
            oldest = client.zrange(key, 0, 0, withscores=True)
            if not oldest:
                return None
            oldest_ts = oldest[0][1]
            return max(1, int(float(oldest_ts) + window_seconds - now))
        except (RedisError, OSError, ValueError, TypeError) as e:
            logger.warning(f"Failed to compute retry-after for {key}: {e}", exc_info=True)
            return None

    def record_download(self, user_id: int, db: Session | None = None) -> None:
        """Record a download attempt with timestamp."""
        if not youtube_policy.current_youtube_policy(db).user_rate_limit_enabled:
            return

        try:
            client = self.redis
            if client is None:
                return

            now = datetime.now(UTC).timestamp()

            # Add to hourly tracker
            hour_key = f"youtube:ratelimit:hour:{user_id}"
            client.zadd(hour_key, {str(now): now})
            client.expire(hour_key, 3600)  # Auto-expire after 1 hour

            # Add to daily tracker
            day_key = f"youtube:ratelimit:day:{user_id}"
            client.zadd(day_key, {str(now): now})
            client.expire(day_key, 86400)  # Auto-expire after 24 hours

        except (RedisError, OSError, ValueError, TypeError) as e:
            logger.warning(f"Failed to record download: {e}", exc_info=True)

    def get_remaining_quota(self, user_id: int, db: Session | None = None) -> dict:
        """Get remaining downloads for user."""
        policy = youtube_policy.current_youtube_policy(db)
        if not policy.user_rate_limit_enabled:
            return {
                "hourly_remaining": -1,  # -1 = unlimited
                "daily_remaining": -1,
                "hourly_limit": -1,
                "daily_limit": -1,
            }

        try:
            client = self.redis
            if client is None:
                return {
                    "hourly_remaining": -1,
                    "daily_remaining": -1,
                    "hourly_limit": -1,
                    "daily_limit": -1,
                }

            now = datetime.now(UTC).timestamp()

            # Hourly quota
            hour_key = f"youtube:ratelimit:hour:{user_id}"
            hour_ago = now - 3600
            client.zremrangebyscore(hour_key, 0, hour_ago)
            hourly_count = client.zcount(hour_key, hour_ago, now)

            # Daily quota
            day_key = f"youtube:ratelimit:day:{user_id}"
            day_ago = now - 86400
            client.zremrangebyscore(day_key, 0, day_ago)
            daily_count = client.zcount(day_key, day_ago, now)

            return {
                # Clamped to 0: an unclamped `limit - count` goes negative once the
                # count reaches/exceeds the limit (reachable via the check_rate_limit
                # / record_download race, since the two are independent Redis round
                # trips), and a value of exactly -1 is byte-identical to the sentinel
                # this function uses elsewhere in this file to mean "unlimited" —
                # which GET /files/youtube/quota documents as the -1 contract.
                "hourly_remaining": max(0, policy.user_rate_limit_per_hour - hourly_count),
                "daily_remaining": max(0, policy.user_rate_limit_per_day - daily_count),
                "hourly_limit": policy.user_rate_limit_per_hour,
                "daily_limit": policy.user_rate_limit_per_day,
            }
        except (RedisError, OSError, ValueError, TypeError) as e:
            logger.warning(f"Failed to get quota: {e}", exc_info=True)
            return {
                "hourly_remaining": -1,
                "daily_remaining": -1,
                "hourly_limit": -1,
                "daily_limit": -1,
            }


# Singleton instance
youtube_rate_limiter = YouTubeRateLimiter()
