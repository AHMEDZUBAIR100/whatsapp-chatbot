from app.db.models import Conversation, Customer, Message
from app.db.session import Base

__all__ = ["Base", "Customer", "Conversation", "Message"]
