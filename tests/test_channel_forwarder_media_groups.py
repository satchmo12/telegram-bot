import unittest
from types import SimpleNamespace
from unittest.mock import patch

from channel import channel_forwarder


class _PendingTask:
    def done(self):
        return False

    def cancel(self):
        pass


def _close_scheduled_coroutine(coroutine):
    coroutine.close()
    return _PendingTask()


def _album_message(message_id, *, caption=None):
    return SimpleNamespace(
        message_id=message_id,
        chat=SimpleNamespace(id=-2001),
        is_automatic_forward=True,
        sender_chat=SimpleNamespace(
            id=-1001,
            type=SimpleNamespace(name="CHANNEL"),
        ),
        forward_origin=None,
        reply_to_message=None,
        media_group_id="album-1",
        photo=[SimpleNamespace(file_id=f"photo-{message_id}")],
        video=None,
        animation=None,
        document=None,
        text=None,
        entities=None,
        caption=caption,
        caption_entities=[],
    )


class ChannelForwarderMediaGroupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        channel_forwarder.MEDIA_GROUP_CACHE.clear()
        channel_forwarder.MEDIA_GROUP_TASKS.clear()

    async def asyncTearDown(self):
        channel_forwarder.MEDIA_GROUP_CACHE.clear()
        channel_forwarder.MEDIA_GROUP_TASKS.clear()

    async def test_captionless_album_images_are_collected_before_keyword_filtering(self):
        rule = {
            "enabled": True,
            "mode": "listen",
            "sources": [-1001],
            "targets": [-1002],
            "filter": "all",
            "include_words": ["保留"],
        }
        user_config = {"users": {"1": {"forward_rules": [rule]}}}
        context = SimpleNamespace(bot=SimpleNamespace(username="test_bot"))
        first = _album_message(10, caption="保留这组图片")
        second = _album_message(11)

        with (
            patch.object(channel_forwarder, "load_json", side_effect=[{}, user_config, {}, user_config]),
            patch.object(channel_forwarder, "is_channel_subscription_required", return_value=False),
            patch.object(channel_forwarder.asyncio, "create_task", side_effect=_close_scheduled_coroutine),
        ):
            await channel_forwarder.handle_message(SimpleNamespace(message=first), context)
            await channel_forwarder.handle_message(SimpleNamespace(message=second), context)

        key = channel_forwarder._get_media_group_key(first, 0)
        self.assertEqual(channel_forwarder.MEDIA_GROUP_CACHE[key], [first, second])


if __name__ == "__main__":
    unittest.main()
