"""Writes the Grafana dashboards. Edit here, then run: python deploy/grafana/build.py"""

import json
from pathlib import Path


def p95(metric: str, by: str = "") -> str:
    group = f"le, {by}" if by else "le"
    return f"histogram_quantile(0.95, sum(rate({metric}_bucket[5m])) by ({group}))"


OPERATIONS = [
    ("Requests per second", "reqps", [("sum(rate(http_requests_total[1m])) by (status)", "{{status}}")]),
    ("Request time, 95th percentile", "s", [(p95("http_request_duration_seconds"), "all routes")]),
    ("Share of failed requests", "percentunit",
     [('(sum(rate(http_requests_total{status=~"5.."}[5m])) or vector(0)) / sum(rate(http_requests_total[5m]))', "5xx")]),
    ("Jobs waiting", "short", [("jobs_waiting > 0", "{{kind}}")]),
    ("Oldest waiting job", "s", [("jobs_oldest_seconds", "age")]),
    ("Dead jobs", "short", [("jobs_dead", "dead")]),
    ("Finished jobs per minute", "short", [("sum(rate(jobs_total[5m])) by (kind, result) * 60", "{{kind}} {{result}}")]),
    ("Job time, 95th percentile", "s", [(p95("job_duration_seconds", "kind"), "{{kind}}")]),
]
AI = [
    ("AI turns per minute", "short", [("sum(rate(agent_turns_total[5m])) by (status) * 60", "{{status}}")]),
    ("AI turn time, 95th percentile", "s", [(p95("agent_turn_seconds"), "turn")]),
    ("Handover reasons per hour", "short",
     [('sum(increase(agent_turns_total{status="escalated"}[1h])) by (reason)', "{{reason}}")]),
    ("Model calls by result", "reqps", [("sum(rate(llm_calls_total[5m])) by (purpose, result)", "{{purpose}} {{result}}")]),
    ("Model call time, 95th percentile", "s", [(p95("llm_call_seconds", "purpose"), "{{purpose}}")]),
    ("Tokens per minute", "short", [("sum(rate(llm_tokens_total[5m])) by (direction) * 60", "{{direction}}")]),
    ("Tool calls by status", "reqps", [("sum(rate(tool_calls_total[5m])) by (tool, status)", "{{tool}} {{status}}")]),
    ("External call time, 95th percentile", "s", [(p95("adapter_call_seconds", "system"), "{{system}}")]),
    ("Blocked external systems", "short", [("adapter_circuit_open", "{{system}}")]),
    ("Search time by stage, 95th percentile", "s", [(p95("retrieval_seconds", "stage"), "{{stage}}")]),
]


def dashboard(uid: str, title: str, panels: list) -> dict:
    return {
        "uid": uid, "title": title, "refresh": "10s", "schemaVersion": 41, "editable": False,
        "time": {"from": "now-1h", "to": "now"},
        "panels": [
            {
                "id": n + 1, "type": "timeseries", "title": name,
                "datasource": {"type": "prometheus", "uid": "prometheus"},
                "gridPos": {"x": n % 2 * 12, "y": n // 2 * 8, "w": 12, "h": 8},
                "fieldConfig": {"defaults": {"unit": unit, "min": 0}, "overrides": []},
                "targets": [{"refId": chr(65 + i), "expr": e, "legendFormat": legend}
                            for i, (e, legend) in enumerate(queries)],
            }
            for n, (name, unit, queries) in enumerate(panels)
        ],
    }


out = Path(__file__).parent / "dashboards"
for uid, title, panels in (("operations", "Operations", OPERATIONS), ("ai", "AI and integrations", AI)):
    (out / f"{uid}.json").write_text(json.dumps(dashboard(uid, title, panels), indent=1) + "\n", "utf-8", newline="\n")
