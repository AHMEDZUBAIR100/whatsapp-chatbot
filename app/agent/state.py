from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """State carried across nodes in the LangGraph customer support workflow."""

    messages: Annotated[list[BaseMessage], add_messages]
    customer_id: str
    wa_id: str
    conversation_id: str
    retrieved_context: str
    handoff_requested: bool
