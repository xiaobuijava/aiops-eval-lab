"""统一大模型调用封装层（支持 OpenAI 兼容协议 + 本地 Mock 模式）。

负责人设计要点：
- 将模型调用抽象成统一的 BaseLLMClient 接口，并集中记录 Token 与耗时；
- 这样上层 Agent 与评测代码完全不耦合某一家具体模型厂商，且支持离线 Mock 回归测试。
"""

from __future__ import annotations

import json
import random
import time
import urllib.error
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

from src.config import LLMConfig


def _is_retryable_error(exc: Exception) -> bool:
    """判断异常是否属于可重试的瞬时故障（429 限流 / 5xx 服务端抖动 / 超时 / 连接中断）。"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 429, 500, 502, 503, 504)
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return True

    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code in (408, 429, 500, 502, 503, 504)

    name = exc.__class__.__name__.lower()
    return any(k in name for k in ("ratelimit", "timeout", "connection", "internalserver", "serviceunavailable"))


def call_with_exponential_backoff(
    fn: Callable[[], Any],
    max_retries: int = 3,
    base_backoff_sec: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    """带随机抖动（Jitter）的指数退避重试封装，避免并发评测时集中撞击 429 限流。"""
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:
            if attempt >= max_retries or not _is_retryable_error(exc):
                raise
            delay = base_backoff_sec * (2**attempt) + random.uniform(0.0, 0.25 * base_backoff_sec)
            sleep_fn(delay)
            attempt += 1


@dataclass
class ToolCallRequest:
    """模型发起的单次工具调用请求。"""

    call_id: str
    name: str
    arguments_raw: str

    def parse_arguments(self) -> tuple[dict[str, Any] | None, str | None]:
        """解析工具入参 JSON；若格式非法则返回错误原因而不抛出异常。"""
        if not self.arguments_raw or not self.arguments_raw.strip():
            return {}, None
        try:
            parsed = json.loads(self.arguments_raw)
        except json.JSONDecodeError as exc:
            return None, f"JSON 解析失败: {exc}"
        if not isinstance(parsed, dict):
            return None, "工具参数必须是 JSON 对象（字典）"
        return parsed, None


@dataclass
class LLMResponse:
    """标准化后的单轮模型返回结果。"""

    content: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    model_name: str = ""


class BaseLLMClient(ABC):
    """模型客户端抽象基类。"""

    @abstractmethod
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        """发送对话消息并返回标准化响应。"""


class OpenAICompatibleClient(BaseLLMClient):
    """兼容 OpenAI Chat Completions 协议的客户端（DeepSeek / Qwen / GLM / OpenAI 通用）。

    优先使用官方 openai SDK；若当前环境未安装第三方包，自动回退至 Python 标准库 urllib 实现，
    确保零依赖环境下填好 .env 同样可直接调用真实大模型 API。
    """

    def __init__(
        self,
        config: LLMConfig,
        timeout: float = 60.0,
        max_retries: int = 3,
        base_backoff_sec: float = 1.0,
    ) -> None:
        if not config.is_configured:
            raise ValueError(
                "未检测到有效的 LLM_API_KEY。请先将 .env.example 复制为 .env 并填入密钥，"
                "或使用 --mock 参数在离线演示模式下运行。"
            )
        self._config = config
        self._timeout = timeout
        self._max_retries = max_retries
        self._base_backoff_sec = base_backoff_sec
        try:
            from openai import OpenAI

            self._client: Any = OpenAI(
                api_key=config.api_key,
                base_url=config.base_url,
                timeout=timeout,
                max_retries=0,  # 统一由外层指数退避封装管理重试策略
            )
        except ImportError:
            self._client = None

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        if self._client is not None:
            return call_with_exponential_backoff(
                lambda: self._chat_via_sdk(messages, tools, temperature),
                max_retries=self._max_retries,
                base_backoff_sec=self._base_backoff_sec,
            )
        return call_with_exponential_backoff(
            lambda: self._chat_via_urllib(messages, tools, temperature),
            max_retries=self._max_retries,
            base_backoff_sec=self._base_backoff_sec,
        )

    def _chat_via_sdk(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float,
    ) -> LLMResponse:
        start = time.perf_counter()
        kwargs: dict[str, Any] = {
            "model": self._config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        resp = self._client.chat.completions.create(**kwargs)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)

        choice_msg = resp.choices[0].message
        tool_calls: list[ToolCallRequest] = []
        if choice_msg.tool_calls:
            for tc in choice_msg.tool_calls:
                tool_calls.append(
                    ToolCallRequest(
                        call_id=tc.id,
                        name=tc.function.name,
                        arguments_raw=tc.function.arguments or "{}",
                    )
                )

        usage = resp.usage
        return LLMResponse(
            content=choice_msg.content or "",
            tool_calls=tool_calls,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            total_tokens=usage.total_tokens if usage else 0,
            latency_ms=latency_ms,
            model_name=self._config.model,
        )

    def _chat_via_urllib(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float,
    ) -> LLMResponse:
        import urllib.request

        start = time.perf_counter()
        url = self._config.base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        req = urllib.request.Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._config.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        choice_msg = body["choices"][0]["message"]
        tool_calls: list[ToolCallRequest] = []
        for tc in choice_msg.get("tool_calls") or []:
            tool_calls.append(
                ToolCallRequest(
                    call_id=tc["id"],
                    name=tc["function"]["name"],
                    arguments_raw=tc["function"].get("arguments") or "{}",
                )
            )

        usage = body.get("usage") or {}
        return LLMResponse(
            content=choice_msg.get("content") or "",
            tool_calls=tool_calls,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            total_tokens=int(usage.get("total_tokens", 0)),
            latency_ms=latency_ms,
            model_name=self._config.model,
        )


class ScriptedMockLLMClient(BaseLLMClient):
    """脚本化本地 Mock 客户端（无需真实 API Key，用于离线演示与自动化测试）。

    按预设轮次依次返回工具调用或最终诊断 JSON，同时模拟 Token 与耗时统计。
    """

    def __init__(self, scripted_responses: list[LLMResponse], model_name: str = "mock-llm") -> None:
        self._responses = list(scripted_responses)
        self._cursor = 0
        self._model_name = model_name

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        if self._cursor >= len(self._responses):
            return LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "unknown",
                        "fault_type": "unknown",
                        "summary": "Mock 响应脚本已耗尽，未产出最终诊断。",
                        "evidence": [],
                    },
                    ensure_ascii=False,
                ),
                prompt_tokens=120,
                completion_tokens=40,
                total_tokens=160,
                latency_ms=5.0,
                model_name=self._model_name,
            )

        resp = self._responses[self._cursor]
        self._cursor += 1
        if not resp.model_name:
            resp.model_name = self._model_name
        return resp
