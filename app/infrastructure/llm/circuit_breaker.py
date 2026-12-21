"""端点级熔断器：连续失败达到阈值后快速失败 / 切备用模型。

统计口径是「一次逻辑调用」的成败（含传输层重试耗尽），不是每次 HTTP 尝试，
避免一次抖动被计成 N 次失败。恢复期后进入半开，只放少量试探请求。
"""
from __future__ import annotations

import time
from enum import StrEnum

from app.infrastructure.llm.errors import CircuitOpenError


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max: int = 1,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout = max(0.0, float(recovery_timeout))
        self.half_open_max = max(1, int(half_open_max))
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._half_open_inflight = 0

    @property
    def state(self) -> CircuitState:
        return self._state

    def allows_probe(self) -> bool:
        """只读预判「当前能否放行一次主端点调用」，不占用半开名额、不改状态。

        供节点层决定走主端点还是切备用端点；真正的状态转换与名额占用仍只由
        ``check()`` 完成，并由回调的 ``record_success`` / ``record_failure`` 配对释放，
        避免多处 check 把半开名额永久占满（熔断打开后无法自愈）。
        """
        if self._state == CircuitState.CLOSED:
            return True
        if self._state == CircuitState.OPEN:
            return time.monotonic() - self._opened_at >= self.recovery_timeout
        return self._half_open_inflight < self.half_open_max

    def check(self) -> None:
        """调用前检查；OPEN 且未到恢复时间直接抛错，到时间则转半开放行试探。"""
        if self._state == CircuitState.CLOSED:
            return
        if self._state == CircuitState.OPEN:
            if time.monotonic() - self._opened_at < self.recovery_timeout:
                raise CircuitOpenError("LLM 端点熔断中，请求被快速拒绝")
            self._state = CircuitState.HALF_OPEN
            self._half_open_inflight = 0
        if self._half_open_inflight >= self.half_open_max:
            raise CircuitOpenError("LLM 端点半开试探名额已用完")
        self._half_open_inflight += 1

    def force_open(self) -> None:
        """已判定端点不可用（如连续脏输出）时显式打开熔断。

        与 ``record_failure`` 的区别：不依赖调用计数，因为模型传输本身成功时
        ``record_success`` 会清零 ``_failures``，累计不起来连续的内容级失败。
        """
        self._open()

    def record_success(self) -> None:
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._half_open_inflight = 0

    def record_failure(self) -> None:
        self._half_open_inflight = max(0, self._half_open_inflight - 1)
        self._failures += 1
        if self._state == CircuitState.HALF_OPEN or self._failures >= self.failure_threshold:
            self._open()
        # CLOSED 且未达阈值：保持闭合，仅累计失败数

    def _open(self) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = time.monotonic()
