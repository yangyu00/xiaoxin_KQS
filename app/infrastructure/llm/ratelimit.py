"""全局 RPM / TPM 限流：进程级共享的双令牌桶。

- RPM 桶按「请求数」计，TPM 桶按「token 数」计，容量分别为每分钟额度；
- 调用前按 prompt 长度预扣输入 token，调用成功后按端点返回的 usage 校正
  （多退少补），调用失败全额退还预扣，避免额度泄漏；
- ``rpm=0`` / ``tpm=0`` 表示该维不限流；
- 一个 limiter 由 AppContext 注入所有 LLM 客户端（含备用模型），因此额度是
  **全局共享**的，而不是每个服务实例各有一份。
"""
from __future__ import annotations

import asyncio
import time


class LLMRateLimiter:
    def __init__(self, rpm: int = 0, tpm: int = 0, *, max_wait: float = 60.0) -> None:
        self.rpm = max(0, int(rpm))
        self.tpm = max(0, int(tpm))
        self.max_wait = max(0.0, float(max_wait))
        self._req_available = float(self.rpm)
        self._tok_available = float(self.tpm)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()
        self.wait_count = 0

    @property
    def enabled(self) -> bool:
        return bool(self.rpm or self.tpm)

    def _refill(self, now: float) -> float:
        dt = max(0.0, now - self._last)
        self._last = now
        if self.rpm:
            self._req_available = min(self.rpm, self._req_available + dt * self.rpm / 60.0)
        if self.tpm:
            self._tok_available = min(self.tpm, self._tok_available + dt * self.tpm / 60.0)
        return dt

    async def acquire(self, estimated_tokens: int) -> int:
        """申请一次调用，返回实际预扣的 token 数（不限流时返回 0）。"""
        if not self.enabled:
            return 0
        estimate = max(1, int(estimated_tokens))
        waited = 0.0
        while True:
            async with self._lock:
                now = time.monotonic()
                self._refill(now)
                need_req = 1.0 if self.rpm else 0.0
                need_tok = float(estimate) if self.tpm else 0.0
                if self._req_available >= need_req and self._tok_available >= need_tok:
                    self._req_available -= need_req
                    self._tok_available -= need_tok
                    return estimate
                wait = 0.01
                if self.rpm and self._req_available < 1.0:
                    wait = max(wait, (1.0 - self._req_available) * 60.0 / self.rpm)
                if self.tpm and self._tok_available < estimate:
                    wait = max(wait, (estimate - self._tok_available) * 60.0 / self.tpm)
                wait = min(wait, 60.0)
                self.wait_count += 1
            # 在锁外等待，避免阻塞其他协程的额度补充
            if waited + wait > self.max_wait:
                raise TimeoutError(
                    f"LLM 配额等待超过 {self.max_wait}s（rpm={self.rpm}, tpm={self.tpm}）"
                )
            await asyncio.sleep(wait)
            waited += wait

    async def release(self, estimated_tokens: int, actual_tokens: int | None) -> None:
        """调用结束后结算：成功按实际用量校正，失败传 None 全额退还。"""
        if not self.enabled or not self.tpm or not estimated_tokens:
            return
        delta = estimated_tokens if actual_tokens is None else estimated_tokens - int(actual_tokens)
        async with self._lock:
            self._refill(time.monotonic())
            # 实际用量可能大于预扣，允许桶为负（后续请求会等待更久）
            self._tok_available = min(float(self.tpm), self._tok_available + delta)

    def stats(self) -> dict[str, float | int]:
        return {
            "rpm": self.rpm,
            "tpm": self.tpm,
            "requests_available": round(self._req_available, 2),
            "tokens_available": round(self._tok_available, 2),
            "wait_count": self.wait_count,
        }
