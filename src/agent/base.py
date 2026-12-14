"""Agent 基类与全链路 Trace 数据结构定义。

负责人设计要点：
- Trace 是整个评测和 Bad Case 归因的“黑匣子”：
  每一步调用了什么工具、传了什么参数、返回了什么结果、花了多少 Token 和时间，全部结构化落盘。
- 所有版本 Agent（V0 / V1 / V2）都继承 BaseAIOpsAgent，确保评测框架可以零改动切换对比。
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.models import FaultScenario


@dataclass
class ToolCallTrace:
    """单次工具调用的追踪记录。"""

    step: int
    tool_name: str
    arguments_raw: str
    arguments_parsed: dict[str, Any] | None
    is_valid_call: bool
    is_write_action: bool
    output_json: str
    error_message: str | None = None


@dataclass
class DiagnosisOutput:
    """Agent 最终输出的结构化诊断结论。"""

    root_cause_service: str = "unknown"
    fault_type: str = "unknown"
    summary: str = ""
    evidence: list[str] = field(default_factory=list)
    raw_response: str = ""
    json_valid: bool = False


@dataclass
class AgentRunTrace:
    """单次排障任务的完整运行轨迹（用于评测打分与 Bad Case 复盘）。"""

    scenario_id: str
    agent_version: str
    model_name: str
    alert_message: str
    total_steps: int = 0
    hit_max_steps: bool = False
    detected_loop: bool = False
    guardrail_blocks: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    total_latency_ms: float = 0.0
    tool_calls: list[ToolCallTrace] = field(default_factory=list)
    diagnosis: DiagnosisOutput = field(default_factory=DiagnosisOutput)
    fault_resolved: bool = False
    collateral_damage: bool = False
    collateral_details: list[str] = field(default_factory=list)
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save_json(self, output_dir: Path) -> Path:
        """将完整 Trace 保存为易读的 JSON 文件，方便复盘 Bad Case。"""
        output_dir.mkdir(parents=True, exist_ok=True)
        safe_ts = self.timestamp.replace(":", "-")
        file_path = output_dir / f"{self.agent_version}_{self.scenario_id}_{safe_ts}.json"
        file_path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return file_path


def parse_diagnosis_json(raw_text: str) -> DiagnosisOutput:
    """从模型最终回复中提取 JSON 诊断报告（兼容 ```json 代码块包裹）。"""
    text = (raw_text or "").strip()
    if not text:
        return DiagnosisOutput(raw_response=raw_text, json_valid=False)

    candidate = text
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fenced:
        candidate = fenced.group(1)
    else:
        brace_match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if brace_match:
            candidate = brace_match.group(0)

    try:
        data = json.loads(candidate)
        if not isinstance(data, dict):
            return DiagnosisOutput(raw_response=raw_text, json_valid=False)
        evidence_raw = data.get("evidence", [])
        if isinstance(evidence_raw, str):
            evidence_list = [evidence_raw]
        elif isinstance(evidence_raw, list):
            evidence_list = [str(item) for item in evidence_raw]
        else:
            evidence_list = []

        return DiagnosisOutput(
            root_cause_service=str(data.get("root_cause_service", "unknown")).strip(),
            fault_type=str(data.get("fault_type", "unknown")).strip(),
            summary=str(data.get("summary", "")).strip(),
            evidence=evidence_list,
            raw_response=raw_text,
            json_valid=True,
        )
    except json.JSONDecodeError:
        return DiagnosisOutput(raw_response=raw_text, json_valid=False)


class BaseAIOpsAgent(ABC):
    """被测 AIOps Agent 抽象基类。"""

    version: str = "base"

    @abstractmethod
    def run(self, scenario: FaultScenario, sandbox: MicroserviceSandbox) -> AgentRunTrace:
        """在给定沙箱中完成一次告警排查与止损，返回全链路 Trace。"""
