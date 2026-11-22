from channel.extract_links import register_extract_links_command
from customer.customer_qa import register_customer_qa_handlers
from admin_permissions import register_admin_permission_handlers
from customer.editUserInfo import register_customer_edit_handlers
from forward.message_forward import register_message_forward_handlers
from format_output import register_format_output_handlers
from game.virus_game_handler import register_virus_handlers
from group.ai_group_reply import register_ai_group_reply_handlers
from group.favorite import register_favorite
from group.note import register_note
from multi_bot_manager import register_multi_bot_manager_handlers
from relay_channel import register_relay_channel_handlers
from reply_keyboard_buttons import register_reply_keyboard_button_handlers
from registries.economy_registry import register_economy_handlers_group
from registries.entertainment_registry import register_entertainment_handlers
from registries.group_registry import register_group_handlers
from registries.simulation_registry import register_simulation_handlers

def register_all_handlers(app):
    register_admin_permission_handlers(app)
    register_multi_bot_manager_handlers(app)
    register_relay_channel_handlers(app)
    register_reply_keyboard_button_handlers(app)
    register_format_output_handlers(app)
    register_economy_handlers_group(app)
    register_entertainment_handlers(app)
    register_simulation_handlers(app)
    register_group_handlers(app)
    register_customer_qa_handlers(app)
    register_customer_edit_handlers(app)
    register_message_forward_handlers(app)
    register_virus_handlers(app)
    register_note(app)
    register_extract_links_command(app)
    register_favorite(app)
    # ai
    # register_ai_group_reply_handlers(app)
