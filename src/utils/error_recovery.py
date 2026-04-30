"""
错误恢复 —— 三种恢复路径，让 agent 在异常时自愈而非崩溃。

策略 1: finish_reason == "length" → 注入续写消息，重试（最多 MAX_RECOVERY_ATTEMPTS 次）
策略 2: prompt_too_long / context_length_exceeded → 触发 compact 压缩，重试
策略 3: 连接 / 限流 / 超时 → 指数退避重试

恢复优先级（首次匹配即生效）:
  1. length  → 续写
  2. prompt_too_long → compact
  3. 临时网络错误 → 退避重试
  4. 所有重试耗尽 → 优雅失败
"""

from context.messages import normalize_messages

import random
import time

from openai import (
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    BadRequestError,
    APIStatusError,
)

# 恢复参数
MAX_RECOVERY_ATTEMPTS = 3
BACKOFF_BASE_DELAY = 1.0      # 第一次重试等待的基础秒数
BACKOFF_MAX_DELAY = 30.0      # 单次重试等待的上限秒数
CONTINUATION_MESSAGE = (
    "输出被截断了。请直接从上次中断的地方继续，不要重复已有内容，"
    "如果需要可以从中断的句子中间继续。"
)


class RecoveryState:
    """跟踪当前轮次内的恢复计数器。"""

    def __init__(self):
        self.output_recovery_count = 0  # 策略 1 计数

    def reset_output_counter(self):
        """在正常（非 length）响应后重置。"""
        self.output_recovery_count = 0


def backoff_delay(attempt: int) -> float:
    """指数退避 + 随机抖动: base * 2^attempt + jitter。"""
    delay = min(BACKOFF_BASE_DELAY * (2 ** attempt), BACKOFF_MAX_DELAY)
    return delay + random.uniform(0, 1)


def is_prompt_too_long(exc: Exception) -> bool:
    """判断是否为 prompt 过长错误（不同 provider 返回格式可能不同）。"""
    body = str(exc).lower()
    # OpenAI 标准错误
    if isinstance(exc, BadRequestError) and "context_length" in body:
        return True
    if "prompt_too_long" in body:
        return True
    if "context_length_exceeded" in body:
        return True
    if "maximum context length" in body:
        return True
    return False


def is_transient(exc: Exception) -> bool:
    """判断是否为可重试的临时错误（连接 / 限流 / 超时）。"""
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return True
    if isinstance(exc, RateLimitError):
        return True
    if isinstance(exc, APIStatusError) and exc.status_code >= 500:
        return True
    return False


class APIRetryError(Exception):
    """所有重试耗尽后抛出，携带原始异常。"""
    def __init__(self, message: str, cause: Exception | None = None):
        super().__init__(message)
        self.cause = cause


def call_with_recovery(
    client,
    model: str,
    state_messages: list,
    tools: list,
    compact_fn,
    recovery_state: RecoveryState,
    temperature: float = 0.7,
    max_tokens: int | None = None,
):
    """带错误恢复的 API 调用包装器。

    参数:
        client: OpenAI 客户端实例
        model: 模型 ID
        state_messages: 原始对话消息列表（会被就地修改，压缩时替换内容）
        tools: 工具定义列表
        compact_fn: 无参函数，触发压缩并就地替换 state_messages，返回新消息列表
        recovery_state: 恢复状态跟踪器
        temperature: 采样温度
        max_tokens: 最大输出 token 数

    返回:
        (response, recovery_action)
        recovery_action:
            "continue" — 输出截断，调用方追加续写消息到 state_messages 后重新调用
            "ok"       — 正常响应，调用方继续处理
    """
    # --- 外层：连接重试（策略 3） ---
    for attempt in range(MAX_RECOVERY_ATTEMPTS + 1):
        try:
            # 每次重试前重新规范化（压缩后内容已变）
            api_messages = normalize_messages(state_messages)

            response = client.chat.completions.create(
                model=model,
                messages=api_messages,
                tools=tools,
                temperature=temperature,
                **({"max_tokens": max_tokens} if max_tokens else {}),
            )

            finish = response.choices[0].finish_reason

            # --- 策略 1: finish_reason == "length" → 续写 ---
            if finish == "length":
                recovery_state.output_recovery_count += 1
                if recovery_state.output_recovery_count <= MAX_RECOVERY_ATTEMPTS:
                    print(
                        f"[Recovery] 输出截断 (length), "
                        f"续写 {recovery_state.output_recovery_count}/{MAX_RECOVERY_ATTEMPTS}"
                    )
                    return response, "continue"
                else:
                    print("[Recovery] 续写次数耗尽，停止恢复")
                    return response, "ok"

            # 正常结束（stop / tool_calls）
            recovery_state.reset_output_counter()
            return response, "ok"

        except BadRequestError as e:
            # --- 策略 2: prompt_too_long → compact + 重试 ---
            if is_prompt_too_long(e):
                print(f"[Recovery] 上下文过长，触发压缩重试 (attempt {attempt + 1})")
                compact_fn()
                continue
            # 非上下文过长的 BadRequest 不重试
            raise

        except (APITimeoutError, APIConnectionError, RateLimitError, APIStatusError) as e:
            # --- 策略 3: 临时错误 → 指数退避重试 ---
            if is_transient(e) and attempt < MAX_RECOVERY_ATTEMPTS:
                delay = backoff_delay(attempt)
                print(
                    f"[Recovery] {type(e).__name__}: {e}. "
                    f"等待 {delay:.1f}s 后重试 ({attempt + 1}/{MAX_RECOVERY_ATTEMPTS})"
                )
                time.sleep(delay)
                continue
            raise APIRetryError(
                f"API 调用失败，已重试 {MAX_RECOVERY_ATTEMPTS} 次", cause=e
            ) from e

        except Exception:
            raise

    raise APIRetryError("API 调用失败，重试次数耗尽")
