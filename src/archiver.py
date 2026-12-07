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
            return 0

        try:
            messages = [json.loads(item) for item in items]
            self.persistent.archive_messages(messages)
        except Exception:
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
            raise StorageUnavailable("归档程序清理在途消息失败") from exc
        return len(items)

    def run_forever(self):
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
                print(f"已归档 {archived} 条消息", flush=True)
            else:
                time.sleep(self.interval_seconds)


def main():
    parser = argparse.ArgumentParser(description="Redis 热消息归档到 MySQL")
    parser.add_argument("--once", action="store_true", help="只执行一轮归档后退出")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--interval", type=float, default=None)
    args = parser.parse_args()

    worker = ArchiveWorker(Config, args.batch_size, args.interval)
    if args.once:
        recovered = worker.recover_in_flight()
        archived = worker.drain_once()
        print(f"recovered_in_flight={recovered}，archived={archived}")
        return
    try:
        worker.run_forever()
    except KeyboardInterrupt:
        print("归档程序已停止", flush=True)


if __name__ == "__main__":
    main()
