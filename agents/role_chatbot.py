from services.chatbot_engine import process_chatbot_message


def process_role_chat_message(role, user_id, message):
    return process_chatbot_message(role=role, user_id=user_id, message=message)
