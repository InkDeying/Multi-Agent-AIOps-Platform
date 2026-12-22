"""本地模拟 Prometheus HTTP 服务（仅用于 Deep 自主调查手工联调）。

提供最小化的 ``/api/v1/query_range`` 接口，返回满足
``app/workflows/deep/specialists/probes.py`` 与 ``investigation_policy.py``
核验条件的 Redis 时序样本，用于在未部署真实 Prometheus 时本地演示
Deep 两轮自主调查 → ``supported`` 现场证据支持 → 自动沉淀进 LLM Wiki 经验库。

用法示例:
    python tests/mock_prom.py
    python tests/mock_prom.py --scenario used_growth --port 19090
    python tests/mock_prom.py --target redis-demo:6379 --port 19090
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 19090
DEFAULT_TARGET = "redis-demo:6379"
VALID_SCENARIOS = ("limit_drop", "used_growth")


def build_query_range_response(
    expr: str,
    start: int,
    end: int,
    step: int,
    *,
    target: str = DEFAULT_TARGET,
    scenario: str = "limit_drop",
    drop_ts: int | None = None,
) -> tuple[dict[str, Any], int]:
    """根据 PromQL 和时间窗口构造模拟 matrix 响应，并返回锁定后的 ``drop_ts``。"""
    if scenario not in VALID_SCENARIOS:
        raise ValueError(f"unsupported scenario: {scenario}")
    if end <= start:
        return (
            {"status": "success", "data": {"resultType": "matrix", "result": []}},
            drop_ts if drop_ts is not None else start,
        )

    step = max(1, min(int(step), 60))
    if drop_ts is None or not (start + 60 < drop_ts < end - 60):
        drop_ts = (start + end) // 2

    ts_list = list(range(start, end + 1, step))
    if not ts_list or ts_list[-1] < end:
        ts_list.append(end)

    result: list[dict[str, Any]] = []
    if f'instance="{target}"' in expr:
        if "redis_memory_max_bytes" in expr:
            if scenario == "limit_drop":
                # 上限从 1GiB 一次性降到 512MiB，用于验证 H1（内存上限下调）
                vals = [
                    [t, "1073741824" if t < drop_ts else "536870912"]
                    for t in ts_list
                ]
            else:
                # 上限恒定 512MiB，用于验证 H2（实际用量增长）
                vals = [[t, "536870912"] for t in ts_list]
            result.append(
                {
                    "metric": {
                        "__name__": "redis_memory_max_bytes",
                        "instance": target,
                    },
                    "values": vals,
                }
            )
        if "redis_memory_used_bytes" in expr:
            if scenario == "limit_drop":
                # 实际用量始终稳定在 ~477MiB（占新上限 93%）
                vals = [[t, "500000000"] for t in ts_list]
            else:
                # 实际用量从 ~334MiB 线性涨至 ~477MiB（> 1.1x 且 >= 90% 上限）
                span = max(1, end - start)
                vals = [
                    [t, str(int(350_000_000 + 150_000_000 * (t - start) / span))]
                    for t in ts_list
                ]
            result.append(
                {
                    "metric": {
                        "__name__": "redis_memory_used_bytes",
                        "instance": target,
                    },
                    "values": vals,
                }
            )

    payload = {
        "status": "success",
        "data": {"resultType": "matrix", "result": result},
    }
    return payload, drop_ts


def make_handler(
    *, target: str = DEFAULT_TARGET, scenario: str = "limit_drop"
) -> type[BaseHTTPRequestHandler]:
    """创建绑定目标与场景的 HTTP 请求处理器（首轮查询锁定 ``drop_ts``）。"""
    state: dict[str, int | None] = {"drop_ts": None}

    class MockPromHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/-/ready":
                self._send_json(200, {"status": "ready", "scenario": scenario})
                return
            if parsed.path != "/api/v1/query_range":
                self.send_response(404)
                self.end_headers()
                return

            qs = parse_qs(parsed.query)
            try:
                expr = qs.get("query", [""])[0]
                start = int(float(qs["start"][0]))
                end = int(float(qs["end"][0]))
                step = int(float(qs.get("step", ["15"])[0]))
            except (KeyError, ValueError):
                self._send_json(
                    400, {"status": "error", "errorType": "bad_data", "error": "invalid params"}
                )
                return

            payload, state["drop_ts"] = build_query_range_response(
                expr,
                start,
                end,
                step,
                target=target,
                scenario=scenario,
                drop_ts=state["drop_ts"],
            )
            self._send_json(200, payload)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return MockPromHandler


def main() -> None:
    parser = argparse.ArgumentParser(
        description="本地模拟 Prometheus HTTP 服务，用于 Deep 自主调查端到端联调"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口（默认 19090）")
    parser.add_argument(
        "--target",
        default=DEFAULT_TARGET,
        help="模拟的 Redis instance 标签值（默认 redis-demo:6379）",
    )
    parser.add_argument(
        "--scenario",
        choices=VALID_SCENARIOS,
        default="limit_drop",
        help="模拟故障场景: limit_drop (H1 上限骤降) 或 used_growth (H2 用量增长)",
    )
    args = parser.parse_args()

    server = HTTPServer(
        (args.host, args.port),
        make_handler(target=args.target, scenario=args.scenario),
    )
    print(
        f"Mock Prometheus listening on http://{args.host}:{args.port} "
        f"(target={args.target}, scenario={args.scenario}) ..."
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMock Prometheus stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
