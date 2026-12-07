import argparse
import json
import time

from .config import Config
from .services import PersistentService, StorageUnavailable
from .storage import MySQLStorage, RedisStorage


class ArchiveWorker:
    _RECOVER_SCRIPT = """
local item = redis.call('LPOP', KEYS[1])
if not item then
    return nil
end
redis.call('RPUSH', KEYS[2], item)
return item
"""

    def __init__(self, config, batch_size=None, interval_seconds=None):
        self.config = config
        self.batch_size = batch_size or config.ARCHIVE_BATCH_SIZE
        self.interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else config.ARCHIVE_INTERVAL_SECONDS
        )
        self.redis = RedisStorage(config)
        self.persistent = PersistentService(MySQLStorage(config))

    def key(self, suffix):
        return self.redis.key(suffix)

    @property
    def stats_key(self):
        return self.key("archive:stats")

    def stats_snapshot(self):
        try:
            return self.redis.client.hgetall(self.stats_key)
        except Exception:
            return {}

    def publish_stats(
        self,
        recovered=0,
        inserted=0,
        processed=0,
        failed=0,
        last_error=None,
        started=False,
    ):
        try:
            pending_depth = self.redis.client.llen(self.key("messages:pending"))
            processing_depth = self.redis.client.llen(
                self.key("messages:processing")
            )
            pipeline = self.redis.client.pipeline()
            if recovered:
                pipeline.hincrby(self.stats_key, "recovered_total", recovered)
            if inserted:
                pipeline.hincrby(self.stats_key, "inserted_total", inserted)
            if processed:
                pipeline.hincrby(self.stats_key, "processed_total", processed)
                pipeline.hincrby(self.stats_key, "archived_total", processed)
            if failed:
                pipeline.hincrby(self.stats_key, "failed_total", failed)
            if last_error is not None:
                pipeline.hset(self.stats_key, "last_error", str(last_error)[:500])
            now = int(time.time())
            if started:
                pipeline.hset(self.stats_key, "started_at", now)
                for counter in (
                    "recovered_total",
                    "inserted_total",
                    "processed_total",
                    "archived_total",
                    "failed_total",
                ):
                    pipeline.hsetnx(self.stats_key, counter, 0)
            pipeline.hset(
                self.stats_key,
                mapping={
                    "pending_depth": pending_depth,
                    "processing_depth": processing_depth,
                    "updated_at": now,
                },
            )
            pipeline.execute()
        except Exception as exc:
            print(f"归档状态写入失败：{exc}", flush=True)

    def recover_in_flight(self):
        recovered = 0
        while True:
            try:
                item = self.redis.client.eval(
                    self._RECOVER_SCRIPT,
                    2,
                    self.key("messages:processing"),
                    self.key("messages:pending"),
                )
            except Exception as exc:
                raise StorageUnavailable("归档程序恢复在途消息失败") from exc
            if item is None:
                if recovered:
                    self.publish_stats(recovered=recovered)
                return recovered
            recovered += 1

    def drain_once(self):
        items = []
        while len(items) < self.batch_size:
            try:
                item = self.redis.client.rpoplpush(
                    self.key("messages:pending"), self.key("messages:processing")
                )
            except Exception as exc:
                raise StorageUnavailable("归档程序读取积压消息失败") from exc
            if item is None:
                break
            items.append(item)
        if not items:
            self.publish_stats()
            return 0

        try:
            messages = [json.loads(item) for item in items]
            inserted = self.persistent.archive_messages(messages)
        except Exception as exc:
            self.publish_stats(failed=1, last_error=exc)
            try:
                self.recover_in_flight()
            except Exception:
                pass
            raise

        try:
            pipeline = self.redis.client.pipeline()
            for item in items:
                pipeline.lrem(self.key("messages:processing"), 1, item)
            pipeline.execute()
        except Exception as exc:
            self.publish_stats(failed=1, last_error=exc)
            raise StorageUnavailable("归档程序清理在途消息失败") from exc

        self.publish_stats(inserted=inserted or 0, processed=len(items))
        return len(items)

    def run_forever(self):
        self.publish_stats(started=True)
        recovered = self.recover_in_flight()
        print(
            f"归档程序启动：prefix={self.config.REDIS_PREFIX}，"
            f"batch_size={self.batch_size}，interval={self.interval_seconds}s，"
            f"recovered_in_flight={recovered}",
            flush=True,
        )
        while True:
            archived = self.drain_once()
            if archived:
                stats = self.stats_snapshot()
                print(
                    f"已归档 {archived} 条消息，"
                    f"累计入库={stats.get('inserted_total', 0)}，"
                    f"累计确认={stats.get('archived_total', 0)}，"
                    f"积压={stats.get('pending_depth', 0)}",
                    flush=True,
                )
            else:
                time.sleep(self.interval_seconds)


def main():
    parser = argparse.ArgumentParser(description="Redis 热消息归档到 MySQL")
    parser.add_argument("--once", action="store_true", help="只执行一轮归档后退出")
    parser.add_argument("--stats", action="store_true", help="读取并打印归档状态")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--interval", type=float, default=None)
    args = parser.parse_args()

    worker = ArchiveWorker(Config, args.batch_size, args.interval)
    if args.stats:
        print(
            json.dumps(
                worker.stats_snapshot(),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return
    if args.once:
        worker.publish_stats(started=True)
        recovered = worker.recover_in_flight()
        archived = worker.drain_once()
        print(f"recovered_in_flight={recovered}，archived={archived}")
        print(
            json.dumps(
                worker.stats_snapshot(),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return
    try:
        worker.run_forever()
    except KeyboardInterrupt:
        print("归档程序已停止", flush=True)


if __name__ == "__main__":
    main()
