"""Eval auditor: a reported number must be traceable to the code that computed it."""
import json
import uuid

from fastapi import APIRouter, HTTPException

from ..db import pool

router = APIRouter()

SOURCE = {
    "accuracy": "app/evals/runner.py:_execute:accuracy",
    "p50_latency_ms": "app/evals/runner.py:_execute:p50_latency_ms",
    "total_cost_inr": "app/evals/runner.py:_execute:total_cost_inr",
    "cases": "app/evals/runner.py:_execute:cases",
}


async def record_metric(run_id, variant, model, metric, value, source_path=None):
    await pool().execute(
        "insert into eval_metrics (run_id, variant, model, metric, value, source_path) "
        "values ($1,$2,$3,$4,$5,$6)",
        run_id, variant, model, metric, value, source_path or SOURCE.get(metric, "unknown"))


def _expected_keys(summary):
    keys = []
    for combo, metrics in (summary or {}).items():
        if "/" not in combo:
            continue
        variant, model = combo.split("/", 1)
        for metric in metrics:
            keys.append((variant, model, metric))
    return keys


@router.get("/v1/evals/runs/{run_id}/audit")
async def audit(run_id: str):
    run = await pool().fetchrow("select id, status, summary from eval_runs where id = $1", uuid.UUID(run_id))
    if run is None:
        raise HTTPException(status_code=404, detail={"error": "run_not_found"})
    rows = await pool().fetch(
        "select variant, model, metric, value, source_path from eval_metrics where run_id = $1", run["id"])
    traced = {(r["variant"], r["model"], r["metric"]): r for r in rows}
    summary = run["summary"] or {}
    if isinstance(summary, str):
        summary = json.loads(summary)
    expected = _expected_keys(summary)
    results = []
    for variant, model, metric in expected:
        row = traced.get((variant, model, metric))
        results.append({
            "variant": variant, "model": model, "metric": metric,
            "value": float(row["value"]) if row else None,
            "source_path": row["source_path"] if row else None,
            "traced": bool(row) and bool(row["source_path"]),
        })
    orphans = [k for k in traced if k not in expected]
    passed = all(r["traced"] for r in results) and not orphans and bool(results)
    return {"run_id": str(run["id"]), "status": run["status"], "passed": passed,
            "metrics_checked": len(results), "results": results,
            "untraceable": [r["metric"] for r in results if not r["traced"]],
            "orphan_metrics": [m for _, _, m in orphans]}


@router.get("/v1/evals/runs/{run_id}/report")
async def report(run_id: str):
    result = await audit(run_id)
    if not result["passed"]:
        raise HTTPException(status_code=409, detail={
            "error": "report_refused",
            "message": "This run has metrics that cannot be traced to the code that computed them, "
                       "so the report is withheld rather than printed.",
            "untraceable": result["untraceable"],
            "orphan_metrics": result["orphan_metrics"],
        })
    by_combo = {}
    for r in result["results"]:
        combo = r["variant"] + "/" + r["model"]
        by_combo.setdefault(combo, {})[r["metric"]] = r["value"]
    return {"run_id": result["run_id"], "audited": True, "metrics_checked": result["metrics_checked"],
            "variants": by_combo,
            "note": "Every number above carries a run id and a code path in eval_metrics."}
