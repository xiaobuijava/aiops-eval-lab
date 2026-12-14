"""阶段 4 工程稳定性单元测试：验证指数退避重试、错误分类与非重试快速失败。"""

from __future__ import annotations

import urllib.error

from src.llm_client import call_with_exponential_backoff


def test_backoff_retries_transient_429_and_succeeds() -> None:
    """模拟前两次遇到 HTTP 429 限流、第三次成功，验证指数退避重试恢复。"""
    attempts = {"count": 0}
    slept: list[float] = []

    def flaky_call() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise urllib.error.HTTPError(
                url="https://api.example.com/v1/chat/completions",
                code=429,
                msg="Too Many Requests",
                hdrs=None,  # type: ignore[arg-type]
                fp=None,
            )
        return "ok"

    result = call_with_exponential_backoff(
        flaky_call,
        max_retries=3,
        base_backoff_sec=0.5,
        sleep_fn=lambda d: slept.append(d),
    )
    assert result == "ok"
    assert attempts["count"] == 3
    assert len(slept) == 2
    assert slept[1] > slept[0]


def test_backoff_fails_fast_on_401_auth_error() -> None:
    """模拟 401 密钥错误，应立即快速失败，绝不白白重试。"""
    attempts = {"count": 0}
    slept: list[float] = []

    def auth_error_call() -> str:
        attempts["count"] += 1
        raise urllib.error.HTTPError(
            url="https://api.example.com/v1/chat/completions",
            code=401,
            msg="Unauthorized",
            hdrs=None,  # type: ignore[arg-type]
            fp=None,
        )

    raised = False
    try:
        call_with_exponential_backoff(
            auth_error_call,
            max_retries=3,
            base_backoff_sec=0.5,
            sleep_fn=lambda d: slept.append(d),
        )
    except urllib.error.HTTPError as exc:
        raised = exc.code == 401

    assert raised is True
    assert attempts["count"] == 1
    assert len(slept) == 0


def test_backoff_raises_after_exhausting_retries() -> None:
    """模拟持续网络超时超过最大重试次数后正确抛出异常。"""
    attempts = {"count": 0}

    def always_timeout() -> str:
        attempts["count"] += 1
        raise TimeoutError("request timed out")

    raised = False
    try:
        call_with_exponential_backoff(
            always_timeout,
            max_retries=2,
            base_backoff_sec=0.1,
            sleep_fn=lambda _: None,
        )
    except TimeoutError:
        raised = True

    assert raised is True
    assert attempts["count"] == 3  # 1 次首次调用 + 2 次重试


if __name__ == "__main__":
    test_backoff_retries_transient_429_and_succeeds()
    test_backoff_fails_fast_on_401_auth_error()
    test_backoff_raises_after_exhausting_retries()
    print("ALL 3 ENGINEERING STABILITY TEST SUITES PASSED!")
