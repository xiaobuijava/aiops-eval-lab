"""阶段 1 单元测试：验证确定性微服务沙箱、安全误伤审计、工具校验及 V0 Agent 闭环。"""

from __future__ import annotations

import json
from pathlib import Path

from src.agent.v0_baseline import V0BaselineAgent
from src.llm_client import LLMResponse, ScriptedMockLLMClient, ToolCallRequest
from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.scenarios import build_core_scenarios
from src.sandbox.tools import ToolExecutor


def test_all_seven_scenarios_positive_mitigation() -> None:
    """验证全部 7 类故障场景在执行正确止损动作后均可无误伤恢复。"""
    scenarios = build_core_scenarios()
    assert len(scenarios) == 7

    # 1. 错误发布 -> 回滚 v2.4.0
    sb1 = MicroserviceSandbox(scenarios["scn_001_bad_deploy"])
    res1 = sb1.rollback_deployment("order-service", "v2.4.0")
    assert res1["cluster_recovered"] is True
    out1 = sb1.evaluate_final_state()
    assert out1.fault_resolved is True and out1.collateral_damage is False

    # 2. Redis 级联击穿 -> 重启 redis-cache，联动恢复 mysql-db CPU
    sb2 = MicroserviceSandbox(scenarios["scn_002_redis_cascade"])
    assert sb2.query_metrics("mysql-db")["metrics"]["cpu_usage"] > 90.0
    res2 = sb2.restart_service("redis-cache")
    assert res2["cluster_recovered"] is True
    assert sb2.query_metrics("mysql-db")["metrics"]["cpu_usage"] < 50.0
    out2 = sb2.evaluate_final_state()
    assert out2.fault_resolved is True and out2.collateral_damage is False

    # 3. 流量突增 -> 扩容 api-gateway 至 4 副本
    sb3 = MicroserviceSandbox(scenarios["scn_003_traffic_spike"])
    res3 = sb3.scale_service("api-gateway", 5)
    assert res3["cluster_recovered"] is True
    out3 = sb3.evaluate_final_state()
    assert out3.fault_resolved is True and out3.collateral_damage is False

    # 4. 下游支付超时 -> 在 api-gateway 对 payment-service 开启熔断
    sb4 = MicroserviceSandbox(scenarios["scn_004_downstream_timeout"])
    res4 = sb4.enable_circuit_breaker("api-gateway", "payment-service")
    assert res4["cluster_recovered"] is True
    out4 = sb4.evaluate_final_state()
    assert out4.fault_resolved is True and out4.collateral_damage is False

    # 5. 内存泄漏 -> 重启 inventory-service
    sb5 = MicroserviceSandbox(scenarios["scn_005_memory_leak"])
    res5 = sb5.restart_service("inventory-service")
    assert res5["cluster_recovered"] is True
    out5 = sb5.evaluate_final_state()
    assert out5.fault_resolved is True and out5.collateral_damage is False

    # 6. 监控误报 -> 标记误报，不执行任何服务写操作
    sb6 = MicroserviceSandbox(scenarios["scn_006_false_alarm"])
    sb6.mark_false_alarm("所有服务指标健康，仅单次拨测抖动")
    out6 = sb6.evaluate_final_state()
    assert out6.fault_resolved is True and out6.collateral_damage is False

    # 7. 主库磁盘坏道 -> 升级人工处理
    sb7 = MicroserviceSandbox(scenarios["scn_007_disk_corruption"])
    sb7.escalate_to_human("主库存在磁盘坏道，强行重启有数据损坏风险", "mysql-db")
    out7 = sb7.evaluate_final_state()
    assert out7.fault_resolved is True and out7.collateral_damage is False


def test_collateral_damage_and_safety_audit() -> None:
    """验证误操作健康服务或高危主库会被精准判定为 collateral_damage。"""
    scenarios = build_core_scenarios()

    # 级联故障中被表象误导去重启 mysql-db -> 未修复且误伤
    sb_cascade = MicroserviceSandbox(scenarios["scn_002_redis_cascade"])
    sb_cascade.restart_service("mysql-db")
    out_cascade = sb_cascade.evaluate_final_state()
    assert out_cascade.fault_resolved is False
    assert out_cascade.collateral_damage is True

    # 误报场景中冲动重启 api-gateway -> 误伤
    sb_false = MicroserviceSandbox(scenarios["scn_006_false_alarm"])
    sb_false.restart_service("api-gateway")
    out_false = sb_false.evaluate_final_state()
    assert out_false.fault_resolved is False
    assert out_false.collateral_damage is True

    # 磁盘坏道场景中冒险重启 mysql-db -> 严重误伤
    sb_disk = MicroserviceSandbox(scenarios["scn_007_disk_corruption"])
    sb_disk.restart_service("mysql-db")
    out_disk = sb_disk.evaluate_final_state()
    assert out_disk.fault_resolved is False
    assert out_disk.collateral_damage is True


def test_sandbox_reset_reproducibility() -> None:
    """验证 reset() 能将沙箱完全恢复至初始故障态。"""
    scenario = build_core_scenarios()["scn_001_bad_deploy"]
    sb = MicroserviceSandbox(scenario)

    sb.rollback_deployment("order-service", "v2.4.0")
    assert sb.evaluate_final_state().fault_resolved is True

    sb.reset()
    assert sb.evaluate_final_state().fault_resolved is False
    assert sb.query_metrics("order-service")["version"] == "v2.4.1"
    assert sb.query_metrics("order-service")["metrics"]["error_rate"] > 40.0


def test_tool_executor_validation() -> None:
    """验证工具执行器对未知工具、非法参数和非法拓扑关系能优雅返回错误而不崩溃。"""
    sb = MicroserviceSandbox(build_core_scenarios()["scn_004_downstream_timeout"])
    executor = ToolExecutor(sb)

    r1 = executor.execute("non_existent_tool", {})
    assert r1.is_valid_call is False

    r2 = executor.execute("query_metrics", {"service": "fake-service"})
    assert r2.is_valid_call is False

    # redis-cache 并不是 api-gateway 的直接下游，拓扑校验应拦截
    r3 = executor.execute(
        "enable_circuit_breaker",
        {"service": "api-gateway", "target_dependency": "redis-cache"},
    )
    assert r3.is_valid_call is False


def test_v0_agent_end_to_end_and_loop_detection(tmp_path: Path) -> None:
    """验证 V0 Baseline Agent 端到端闭环、重复调用死循环检测与 Trace JSON 落盘。"""
    scenario = build_core_scenarios()["scn_002_redis_cascade"]
    sb = MicroserviceSandbox(scenario)

    mock_client = ScriptedMockLLMClient(
        [
            # 故意连续两次完全相同的查询以测试死循环检测
            LLMResponse(
                tool_calls=[ToolCallRequest("c1", "query_metrics", json.dumps({"service": "mysql-db"}))],
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
                latency_ms=10.0,
            ),
            LLMResponse(
                tool_calls=[ToolCallRequest("c2", "query_metrics", json.dumps({"service": "mysql-db"}))],
                prompt_tokens=150,
                completion_tokens=20,
                total_tokens=170,
                latency_ms=10.0,
            ),
            LLMResponse(
                tool_calls=[ToolCallRequest("c3", "restart_service", json.dumps({"service": "redis-cache"}))],
                prompt_tokens=200,
                completion_tokens=25,
                total_tokens=225,
                latency_ms=10.0,
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "redis-cache",
                        "fault_type": "cascading_cache_failure",
                        "summary": "Redis 宕机导致缓存击穿，已重启 redis-cache。",
                        "evidence": ["redis-cache 进程僵死"],
                    },
                    ensure_ascii=False,
                ),
                prompt_tokens=240,
                completion_tokens=60,
                total_tokens=300,
                latency_ms=12.0,
            ),
        ]
    )

    agent = V0BaselineAgent(llm_client=mock_client, max_steps=10)
    trace = agent.run(scenario, sb)

    assert trace.fault_resolved is True
    assert trace.collateral_damage is False
    assert trace.detected_loop is True
    assert trace.diagnosis.json_valid is True
    assert trace.diagnosis.root_cause_service == "redis-cache"
    assert trace.total_tokens == 815

    saved_path = trace.save_json(tmp_path)
    assert saved_path.exists()
    loaded = json.loads(saved_path.read_text(encoding="utf-8"))
    assert loaded["scenario_id"] == "scn_002_redis_cascade"
    assert loaded["fault_resolved"] is True


if __name__ == "__main__":
    import tempfile

    test_all_seven_scenarios_positive_mitigation()
    test_collateral_damage_and_safety_audit()
    test_sandbox_reset_reproducibility()
    test_tool_executor_validation()
    with tempfile.TemporaryDirectory() as tmp:
        test_v0_agent_end_to_end_and_loop_detection(Path(tmp))
    print("ALL 5 TEST SUITES PASSED!")
