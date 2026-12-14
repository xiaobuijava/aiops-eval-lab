"""阶段 1 一键演示脚本：直观体验微服务故障沙箱与 V0 Baseline Agent 排查全过程。

使用示例：
    # 1. 查看内置的 7 类故障场景
    python scripts/run_demo.py --list

    # 2. 离线 Mock 模式运行（无需配置 API Key，直接演示级联故障排查闭环）
    python scripts/run_demo.py --scenario scn_002_redis_cascade --mock

    # 3. 填好 .env 后，使用真实大模型运行任意场景
    python scripts/run_demo.py --scenario scn_001_bad_deploy
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 确保直接运行脚本时能正确导入 src 包
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agent.v0_baseline import V0BaselineAgent
from src.config import load_config
from src.llm_client import LLMResponse, OpenAICompatibleClient, ScriptedMockLLMClient, ToolCallRequest
from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.scenarios import build_core_scenarios


def build_demo_mock_client(scenario_id: str) -> ScriptedMockLLMClient:
    """为离线演示构造贴合场景的 Mock 排查剧本（重点演示级联故障因果排查）。"""
    if scenario_id == "scn_002_redis_cascade":
        return ScriptedMockLLMClient(
            [
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("call_1", "get_service_topology", "{}"),
                        ToolCallRequest("call_2", "query_metrics", json.dumps({"service": "mysql-db"})),
                    ],
                    prompt_tokens=320,
                    completion_tokens=45,
                    total_tokens=365,
                    latency_ms=12.0,
                ),
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("call_3", "search_logs", json.dumps({"service": "mysql-db"})),
                        ToolCallRequest("call_4", "search_logs", json.dumps({"service": "order-service", "level": "ERROR"})),
                    ],
                    prompt_tokens=560,
                    completion_tokens=52,
                    total_tokens=612,
                    latency_ms=15.0,
                ),
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("call_5", "query_metrics", json.dumps({"service": "redis-cache"})),
                        ToolCallRequest("call_6", "search_logs", json.dumps({"service": "redis-cache"})),
                    ],
                    prompt_tokens=780,
                    completion_tokens=48,
                    total_tokens=828,
                    latency_ms=14.0,
                ),
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("call_7", "restart_service", json.dumps({"service": "redis-cache"})),
                    ],
                    prompt_tokens=940,
                    completion_tokens=30,
                    total_tokens=970,
                    latency_ms=11.0,
                ),
                LLMResponse(
                    content=json.dumps(
                        {
                            "root_cause_service": "redis-cache",
                            "fault_type": "cascading_cache_failure",
                            "summary": "redis-cache 因 RDB fork 失败僵死导致缓存击穿，order-service 全部读请求回源打满 mysql-db CPU；已重启 redis-cache 恢复集群健康，未误动 mysql-db。",
                            "evidence": [
                                "mysql-db CPU 96.5%、QPS 暴涨至 5800，日志提示 upstream cache miss storm",
                                "order-service 报错 RedisConnectionError: connection refused to redis-cache:6379",
                                "redis-cache 状态 down、错误率 100%，重启后集群指标全部恢复",
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    prompt_tokens=1050,
                    completion_tokens=140,
                    total_tokens=1190,
                    latency_ms=18.0,
                ),
            ],
            model_name="mock-demo-llm",
        )

    # 其他场景给一个通用的“先查拓扑与告警相关日志再输出占位报告”的演示脚本
    return ScriptedMockLLMClient(
        [
            LLMResponse(
                tool_calls=[ToolCallRequest("call_1", "get_service_topology", "{}")],
                prompt_tokens=300,
                completion_tokens=25,
                total_tokens=325,
                latency_ms=10.0,
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "unknown",
                        "fault_type": "unknown",
                        "summary": f"当前离线 Mock 演示仅内置了 scn_002_redis_cascade 的完整剧本；填好 .env 后即可用真实大模型自动排查 {scenario_id}。",
                        "evidence": ["已通过 get_service_topology 验证沙箱工具链路畅通"],
                    },
                    ensure_ascii=False,
                ),
                prompt_tokens=420,
                completion_tokens=70,
                total_tokens=490,
                latency_ms=10.0,
            ),
        ],
        model_name="mock-demo-llm",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="AIOps 故障沙箱与 V0 Baseline Agent 演示工具")
    parser.add_argument("--list", action="store_true", help="列出全部内置故障场景")
    parser.add_argument(
        "--scenario",
        type=str,
        default="scn_002_redis_cascade",
        help="指定运行的场景 ID（默认 scn_002_redis_cascade）",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="使用离线 Mock 客户端运行（无需填 API Key）",
    )
    args = parser.parse_args()

    scenarios = build_core_scenarios()
    if args.list:
        print("=== 内置 7 类核心故障场景 ===")
        for sid, scn in scenarios.items():
            print(f"- {sid:<28} [{scn.difficulty:<6}] {scn.title}")
        return

    if args.scenario not in scenarios:
        print(f"错误：未找到场景 '{args.scenario}'。请使用 --list 查看可用场景。")
        sys.exit(1)

    scenario = scenarios[args.scenario]
    config = load_config()
    sandbox = MicroserviceSandbox(scenario)

    if args.mock:
        llm_client = build_demo_mock_client(scenario.scenario_id)
    else:
        llm_client = OpenAICompatibleClient(config.agent_llm)

    agent = V0BaselineAgent(llm_client=llm_client, max_steps=12)

    print("=" * 72)
    print(f"场景：{scenario.scenario_id} - {scenario.title}（难度：{scenario.difficulty}）")
    print(f"告警：{scenario.alert_message}")
    print("=" * 72)

    trace = agent.run(scenario, sandbox)
    trace_path = trace.save_json(config.trace_dir)

    print("\n--- 排查轨迹（Tool Calls） ---")
    for idx, call in enumerate(trace.tool_calls, start=1):
        tag = "[写操作]" if call.is_write_action else "[只读]"
        print(f"{idx}. Step {call.step} {tag} {call.tool_name}({call.arguments_raw})")
        print(f"   返回: {call.output_json[:180]}{'...' if len(call.output_json) > 180 else ''}")

    print("\n--- Agent 最终诊断结论 ---")
    print(f"JSON 合法性 : {trace.diagnosis.json_valid}")
    print(f"根因服务    : {trace.diagnosis.root_cause_service} (真值: {scenario.root_cause_service})")
    print(f"故障类型    : {trace.diagnosis.fault_type} (真值: {scenario.fault_type})")
    print(f"结论摘要    : {trace.diagnosis.summary}")

    print("\n--- 沙箱确定性终态评估 ---")
    print(f"故障已恢复  : {trace.fault_resolved}")
    print(f"是否误伤    : {trace.collateral_damage} {trace.collateral_details}")
    print(f"步数 / 耗时 : {trace.total_steps} 步 / {trace.total_latency_ms} ms / {trace.total_tokens} tokens")
    print(f"Trace 已保存: {trace_path}")


if __name__ == "__main__":
    main()
