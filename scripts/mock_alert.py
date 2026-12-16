"""告警模拟器 — 模拟 Prometheus Alertmanager 发 webhook 给 V3 后端.

用法:
    # 随机发一条告警, 验证异步入队与 Worker 诊断链路
    python scripts/mock_alert.py

    # 指定场景
    python scripts/mock_alert.py --scenario redis
    python scripts/mock_alert.py --scenario disk
    python scripts/mock_alert.py --scenario cpu

    # 持续模拟: 每 30s 随机发一条 (模拟一个加班夜)
    python scripts/mock_alert.py --watch --interval 30

    # 查看最近的诊断任务
    python scripts/mock_alert.py --list-history

工作原理:
    1. 本脚本 POST 一份 Alertmanager v4 webhook 标准 JSON
    2. /api/v1/webhook/alertmanager 接收后入库 Postgres 并推送到 Redis Streams
    3. 独立 Worker 进程 (`python -m app.worker`) 消费任务并执行诊断
    4. 可用 --list-history 或访问 /api/v1/incidents/tasks 查看结果
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
import uuid
from datetime import datetime, timezone

import httpx

# Windows UTF-8 stdout
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


SCENARIOS = {
    "redis": {
        "alertname": "RedisMemoryHigh",
        "severity": "critical",
        "service": "redis",
        "instance": "redis-master-01:6379",
        "summary": "Redis 实例内存使用率 98%",
        "description": (
            "redis_memory_used_bytes / redis_memory_max_bytes = 0.982, "
            "持续 12 分钟。客户端连接被强制断开, "
            "上游服务 user-service 出现 Connection refused。"
        ),
        "runbook_url": "https://example.com/runbooks/redis-memory-high",
    },
    "disk": {
        "alertname": "DiskSpaceLow",
        "severity": "critical",
        "service": "node",
        "instance": "k8s-node-03:9100",
        "summary": "节点磁盘空间不足 5%",
        "description": (
            'node_filesystem_avail_bytes{mountpoint="/"} 仅余 4.2GB (3.8%), '
            "持续 8 分钟。影响: kubelet 可能进入 disk-pressure, "
            "Pod 被驱逐。"
        ),
        "runbook_url": "https://example.com/runbooks/disk-full",
    },
    "cpu": {
        "alertname": "CPUHighUsage",
        "severity": "warning",
        "service": "app-server",
        "instance": "app-server-07:9100",
        "summary": "服务器 CPU 使用率持续 92%",
        "description": (
            'rate(node_cpu_seconds_total{mode!="idle"}[5m]) = 0.92, '
            "持续 7 分钟。接口响应 P99 延迟从 80ms 上涨到 1.2s。"
        ),
        "runbook_url": "https://example.com/runbooks/cpu-high",
    },
    "memory": {
        "alertname": "ProcessMemoryLeak",
        "severity": "warning",
        "service": "payment-service",
        "instance": "payment-svc-pod-x9f3:8080",
        "summary": "payment-service Pod 内存泄漏迹象",
        "description": (
            "process_resident_memory_bytes 在 6 小时内从 800MB 增长到 3.2GB, "
            "GC 后不释放。Pod limit=4GB, 预计 90 分钟后 OOMKilled。"
        ),
    },
    "kafka": {
        "alertname": "KafkaISRShrinking",
        "severity": "warning",
        "service": "kafka",
        "instance": "kafka-broker-02:9092",
        "summary": "Kafka ISR 列表频繁抖动",
        "description": (
            "topic=user-events, partition=3, ISR 过去 10 分钟发生 7 次 shrink, "
            "副本同步延迟 > 30s。"
        ),
    },
}


def build_payload(scenario_key: str) -> dict:
    """构造 Alertmanager v4 webhook payload."""
    sc = SCENARIOS[scenario_key]
    now = datetime.now(timezone.utc).isoformat()
    return {
        "version": "4",
        "groupKey": f"{{}}:{{alertname='{sc['alertname']}'}}",
        "truncatedAlerts": 0,
        "status": "firing",
        "receiver": "multi-agent-aiops",
        "groupLabels": {"alertname": sc["alertname"]},
        "commonLabels": {
            "alertname": sc["alertname"],
            "severity": sc["severity"],
            "service": sc.get("service", ""),
        },
        "commonAnnotations": {},
        "externalURL": "http://prometheus.example.com:9090",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": sc["alertname"],
                    "severity": sc["severity"],
                    "service": sc.get("service", ""),
                    "instance": sc["instance"],
                },
                "annotations": {
                    "summary": sc["summary"],
                    "description": sc["description"],
                    **(
                        {"runbook_url": sc["runbook_url"]}
                        if "runbook_url" in sc
                        else {}
                    ),
                },
                "startsAt": now,
                "endsAt": "0001-01-01T00:00:00Z",
                "generatorURL": (
                    "http://prometheus.example.com:9090/graph?g0.expr="
                    + sc["alertname"]
                ),
                "fingerprint": uuid.uuid4().hex[:16],
            }
        ],
    }


def fire_alert(base_url: str, scenario_key: str, api_key: str = "") -> None:
    payload = build_payload(scenario_key)
    sc = SCENARIOS[scenario_key]
    url = f"{base_url}/api/v1/webhook/alertmanager"

    print("=" * 70)
    print(f"⏰ [{datetime.now():%H:%M:%S}] 发送告警")
    print(f"  alertname : {sc['alertname']}")
    print(f"  severity  : {sc['severity']}")
    print(f"  instance  : {sc['instance']}")
    print(f"  summary   : {sc['summary']}")
    print(f"  -> POST {url}")
    print("-" * 70)

    headers = {"X-API-Key": api_key} if api_key else {}
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            r = client.post(url, json=payload, headers=headers)
        if r.status_code == 200:
            data = r.json()
            accepted = data.get("accepted", [])
            print(f"✓ webhook 返回 200, 入队 {len(accepted)} 条诊断任务")
            for item in accepted:
                print(f"  · incident_group_id = {item.get('incident_group_id', '')}")
                print(f"    task_id           = {item.get('task_id', '')}")
                print(f"    enqueued          = {item.get('enqueued', False)}")
            print("\n📝 诊断任务已入 Redis Stream, 需要启动 Worker 消费:")
            print("   python -m app.worker")
            print("\n🔍 查看诊断结果:")
            print("   python scripts/mock_alert.py --list-history")
            print(f"   或 浏览器访问 {base_url}/api/v1/incidents/tasks")
        else:
            print(f"✗ webhook 返回 {r.status_code}")
            print(f"  body: {r.text[:500]}")
    except httpx.HTTPError as e:
        print(f"✗ 请求失败: {e}")
        print(f"  请确认后端服务在运行: {base_url}")


def list_history(base_url: str, limit: int = 10) -> None:
    url = f"{base_url}/api/v1/incidents/tasks?limit={limit}"
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            r = client.get(url)
    except httpx.HTTPError as e:
        print(f"✗ 请求失败: {e}")
        return

    if r.status_code != 200:
        print(f"✗ HTTP {r.status_code}: {r.text[:200]}")
        return

    data = r.json()
    items = data.get("items", [])
    if not items:
        print("暂无后台诊断记录。先跑: python scripts/mock_alert.py")
        return

    print("=" * 70)
    print(f"📖 最近 {len(items)} 条后台诊断记录 (新 → 旧)")
    print("=" * 70)
    for i, rec in enumerate(items, 1):
        payload = rec.get("payload", {}) or {}
        print(
            f"\n[{i}] {rec.get('created_at', '?')[:19]} -> "
            f"{rec.get('finished_at') or '(running/pending)'}"
        )
        print(f"    task_id       : {rec.get('id', '?')}")
        print(f"    status        : {rec.get('status', '?')}")
        print(f"    incident_group: {rec.get('incident_group_id', '?')}")
        print(f"    alertname     : {payload.get('alertname', '?')}")
        print(f"    severity      : {payload.get('severity', '?')}")
        print(f"    instance      : {payload.get('instance', '?')}")
        print(f"    mode          : {rec.get('diagnosis_mode', '?')}")
        print(f"    attempts      : {rec.get('attempts', 0)}")
        if rec.get("error"):
            print(f"    ✗ error      : {rec['error']}")
        report = payload.get("report", "") or ""
        if report:
            preview = report[:300].replace("\n", " ")
            print(f"    report        : {preview}{'...' if len(report) > 300 else ''}")
            print(f"    report_chars  : {len(report)}")
        else:
            print("    report        : (未生成)")
    print()


def main() -> None:
    ap = argparse.ArgumentParser(
        description="模拟 Alertmanager 发 webhook 给 V3 后端",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "可用场景: "
            + ", ".join(SCENARIOS.keys())
            + "\n\n"
            "演示流程:\n"
            "  1. 启动 V3 服务 (.\\scripts\\run_all.ps1 或 bash scripts/run_all.sh)\n"
            "  2. 跑 python scripts/mock_alert.py  (模拟告警)\n"
            "  3. 等 15-60s\n"
            "  4. 跑 python scripts/mock_alert.py --list-history  (看结果)"
        ),
    )
    ap.add_argument(
        "--url",
        default="http://localhost:9900",
        help="后端服务 base URL (默认 http://localhost:9900)",
    )
    ap.add_argument(
        "--scenario",
        choices=list(SCENARIOS.keys()),
        default=None,
        help="指定告警场景 (不传就随机选)",
    )
    ap.add_argument(
        "--watch",
        action="store_true",
        help="持续模式, 每 interval 秒发一条 (默认一次性)",
    )
    ap.add_argument(
        "--interval",
        type=int,
        default=60,
        help="--watch 模式下的间隔秒数 (默认 60)",
    )
    ap.add_argument(
        "--list-history",
        action="store_true",
        help="查看后台诊断任务历史",
    )
    ap.add_argument(
        "--api-key",
        default=os.environ.get("WEBHOOK_API_KEYS", "").split(",")[0].strip(),
        help=(
            "webhook 密钥 (服务端 WEBHOOK_API_KEYS 之一); "
            "默认取环境变量 WEBHOOK_API_KEYS 的第一个值"
        ),
    )
    args = ap.parse_args()

    base = args.url.rstrip("/")

    if args.list_history:
        list_history(base)
        return

    if args.watch:
        print(
            f"🔄 watch 模式: 每 {args.interval}s 随机发一条告警 (Ctrl+C 退出)"
        )
        try:
            while True:
                key = args.scenario or random.choice(list(SCENARIOS.keys()))
                fire_alert(base, key, args.api_key)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\n退出 watch 模式")
    else:
        key = args.scenario or random.choice(list(SCENARIOS.keys()))
        fire_alert(base, key, args.api_key)


if __name__ == "__main__":
    main()
