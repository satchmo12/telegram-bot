import unittest

from telegram import MessageEntity
from telethon.tl.types import (
    MessageEntityBlockquote,
    MessageEntityBold,
    MessageEntityTextUrl,
    MessageEntityUrl,
)

from channel import channel_forwarder, telethon_forwarder


class ClearChannelLinksTests(unittest.TestCase):
    def test_protocol_clear_links_removes_named_link_but_keeps_other_formatting(self):
        text = "官网公告"
        entities = [
            MessageEntityBold(offset=0, length=len(text)),
            MessageEntityTextUrl(offset=0, length=2, url="https://example.com"),
        ]

        processed, processed_entities = telethon_forwarder._process_text_with_entities(
            text, {"clear_links": True}, entities
        )

        self.assertEqual(processed, text)
        self.assertTrue(any(isinstance(entity, MessageEntityBold) for entity in processed_entities))
        self.assertFalse(
            any(isinstance(entity, MessageEntityTextUrl) for entity in processed_entities)
        )

    def test_protocol_clear_links_removes_url_inside_blockquote(self):
        text = "查看 https://example.com"
        entities = [
            MessageEntityBlockquote(offset=0, length=len(text)),
            MessageEntityUrl(offset=3, length=len("https://example.com")),
        ]

        processed, processed_entities = telethon_forwarder._process_text_preserve_folds(
            text, {"clear_links": True}, entities
        )

        self.assertNotIn("https://", processed)
        self.assertFalse(any(isinstance(entity, MessageEntityUrl) for entity in processed_entities))

    def test_bot_api_clear_links_removes_text_link_entity_when_label_is_unchanged(self):
        text = "官网公告"
        entity = MessageEntity(
            type=MessageEntity.TEXT_LINK,
            offset=0,
            length=2,
            url="https://example.com",
        )

        processed, processed_entities = channel_forwarder._process_text_with_entities(
            text, {"clear_links": True}, [entity]
        )

        self.assertEqual(processed, text)
        self.assertEqual(processed_entities, [])

    def test_clear_links_removes_www_form(self):
        self.assertEqual(telethon_forwarder._clear_links("见 www.example.com"), "见")
        self.assertEqual(channel_forwarder._clear_links("见 www.example.com"), "见")


if __name__ == "__main__":
    unittest.main()
