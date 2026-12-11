import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from channel import publish_setting


class BackupEditSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_mapping_edits_the_original_backup_message(self):
        source = SimpleNamespace(message_id=42, text="updated", entities=[])
        context = SimpleNamespace()
        config = {"channel_id": -1001, "backup_channel_use_telethon": False}
        mapping = {
            "backup_channel_id": -1002,
            "backup_message_id": 99,
            "transport": "bot",
        }

        with (
            patch.object(publish_setting, "_backup_post_mapping", return_value=mapping),
            patch.object(
                publish_setting,
                "_edit_backup_post_via_bot",
                new_callable=AsyncMock,
            ) as edit,
            patch.object(publish_setting, "_record_backup_post_mapping"),
            patch.object(
                publish_setting,
                "_mirror_main_post_to_backup",
                new_callable=AsyncMock,
            ) as mirror,
        ):
            synced = await publish_setting._sync_main_post_edit_to_one_backup(
                context,
                source,
                config,
                backup_channel_id=-1002,
            )

        self.assertTrue(synced)
        edit.assert_awaited_once_with(context, -1002, 99, source)
        mirror.assert_not_awaited()

    async def test_missing_mapping_does_not_republish_an_edited_post(self):
        source = SimpleNamespace(message_id=42, text="updated", entities=[])
        context = SimpleNamespace()
        config = {"channel_id": -1001, "backup_channel_use_telethon": False}

        with (
            patch.object(publish_setting, "_backup_post_mapping", return_value={}),
            patch.object(publish_setting, "_collect_cloned_history_mappings", return_value={}),
            patch.object(
                publish_setting,
                "_mirror_main_post_to_backup",
                new_callable=AsyncMock,
            ) as mirror,
        ):
            synced = await publish_setting._sync_main_post_edit_to_one_backup(
                context,
                source,
                config,
                backup_channel_id=-1002,
            )

        self.assertFalse(synced)
        mirror.assert_not_awaited()

    async def test_failed_edit_does_not_replace_original_with_new_post(self):
        source = SimpleNamespace(message_id=42, text="updated", entities=[])
        context = SimpleNamespace()
        config = {"channel_id": -1001, "backup_channel_use_telethon": False}
        mapping = {"backup_channel_id": -1002, "backup_message_id": 99}

        with (
            patch.object(publish_setting, "_backup_post_mapping", return_value=mapping),
            patch.object(
                publish_setting,
                "_edit_backup_post_via_bot",
                new_callable=AsyncMock,
                side_effect=RuntimeError("message cannot be edited"),
            ),
            patch.object(
                publish_setting,
                "_mirror_main_post_to_backup",
                new_callable=AsyncMock,
            ) as mirror,
        ):
            synced = await publish_setting._sync_main_post_edit_to_one_backup(
                context,
                source,
                config,
                backup_channel_id=-1002,
            )

        self.assertFalse(synced)
        mirror.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
