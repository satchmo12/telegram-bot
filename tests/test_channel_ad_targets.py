import unittest

from channel import channel_ad_push


class _Member:
    def __init__(self, status, can_post_messages=False):
        self.status = status
        self.can_post_messages = can_post_messages


class ChannelAdTargetsTests(unittest.TestCase):
    def test_only_targeted_channel_is_selected_for_delivery(self):
        channels = {
            "-1001": {"title": "频道一"},
            "-1002": {"title": "频道二"},
        }
        ad = channel_ad_push._default_ad(1)
        ad["target_channel_ids"] = ["-1002"]

        self.assertEqual(
            channel_ad_push._delivery_channels(ad, channels),
            [("-1002", {"title": "频道二"})],
        )

    def test_all_channel_ad_still_uses_exclusion_list(self):
        channels = {
            "-1001": {"title": "频道一"},
            "-1002": {"title": "频道二"},
        }
        ad = channel_ad_push._default_ad(1)
        ad["exclude_channel_ids"] = ["-1001"]

        self.assertEqual(
            channel_ad_push._delivery_channels(ad, channels),
            [("-1002", {"title": "频道二"})],
        )

    def test_only_channel_admin_with_post_permission_is_manageable(self):
        self.assertTrue(channel_ad_push._can_post_in_channel(_Member("owner")))
        self.assertTrue(channel_ad_push._can_post_in_channel(_Member("administrator", True)))
        self.assertFalse(channel_ad_push._can_post_in_channel(_Member("administrator", False)))
        self.assertFalse(channel_ad_push._can_post_in_channel(_Member("member", True)))

    def test_selector_uses_one_channel_button_per_row(self):
        markup = channel_ad_push._channel_selector_markup(
            [("-1001", {"title": "频道一"}), ("-1002", {"title": "频道二"})]
        )
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "chad:channel:-1001")
        self.assertEqual(markup.inline_keyboard[1][0].callback_data, "chad:channel:-1002")


if __name__ == "__main__":
    unittest.main()
