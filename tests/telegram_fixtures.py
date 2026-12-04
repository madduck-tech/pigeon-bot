"""Telegram test responses shared by fake sessions."""


def bot_info(bot_id: int, first_name: str, username: str) -> dict:
    """Return a Bot API getMe response, including the BotFullInfo capabilities."""
    return {
        "id": bot_id,
        "is_bot": True,
        "first_name": first_name,
        "username": username,
        "can_join_groups": True,
        "can_read_all_group_messages": False,
        "supports_guest_queries": False,
        "supports_inline_queries": False,
        "needs_inline_query_location": False,
        "can_connect_to_business": False,
        "has_main_web_app": False,
        "has_topics_enabled": False,
        "allows_users_to_create_topics": False,
        "has_topic_sidebar": False,
        "can_manage_bots": False,
        "supports_join_request_queries": False,
    }
