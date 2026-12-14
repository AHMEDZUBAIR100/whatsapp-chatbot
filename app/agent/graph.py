import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.state import AgentState
from app.agent.tools import AGENT_TOOLS
from app.core.config import Settings
from app.db.session import get_session_factory
from app.rag.retriever import RAGService
from app.services.prompts import build_system_prompt


class AgentServiceError(RuntimeError):
    """Raised when the LangGraph agent fails, times out, or produces an empty reply."""


@dataclass(slots=True)
class AgentResult:
    """Final output returned by a LangGraph agent run."""

    reply_text: str
    handoff_requested: bool
    tool_calls_made: list[str]


def _extract_text_content(content: Any) -> str:
    """Normalize string or block-list AIMessage content into plain text."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                if block.strip():
                    parts.append(block.strip())
            elif isinstance(block, dict):
                if block.get("type") == "text" or "text" in block:
                    text = str(block.get("text", "")).strip()
                    if text:
                        parts.append(text)
        return "\n".join(parts).strip()
    return str(content or "").strip()


def _history_to_messages(history: list[dict[str, str]]) -> list[BaseMessage]:
    converted: list[BaseMessage] = []
    for item in history:
        role = item.get("role", "user").strip().lower()
        content = item.get("content", "")
        if role == "system":
            continue
        if role in {"assistant", "model", "human_agent"}:
            converted.append(AIMessage(content=content))
        else:
            converted.append(HumanMessage(content=content))
    return converted


def build_agent_graph(
    llm: BaseChatModel,
    rag_service: RAGService | None = None,
):
    """Build and compile the Phase 5 LangGraph StateGraph."""
    llm_with_tools = llm.bind_tools(AGENT_TOOLS)
    tool_node = ToolNode(AGENT_TOOLS)

    async def retrieve_rag(state: AgentState) -> dict[str, str]:
        if rag_service is None:
            return {"retrieved_context": ""}

        latest_query = ""
        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, HumanMessage):
                latest_query = _extract_text_content(msg.content)
                if latest_query:
                    break

        if not latest_query:
            return {"retrieved_context": ""}

        try:
            ctx = await rag_service.retrieve_context(latest_query)
            return {"retrieved_context": ctx}
        except Exception:
            return {"retrieved_context": ""}
        finally:
            store = getattr(rag_service, "knowledge_store", None)
            close_fn = getattr(store, "close", None)
            if callable(close_fn):
                await close_fn()

    async def agent_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        configurable = config.get("configurable") or {}
        settings: Settings = configurable["settings"]
        now_local = datetime.now(ZoneInfo(settings.clinic_timezone))
        dt_str = now_local.strftime("%A, %Y-%m-%d %H:%M %Z")

        sys_prompt = build_system_prompt(
            business_name=settings.business_name,
            retrieved_context=state.get("retrieved_context") or None,
            include_tool_guidance=True,
            current_datetime_str=dt_str,
        )
        response = await llm_with_tools.ainvoke(
            [SystemMessage(content=sys_prompt), *state["messages"]],
            config=config,
        )
        return {"messages": [response]}

    graph = StateGraph(AgentState)
    graph.add_node("retrieve_rag", retrieve_rag)
    graph.add_node("agent_node", agent_node)
    graph.add_node("tools", tool_node)

    graph.add_edge(START, "retrieve_rag")
    graph.add_edge("retrieve_rag", "agent_node")
    graph.add_conditional_edges("agent_node", tools_condition)
    graph.add_edge("tools", "agent_node")

    return graph.compile()


class AgentService:
    """High-level LangGraph agent orchestrator for tool-calling WhatsApp conversations."""

    def __init__(
        self,
        settings: Settings,
        rag_service: RAGService | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        llm: BaseChatModel | None = None,
    ) -> None:
        self.settings = settings
        self.rag_service = rag_service
        self.session_factory = session_factory
        self._llm = llm
        self._compiled_graph = None

    def _get_llm(self) -> BaseChatModel:
        if self._llm is not None:
            return self._llm

        provider = self.settings.llm_provider.strip().lower()
        if provider == "gemini":
            if not self.settings.gemini_api_key:
                raise AgentServiceError("GEMINI_API_KEY is not configured")
            self._llm = ChatGoogleGenerativeAI(
                model=self.settings.llm_model,
                google_api_key=self.settings.gemini_api_key,
                temperature=self.settings.llm_temperature,
                max_output_tokens=self.settings.llm_max_output_tokens,
                timeout=self.settings.llm_timeout_seconds,
            )
            return self._llm

        if provider == "openai":
            if not self.settings.openai_api_key:
                raise AgentServiceError("OPENAI_API_KEY is not configured")
            try:
                from langchain_openai import ChatOpenAI
            except ImportError as exc:
                raise AgentServiceError(
                    "langchain-openai package is not installed."
                ) from exc
            self._llm = ChatOpenAI(
                model=self.settings.llm_model,
                api_key=self.settings.openai_api_key,
                temperature=self.settings.llm_temperature,
                max_tokens=self.settings.llm_max_output_tokens,
                timeout=self.settings.llm_timeout_seconds,
            )
            return self._llm

        raise AgentServiceError(
            f"Unsupported LLM_PROVIDER for agent: {self.settings.llm_provider}"
        )

    def _get_graph(self):
        if self._compiled_graph is None:
            self._compiled_graph = build_agent_graph(
                llm=self._get_llm(),
                rag_service=self.rag_service,
            )
        return self._compiled_graph

    async def run(
        self,
        history: list[dict[str, str]],
        customer_id: str,
        wa_id: str,
        conversation_id: str,
    ) -> AgentResult:
        """Execute the LangGraph workflow for the current conversation turn."""
        messages = _history_to_messages(history)
        if not messages:
            raise AgentServiceError("Cannot run agent with an empty message history.")

        graph = self._get_graph()
        active_session_factory = self.session_factory or get_session_factory()
        recursion_limit = max(self.settings.agent_max_tool_iterations * 2 + 4, 14)

        config: RunnableConfig = {
            "configurable": {
                "customer_id": customer_id,
                "wa_id": wa_id,
                "conversation_id": conversation_id,
                "session_factory": active_session_factory,
                "settings": self.settings,
            },
            "recursion_limit": recursion_limit,
        }

        initial_state: AgentState = {
            "messages": messages,
            "customer_id": customer_id,
            "wa_id": wa_id,
            "conversation_id": conversation_id,
            "retrieved_context": "",
            "handoff_requested": False,
        }

        try:
            final_state = await asyncio.wait_for(
                graph.ainvoke(initial_state, config=config),
                timeout=max(self.settings.llm_timeout_seconds * 2, 30.0),
            )
        except TimeoutError as exc:
            raise AgentServiceError("Agent workflow timed out.") from exc
        except AgentServiceError:
            raise
        except Exception as exc:
            raise AgentServiceError(f"Agent execution failed: {exc}") from exc

        output_messages: list[BaseMessage] = final_state.get("messages", [])
        tool_calls_made: list[str] = []
        for msg in output_messages[len(messages) :]:
            if isinstance(msg, ToolMessage) and msg.name:
                tool_calls_made.append(msg.name)

        reply_text = ""
        for msg in reversed(output_messages):
            if isinstance(msg, AIMessage) and not msg.tool_calls:
                reply_text = _extract_text_content(msg.content)
                if reply_text:
                    break

        if not reply_text:
            raise AgentServiceError("Agent returned an empty response.")

        return AgentResult(
            reply_text=reply_text,
            handoff_requested="escalate_to_human" in tool_calls_made,
            tool_calls_made=tool_calls_made,
        )
