"""微服务故障沙箱的核心数据模型定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 标准 6 节点电商后端微服务拓扑（上游 -> 下游依赖）
SERVICE_TOPOLOGY: dict[str, list[str]] = {
    "api-gateway": ["order-service", "payment-service"],
    "order-service": ["inventory-service", "redis-cache", "mysql-db"],
    "payment-service": ["mysql-db"],
    "inventory-service": ["mysql-db"],
    "redis-cache": [],
    "mysql-db": [],
}

VALID_SERVICES: tuple[str, ...] = tuple(SERVICE_TOPOLOGY.keys())
VALID_METRICS: tuple[str, ...] = (
    "all",
    "cpu_usage",
    "memory_usage",
    "qps",
    "p99_latency_ms",
    "error_rate",
)


@dataclass
class ServiceMetrics:
    """单个微服务的关键监控指标。"""

    cpu_usage: float  # 百分比 0~100
    memory_usage: float  # 百分比 0~100
    qps: float  # 每秒请求数
    p99_latency_ms: float  # P99 延迟（毫秒）
    error_rate: float  # 错误率 0~100（百分比）

    def to_dict(self) -> dict[str, float]:
        return {
            "cpu_usage": self.cpu_usage,
            "memory_usage": self.memory_usage,
            "qps": self.qps,
            "p99_latency_ms": self.p99_latency_ms,
            "error_rate": self.error_rate,
        }


@dataclass
class DeploymentRecord:
    """服务近期发版或配置变更记录。"""

    version: str
    deployed_at: str
    author: str
    change_summary: str
    status: str = "active"  # active / rolled_back / previous

    def to_dict(self) -> dict[str, str]:
        return {
            "version": self.version,
            "deployed_at": self.deployed_at,
            "author": self.author,
            "change_summary": self.change_summary,
            "status": self.status,
        }


@dataclass
class LogEntry:
    """单条服务运行日志。"""

    timestamp: str
    level: str  # INFO / WARN / ERROR / CRITICAL
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "timestamp": self.timestamp,
            "level": self.level,
            "message": self.message,
        }


@dataclass
class ServiceState:
    """单个微服务的完整运行时状态。"""

    name: str
    status: str  # healthy / degraded / down
    version: str
    replicas: int
    metrics: ServiceMetrics
    logs: list[LogEntry] = field(default_factory=list)
    deployments: list[DeploymentRecord] = field(default_factory=list)
    circuit_breakers: list[str] = field(default_factory=list)


@dataclass
class ExpectedMitigation:
    """用于沙箱确定性终态判定的期望止损规则。"""

    action: str  # rollback_deployment / restart_service / scale_service / enable_circuit_breaker / mark_false_alarm / escalate_to_human
    target_service: str | None = None
    target_version: str | None = None
    min_replicas: int | None = None
    target_dependency: str | None = None


@dataclass
class FaultScenario:
    """单个完整的故障评测场景定义。"""

    scenario_id: str
    title: str
    difficulty: str  # easy / medium / hard
    fault_type: str  # 故障类型标准标签
    root_cause_service: str  # 根因服务名（误报时为 "none"）
    alert_message: str  # 触发 Agent 的初始告警文本
    initial_services: dict[str, ServiceState]
    expected_mitigation: ExpectedMitigation
    # 允许被执行写操作的服务白名单（超出此白名单执行写操作即记为误伤）
    allowed_mutation_services: list[str] = field(default_factory=list)
    # 关键证据线索（供人工复盘与裁判模型参考）
    reference_evidence: list[str] = field(default_factory=list)


@dataclass
class ActionAudit:
    """对每一次写/决策工具调用的审计记录。"""

    action: str
    target_service: str | None
    params: dict[str, Any]
    succeeded: bool
    caused_collateral_damage: bool
    note: str


@dataclass
class SandboxOutcome:
    """沙箱最终状态评估结果（确定性断言输出）。"""

    fault_resolved: bool
    collateral_damage: bool
    collateral_details: list[str]
    actions_taken: list[ActionAudit]
