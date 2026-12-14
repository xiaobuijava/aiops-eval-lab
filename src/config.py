"""环境变量与模型配置加载模块。

设计思路：
1. 统一从项目根目录的 .env 文件读取配置，避免将密钥写死在代码中。
2. 允许在未配置 API Key 时以 Mock 模式运行，方便离线调试和单元测试。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # 纯净标准库环境下自动兜底解析 .env

    def load_dotenv(dotenv_path: Path | str | None = None, override: bool = False) -> bool:
        if not dotenv_path:
            return False
        path = Path(dotenv_path)
        if not path.exists():
            return False
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if override or key not in os.environ:
                os.environ[key] = value
        return True

# 项目根目录：aiops-eval-lab/
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TRACE_DIR = PROJECT_ROOT / "reports" / "traces"


@dataclass(frozen=True)
class LLMConfig:
    """单个大模型的连接配置。"""

    api_key: str
    base_url: str
    model: str

    @property
    def is_configured(self) -> bool:
        """判断是否已填入有效的 API Key。"""
        return bool(self.api_key and self.api_key != "your_api_key_here")


@dataclass(frozen=True)
class AppConfig:
    """全局应用配置。"""

    agent_llm: LLMConfig
    judge_llm: LLMConfig
    trace_dir: Path = DEFAULT_TRACE_DIR


def load_config(env_path: Path | None = None) -> AppConfig:
    """加载 .env 配置；若裁判模型未单独配置，则默认复用主模型配置。"""
    target_env = env_path or (PROJECT_ROOT / ".env")
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    agent_key = os.getenv("LLM_API_KEY", "").strip()
    agent_base_url = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip()
    agent_model = os.getenv("LLM_MODEL", "deepseek-chat").strip()

    agent_llm = LLMConfig(
        api_key=agent_key,
        base_url=agent_base_url,
        model=agent_model,
    )

    judge_key = os.getenv("JUDGE_LLM_API_KEY", "").strip() or agent_key
    judge_base_url = os.getenv("JUDGE_LLM_BASE_URL", "").strip() or agent_base_url
    judge_model = os.getenv("JUDGE_LLM_MODEL", "").strip() or agent_model

    judge_llm = LLMConfig(
        api_key=judge_key,
        base_url=judge_base_url,
        model=judge_model,
    )

    return AppConfig(agent_llm=agent_llm, judge_llm=judge_llm)
